(() => {
  let displayUnit = document.body.dataset.tempUnit || "C";
  let currentData = { meta: {}, units: [], schedules: [], logs: [] };

  const MODES = ["COOL", "HEAT", "DRY", "FAN", "AUTO"];
  const FANS = ["AUTO", "QUIET", "1", "2", "3", "4"];
  const VANES = ["AUTO", "1", "2", "3", "4", "5", "SWING"];
  const WIDE_VANES = ["<<", "<", "|", ">", ">>", "<>", "SWING"];
  const DAY_NAMES = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
  const TEMP_MIN_C = 16.0;
  const TEMP_MAX_C = 31.0;
  const MIN_POLL_SECONDS = 5;
  const DEFAULT_POLL_SECONDS = 15;
  const TICK_MS = 1000;
  // Above the 25 s that the longest refresh or OTA push takes, so only a request the server will not answer is abandoned.
  const REQUEST_DEADLINE_SECONDS = 40;
  const BUSY_LABELS = {
    toggle: "Switching…",
    ota: "Pushing…",
    update: "Sending…",
    temp: "Sending…",
  };
  const ACTION_NAMES = {
    toggle: "Power change",
    ota: "OTA push",
    update: "Setting change",
    temp: "Temperature change",
  };
  const TOPBAR = {
    refresh: { id: "btn-refresh", busyLabel: "Refreshing…" },
    "ota-all": { id: "btn-ota-all", busyLabel: "Pushing OTA…" },
    sync: { id: "btn-sync-config", busyLabel: "Syncing…" },
  };

  // Request bookkeeping: one request per unit at a time, one top-bar action at a time.
  const busyUnits = new Map();
  const pendingTemp = new Map();
  let globalBusy = "";
  let requestsInFlight = 0;
  let actionSeq = 0;
  let lastOverviewAt = 0;
  let clockOffsetMs = 0;
  let noticeSource = "";

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toFahrenheit(celsius) {
    return Number(celsius) * 9 / 5 + 32;
  }

  function formatTemp(celsius) {
    if (displayUnit === "F") {
      // Whole degrees, as Fahrenheit remotes show them; the unit itself works in steps of 0.5 or 1 °C.
      return `${Math.round(toFahrenheit(celsius))}°F`;
    }
    return `${Number(celsius).toFixed(1)}°C`;
  }

  function stepTarget(celsius, direction, step) {
    let next;
    if (displayUnit === "F") {
      // Step one whole °F from the rounded value on screen, then snap to the unit's own steps.
      const fahrenheit = Math.round(toFahrenheit(celsius)) + direction;
      next = Math.round(((fahrenheit - 32) * 5 / 9) / step) * step;
      // One °F is less than a 1 °C step and can round back to the same setpoint: a tap moves one step at least.
      if ((next - celsius) * direction <= 0) next = Number(celsius) + direction * step;
    } else {
      next = Number(celsius) + direction * step;
    }
    return Math.max(TEMP_MIN_C, Math.min(TEMP_MAX_C, next));
  }

  function csrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  }

  function describeError(err) {
    return err && err.message ? err.message : String(err);
  }

  async function apiCall(url, method = "GET", body = null) {
    const opts = { method, credentials: "same-origin", headers: { "Accept": "application/json" } };
    if (method !== "GET") {
      // Django's CsrfViewMiddleware refuses every POST that lacks the page's token.
      opts.headers["X-CSRFToken"] = csrfToken();
    }
    if (body) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    // A dropped network or a VM that stops answering would otherwise keep the controls locked and stop reloads.
    let timedOut = false;
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    const deadline = controller
      ? setTimeout(() => { timedOut = true; controller.abort(); }, REQUEST_DEADLINE_SECONDS * 1000)
      : null;
    if (controller) opts.signal = controller.signal;
    const timeoutReply = () => ({
      ok: false,
      error: `The WebUI server did not answer within ${REQUEST_DEADLINE_SECONDS} s. Check that it is running and that this device is on the home network, then try again.`,
    });
    requestsInFlight += 1;
    try {
      let resp;
      try {
        resp = await fetch(url, opts);
      } catch (err) {
        if (timedOut) return timeoutReply();
        return {
          ok: false,
          error: `Cannot reach the WebUI server (${describeError(err)}). Check that it is running and that this device is on the home network.`,
        };
      }
      let data = {};
      const contentType = (resp.headers && resp.headers.get("content-type")) || "";
      // Error pages from Django, Gunicorn or a proxy are HTML; only parse real JSON replies.
      if (contentType.includes("application/json")) {
        const parsed = await resp.json().catch(() => null);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          data = parsed;
        }
      }
      // The deadline can also cut off a reply body that stopped arriving.
      if (timedOut) return timeoutReply();
      if (!resp.ok) {
        data.ok = false;
        data.error = data.error || `The WebUI server answered HTTP ${resp.status}${resp.statusText ? ` ${resp.statusText}` : ""}.`;
      }
      return data;
    } finally {
      if (deadline !== null) clearTimeout(deadline);
      requestsInFlight -= 1;
    }
  }

  function showNotice(message, kind = "error", source = "action") {
    const notice = document.getElementById("notice");
    // textContent, never innerHTML: error text can quote unit names and agent replies.
    document.getElementById("notice-text").textContent = message;
    notice.className = `notice notice-${kind}`;
    notice.hidden = false;
    noticeSource = source;
  }

  function clearNotice() {
    document.getElementById("notice").hidden = true;
    document.getElementById("notice-text").textContent = "";
    noticeSource = "";
  }

  function findUnit(slug) {
    return currentData.units.find((u) => u.slug === slug);
  }

  function unitLabel(slug) {
    const unit = findUnit(slug);
    return unit && unit.name ? unit.name : slug;
  }

  function unitUrl(slug, endpoint) {
    return `/api/units/${encodeURIComponent(slug)}/${endpoint}`;
  }

  function noteServerTime(meta) {
    const serverNow = Date.parse(meta && meta.server_time);
    if (Number.isFinite(serverNow)) {
      // Ages are measured on the server's clock, so a phone with a wrong clock still shows them right.
      clockOffsetMs = serverNow - Date.now();
    }
  }

  function describeAge(iso) {
    const then = Date.parse(iso);
    if (!Number.isFinite(then)) return "";
    const seconds = Math.max(0, Math.round((Date.now() + clockOffsetMs - then) / 1000));
    if (seconds < 10) return "just now";
    if (seconds < 60) return `${seconds} s ago`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes} min ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 48) return `${hours} h ago`;
    return `${Math.floor(hours / 24)} days ago`;
  }

  function linkStatus(u) {
    if (!u.is_online && !u.last_synced_at && !u.last_error) {
      // Created by a sync and never polled: nothing is known about the Pi yet.
      return {
        cls: "badge-unknown",
        text: "Not checked yet",
        title: "The WebUI has not asked this Raspberry Pi yet. Press Refresh Status to ask it.",
      };
    }
    if (!u.is_online) {
      return {
        cls: "badge-offline",
        text: "Offline: Pi not reachable",
        title: "The WebUI cannot reach the Raspberry Pi agent for this room.",
      };
    }
    if (u.mock_mode) {
      return {
        cls: "badge-sim",
        text: "Simulated: not a real AC",
        title: "This card is driven by a simulator. No air conditioner receives these commands.",
      };
    }
    if (u.cn105_connected) {
      return {
        cls: "badge-online",
        text: "Online: AC responding",
        title: "The Raspberry Pi answers and the indoor unit responds on its CN105 cable.",
      };
    }
    return {
      cls: "badge-nolink",
      text: "Pi reachable, AC not responding",
      title: "The Raspberry Pi answers, but the indoor unit does not respond on the CN105 cable. "
        + "The settings shown are the last ones the indoor unit confirmed.",
    };
  }

  function unitOtaRunning() {
    return [...busyUnits.values()].includes("ota");
  }

  function focusKeyOf(el) {
    if (!el || !el.dataset || !el.dataset.slug) return "";
    return ["slug", "action", "field", "value", "step"].map((k) => el.dataset[k] || "").join("|");
  }

  function otaPending(slug) {
    // An OTA push restarts the agent, so a queued temperature change would hit it mid-restart.
    return busyUnits.get(slug) === "ota" || globalBusy === "ota-all";
  }

  function lockAttrs(locked) {
    // aria-disabled instead of disabled keeps keyboard focus on the button while it waits.
    return locked ? ' aria-disabled="true"' : "";
  }

  function renderUnits(units) {
    const grid = document.getElementById("units-grid");
    const active = document.activeElement;
    // The grid is rebuilt below, so remember which control had focus and give it back afterwards.
    const focusKey = active && grid.contains(active) ? focusKeyOf(active) : "";
    if (!units.length) {
      grid.innerHTML = `<div class="panel">No Mitsubishi AC units configured. Check AC_CONTROL_HOME/units.yaml.</div>`;
      return;
    }
    const localVersion = (currentData.meta && currentData.meta.local_agent_version) || "";

    grid.innerHTML = units.map((u) => {
      const isOn = u.power === "ON";
      const slug = escapeHtml(u.slug);
      const busy = busyUnits.get(u.slug) || "";
      // OTA Update All restarts every agent, so no unit command may queue behind it.
      const locked = busy !== "" || globalBusy === "ota-all";
      const stepsLocked = otaPending(u.slug);
      const status = linkStatus(u);
      const shownTarget = pendingTemp.has(u.slug) ? pendingTemp.get(u.slug) : u.target_temp;
      // last_synced_at moves only when the indoor unit (or a simulator) confirms its settings.
      const age = u.last_synced_at ? describeAge(u.last_synced_at) : "";
      const ageText = age ? `Settings confirmed: ${age}` : "No settings confirmed yet";
      const outdated = Boolean(u.agent_version && localVersion && u.agent_version !== localVersion);
      // agent_version is the code on the Pi's disk; running_version is what its process loaded (empty if unknown).
      const restartPending = Boolean(u.running_version && u.agent_version && u.running_version !== u.agent_version);
      const versionHtml = restartPending
        ? `Agent: running <code>${escapeHtml(u.running_version)}</code>, installed <code>${escapeHtml(u.agent_version)}</code>
           <span class="tag tag-warn" title="The Pi has newer agent files on disk than the code it is running. It loads them when the agent restarts.">restart pending</span>`
        : `Agent: <code>${escapeHtml(u.running_version || u.agent_version || "n/a")}</code>`;
      const errorRow = u.last_error
        ? `<div class="unit-error">${escapeHtml(u.last_error)}</div>`
        : "";
      const busyText = BUSY_LABELS[busy] || (globalBusy === "ota-all" ? "Waiting for OTA Update All…" : "Working…");
      // Always there: if the line came and went, every control below it would move away between two taps.
      const busyRow = `<div class="unit-busy">${locked ? escapeHtml(busyText) : "&nbsp;"}</div>`;
      // Both words fit beside the setpoint on a 390 px phone. A longer one wraps and moves the controls below it.
      const compressorRow = u.is_online && (u.cn105_connected || u.mock_mode)
        ? `<div class="unit-meta">Compressor: ${u.operating ? "on" : "idle"}</div>`
        : "";
      // The agent sends an empty wide vane for a unit whose settings reply does not carry one: no chip is lit.
      const wideVaneNote = u.wide_vane === ""
        ? ' <span class="muted" title="The indoor unit does not report its wide vane, so the setting cannot be shown or confirmed.">(not reported by this unit)</span>'
        : "";

      const renderChips = (items, currentVal, field) =>
        items.map((val) => {
          const safeVal = escapeHtml(val);
          const selected = String(currentVal) === String(val);
          return `
          <button type="button"
                  class="chip ${selected ? "active" : ""}"
                  aria-pressed="${selected ? "true" : "false"}"
                  data-slug="${slug}"
                  data-field="${escapeHtml(field)}"
                  data-value="${safeVal}"${lockAttrs(locked)}>
            ${safeVal}
          </button>
        `;
        }).join("");

      return `
        <article class="unit-card ${isOn ? "power-on" : ""}"${locked ? ' aria-busy="true"' : ""}>
          <div class="unit-header">
            <div class="unit-title">
              <h3>${escapeHtml(u.name)}</h3>
              <div class="unit-meta">
                ${escapeHtml(u.room)} • ${escapeHtml(u.model_name)} • <code>${escapeHtml(u.host)}:${escapeHtml(u.port)}</code>
              </div>
              <div class="unit-status-row">
                <span class="badge ${status.cls}" title="${escapeHtml(status.title)}">${escapeHtml(status.text)}</span>
                <span class="unit-age" title="When the indoor unit last confirmed the settings shown. Cards reload what the WebUI last stored; Refresh Status asks every Pi now.">${escapeHtml(ageText)}</span>
              </div>
              <div class="unit-meta" style="margin-top: 0.25rem;">
                SSH: <code>${escapeHtml(u.ssh_command)}</code> • ${versionHtml}
                ${outdated ? `<span class="tag tag-warn" title="${escapeHtml(`This WebUI has agent version ${localVersion}`)}">differs from this WebUI: push OTA</span>` : ""}
              </div>
              ${errorRow}
              ${busyRow}
            </div>
            <button type="button"
                    class="power-btn ${isOn ? "on" : "off"}"
                    aria-pressed="${isOn ? "true" : "false"}"
                    data-action="toggle"
                    data-slug="${slug}"${lockAttrs(locked)}>
              ${busy === "toggle" ? escapeHtml(BUSY_LABELS.toggle) : (isOn ? "POWER ON" : "POWER OFF")}
            </button>
          </div>

          <div class="gpio-strip">
            <div class="led-indicator" title="Everlight MV5754A Red LED via 1kΩ CFR-25JB-52-1K on GPIO${escapeHtml(u.led_gpio)}">
              <span class="led-dot ${u.led_state ? "active" : ""}"></span>
              <span>MV5754A LED (GPIO${escapeHtml(u.led_gpio)}): <strong>${u.led_state ? "ON" : "OFF"}</strong></span>
            </div>
            <div class="gpio-actions">
              <button type="button"
                      class="btn btn-small"
                      data-action="ota"
                      data-slug="${slug}"
                      title="Push updated rpi_agent/*.py code Over-The-Air to this Raspberry Pi Zero 2 W without USB"${lockAttrs(locked)}>
                ${busy === "ota" ? escapeHtml(BUSY_LABELS.ota) : "Push OTA"}
              </button>
            </div>
          </div>

          <div class="temp-display">
            <div class="target-temp-box">
              <div class="label">Target Setpoint</div>
              <div class="target-temp-value">
                <button type="button" class="step-btn" data-action="temp-step" data-slug="${slug}" data-step="-1" aria-label="Lower target temperature"${lockAttrs(stepsLocked)}>-</button>
                <span class="${pendingTemp.has(u.slug) ? "pending" : ""}">${escapeHtml(formatTemp(shownTarget))}</span>
                <button type="button" class="step-btn" data-action="temp-step" data-slug="${slug}" data-step="1" aria-label="Raise target temperature"${lockAttrs(stepsLocked)}>+</button>
              </div>
            </div>
            <div class="room-temp-box">
              <div class="label">Indoor Sensor</div>
              <div class="room-temp-value">${escapeHtml(formatTemp(u.room_temp))}</div>
              ${compressorRow}
            </div>
          </div>

          <div class="control-group">
            <div class="control-label">Operating Mode</div>
            <div class="chip-row">${renderChips(MODES, u.mode, "mode")}</div>
          </div>

          <div class="control-group">
            <div class="control-label">Fan Speed</div>
            <div class="chip-row">${renderChips(FANS, u.fan_speed, "fan_speed")}</div>
          </div>

          <div class="control-group">
            <div class="control-label">Vertical Vane</div>
            <div class="chip-row">${renderChips(VANES, u.vane, "vane")}</div>
          </div>

          <div class="control-group">
            <div class="control-label">Horizontal Wide Vane${wideVaneNote}</div>
            <div class="chip-row">${renderChips(WIDE_VANES, u.wide_vane, "wide_vane")}</div>
          </div>
        </article>
      `;
    }).join("");

    if (focusKey) {
      for (const el of grid.querySelectorAll("button")) {
        if (focusKeyOf(el) === focusKey) {
          el.focus();
          break;
        }
      }
    }
  }

  function describeDays(days) {
    const list = Array.isArray(days) ? days : [];
    if (list.length === 7) return "Every day";
    if (!list.length) return "No days";
    return list.map((d) => DAY_NAMES[d] || d).join(", ");
  }

  function renderSchedules(schedules) {
    const el = document.getElementById("schedules-list");
    if (!schedules.length) {
      el.innerHTML = `<div class="muted">No schedules defined in schedules.yaml.</div>`;
      return;
    }
    el.innerHTML = schedules.map((s) => `
      <div class="list-item ${s.enabled ? "" : "is-disabled"}">
        <div>
          <strong>${escapeHtml(s.time_of_day)}</strong> — ${escapeHtml(s.name)}
          <span class="muted">(${escapeHtml(s.unit_name)})</span>
          <div class="muted list-sub">${escapeHtml(describeDays(s.days))}</div>
        </div>
        <div class="list-side">
          <code>${escapeHtml(s.power)}${s.mode ? " " + escapeHtml(s.mode) : ""}${s.target_temp != null ? " " + escapeHtml(formatTemp(s.target_temp)) : ""}</code>
          <span class="tag ${s.enabled ? "tag-on" : "tag-off"}">${s.enabled ? "Enabled" : "Disabled"}</span>
        </div>
      </div>
    `).join("");
  }

  function renderLogs(logs) {
    const el = document.getElementById("logs-list");
    if (!logs || !logs.length) {
      el.innerHTML = `<div class="muted">No commands recorded yet.</div>`;
      return;
    }
    el.innerHTML = logs.map((l) => {
      const failed = l.success === false;
      const when = Date.parse(l.created_at);
      const exact = Number.isFinite(when) ? new Date(when).toLocaleString() : "";
      return `
      <div class="list-item ${failed ? "log-failed" : ""}">
        <div>
          ${failed ? '<span class="tag tag-fail">Failed</span> ' : ""}<strong>${escapeHtml(l.unit_name)}</strong>: ${escapeHtml(l.summary)}
        </div>
        <div class="list-side muted">
          <span>${escapeHtml(l.source)}</span>
          <time datetime="${escapeHtml(l.created_at)}" title="${escapeHtml(exact)}">${escapeHtml(describeAge(l.created_at))}</time>
        </div>
      </div>
    `;
    }).join("");
  }

  function renderTopbar() {
    for (const [kind, spec] of Object.entries(TOPBAR)) {
      const el = document.getElementById(spec.id);
      if (spec.label === undefined) spec.label = el.textContent.trim();
      el.textContent = globalBusy === kind ? spec.busyLabel : spec.label;
      // A second push would reach the agent of a running unit OTA while it restarts.
      if (globalBusy || (kind === "ota-all" && unitOtaRunning())) {
        el.setAttribute("aria-disabled", "true");
      } else {
        el.removeAttribute("aria-disabled");
      }
      if (globalBusy === kind) {
        el.setAttribute("aria-busy", "true");
      } else {
        el.removeAttribute("aria-busy");
      }
    }
  }

  function renderAll() {
    renderUnits(currentData.units);
    renderSchedules(currentData.schedules);
    renderLogs(currentData.logs);
  }

  function applyOverview(data) {
    // A failed request carries no unit list; keep what is on screen rather than blanking it.
    if (!Array.isArray(data.units)) return false;
    currentData = {
      meta: data.meta || currentData.meta || {},
      units: data.units,
      schedules: Array.isArray(data.schedules) ? data.schedules : [],
      logs: Array.isArray(data.logs) ? data.logs : [],
    };
    noteServerTime(currentData.meta);
    lastOverviewAt = Date.now();
    renderAll();
    return true;
  }

  async function loadOverview(refresh = false, background = false) {
    const startedSeq = actionSeq;
    const data = await apiCall(`/api/overview${refresh ? "?refresh=1" : ""}`);
    lastOverviewAt = Date.now();
    if (data.ok === false || !Array.isArray(data.units)) {
      showNotice(`Could not load the dashboard data: ${data.error || "the reply had no unit list."}`, "error", "load");
      return;
    }
    // A command that started meanwhile already returned newer state; the next reload catches up.
    if (background && startedSeq !== actionSeq) return;
    applyOverview(data);
    // A load failure is over once a load works; a manual Refresh also replaces an older action message.
    if (noticeSource === "load" || (!background && noticeSource === "action")) clearNotice();
  }

  function applyUnitResult(slug, res, kind) {
    if (res.unit) {
      currentData.units = currentData.units.map((u) => u.slug === slug ? res.unit : u);
    }
    currentData.logs = res.logs || currentData.logs;
    if (res.ok === false) {
      showNotice(`${unitLabel(slug)}: ${res.error || `${ACTION_NAMES[kind]} failed.`}`);
      return;
    }
    if (kind === "ota") {
      const ota = res.ota || {};
      // Only repeat what the agent reported; older agents and the simulator do not say.
      let restart = "";
      if (ota.restarting === true) {
        restart = " Its agent restarts now.";
      } else if (ota.restarting === false && ota.restart_skipped_reason) {
        restart = ` Restart skipped: ${ota.restart_skipped_reason}.`;
      }
      // An agent that already has every file as sent lists none as updated.
      const known = Array.isArray(ota.updated_files) && !ota.updated_files.length ? ", already installed" : "";
      showNotice(`${unitLabel(slug)}: OTA pushed (version ${ota.new_version || "unknown"}${known}).${restart}`, "info");
      return;
    }
    if (noticeSource === "action") clearNotice();
  }

  async function runUnitAction(slug, kind, endpoint, body) {
    busyUnits.set(slug, kind);
    actionSeq += 1;
    renderTopbar();
    renderUnits(currentData.units);
    let res = { ok: false };
    try {
      res = await apiCall(unitUrl(slug, endpoint), "POST", body);
      applyUnitResult(slug, res, kind);
    } catch (err) {
      showNotice(`${unitLabel(slug)}: ${ACTION_NAMES[kind]} failed (${describeError(err)}).`);
    } finally {
      busyUnits.delete(slug);
      // A failed temperature change drops further taps; the card goes back to the unit's real value.
      if (kind === "temp" && (res.ok === false || pendingTemp.get(slug) === body.target_temp)) {
        pendingTemp.delete(slug);
      }
      renderTopbar();
      renderAll();
      flushPendingTemp(slug);
    }
  }

  function flushPendingTemp(slug) {
    if (!pendingTemp.has(slug) || busyUnits.has(slug)) return;
    const target = pendingTemp.get(slug);
    const unit = findUnit(slug);
    if (!unit || unit.target_temp === target) {
      pendingTemp.delete(slug);
      renderUnits(currentData.units);
      return;
    }
    runUnitAction(slug, "temp", "update", { target_temp: target });
  }

  function stepTemperature(slug, direction) {
    const unit = findUnit(slug);
    if (!unit || !Number.isFinite(direction) || direction === 0 || otaPending(slug)) return;
    // Taps add up from the value already requested, so quick taps are not lost to the round trip.
    const base = pendingTemp.has(slug) ? pendingTemp.get(slug) : unit.target_temp;
    const step = unit.target_temp_step === 1 ? 1 : 0.5;
    pendingTemp.set(slug, stepTarget(base, Math.sign(direction), step));
    if (busyUnits.has(slug)) {
      renderUnits(currentData.units);
      return;
    }
    flushPendingTemp(slug);
  }

  // Every change redraws the cards. A mouse press that spans a redraw ends on a new copy of its button, for which the
  // browser makes no click, so make it here. A touch needs no help: its click comes only when the finger lifts.
  let pressedButton = null;
  document.getElementById("units-grid").addEventListener("pointerdown", (e) => {
    pressedButton = e.pointerType === "mouse" && e.button === 0 ? e.target.closest("button") : null;
  });
  document.getElementById("units-grid").addEventListener("pointerup", (e) => {
    const began = pressedButton;
    const ended = e.target.closest("button");
    pressedButton = null;
    // Only for the same button in the same state: a POWER button may offer the opposite by now.
    if (began && ended && !began.isConnected && began.outerHTML === ended.outerHTML) ended.click();
  });

  document.getElementById("units-grid").addEventListener("click", (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;

    const slug = btn.dataset.slug;
    const action = btn.dataset.action;
    if (!slug) return;

    if (action === "temp-step") {
      stepTemperature(slug, parseFloat(btn.dataset.step));
      return;
    }

    // One command per unit at a time: a second click while the first is pending does nothing.
    // During OTA Update All every agent restarts, so unit commands wait for it to finish.
    if (busyUnits.has(slug) || globalBusy === "ota-all" || btn.getAttribute("aria-disabled") === "true") return;

    if (action === "toggle") {
      // Ask for the state the button offers, not for "the other one": the unit may have changed since the card did.
      const power = btn.getAttribute("aria-pressed") === "true" ? "OFF" : "ON";
      runUnitAction(slug, "toggle", "update", { power });
      return;
    }

    if (action === "ota") {
      if (!window.confirm(`Push the agent code to ${unitLabel(slug)}? Its agent restarts afterwards.`)) return;
      runUnitAction(slug, "ota", "ota-update", null);
      return;
    }

    if (btn.dataset.field) {
      runUnitAction(slug, "update", "update", { [btn.dataset.field]: btn.dataset.value });
    }
  });

  async function runGlobalAction(kind, work) {
    if (globalBusy) return;
    globalBusy = kind;
    actionSeq += 1;
    renderTopbar();
    renderUnits(currentData.units);
    try {
      await work();
    } catch (err) {
      showNotice(`${kind} failed (${describeError(err)}).`);
    } finally {
      globalBusy = "";
      renderTopbar();
      renderAll();
    }
  }

  function summarizeOtaAll(data) {
    const results = data.results && typeof data.results === "object" ? data.results : {};
    const slugs = Object.keys(results);
    const failed = slugs.filter((slug) => !(results[slug] && results[slug].ok));
    if (!slugs.length) {
      return data.error || (data.ok === false ? "OTA Update All failed." : "No enabled units to update.");
    }
    let message = `OTA pushed to ${slugs.length - failed.length} of ${slugs.length} units.`;
    if (failed.length) {
      const reasons = failed.map((slug) => `${unitLabel(slug)} (${(results[slug] && results[slug].error) || "failed"})`);
      message += ` Failed: ${reasons.join("; ")}.`;
    }
    // Only repeat what the agent reported: a skipped restart means the old code keeps running.
    const notRestarted = slugs.filter((slug) => results[slug] && results[slug].ok
      && results[slug].restarting === false && results[slug].restart_skipped_reason);
    if (notRestarted.length) {
      const reasons = notRestarted.map((slug) => `${unitLabel(slug)} (${results[slug].restart_skipped_reason})`);
      message += ` Not restarted: ${reasons.join("; ")}.`;
    }
    return message;
  }

  document.getElementById("notice-dismiss").addEventListener("click", clearNotice);

  document.getElementById("btn-unit-toggle").addEventListener("click", () => {
    displayUnit = displayUnit === "C" ? "F" : "C";
    document.getElementById("label-temp-unit").textContent = displayUnit;
    renderAll();
  });

  document.getElementById("btn-refresh").addEventListener("click", () => {
    runGlobalAction("refresh", () => loadOverview(true));
  });

  document.getElementById("btn-ota-all").addEventListener("click", () => {
    if (globalBusy || unitOtaRunning()) return;
    if (!window.confirm("Push the agent code to every enabled Raspberry Pi? Each agent restarts afterwards.")) return;
    runGlobalAction("ota-all", async () => {
      const data = await apiCall("/api/ota-update-all", "POST");
      if (Array.isArray(data.units)) {
        currentData.units = data.units;
        currentData.logs = data.logs || currentData.logs;
      }
      showNotice(summarizeOtaAll(data), data.ok === false ? "error" : "info");
    });
  });

  document.getElementById("btn-sync-config").addEventListener("click", () => {
    runGlobalAction("sync", async () => {
      const data = await apiCall("/api/sync-config", "POST");
      if (data.meta && data.meta.home_name) {
        const heading = document.querySelector(".topbar h1");
        if (heading) heading.textContent = data.meta.home_name;
        document.title = `${data.meta.home_name} — Mitsubishi CN105 WebUI`;
      }
      if (data.meta && data.meta.display_temp_unit) {
        displayUnit = data.meta.display_temp_unit;
        document.getElementById("label-temp-unit").textContent = displayUnit;
      }
      applyOverview(data);
      if (data.ok === false) {
        showNotice(`Sync Home Config failed: ${data.error || "no reason given."}`);
        return;
      }
      const synced = data.synced || {};
      showNotice(
        `Synced ${synced.units ?? 0} units and ${synced.schedules ?? 0} schedules `
        + `(${synced.units_disabled ?? 0} units disabled, ${synced.schedules_deleted ?? 0} schedules removed).`,
        "info",
      );
    });
  });

  function pollIntervalMs() {
    const seconds = Number(currentData.meta && currentData.meta.poll_interval_seconds);
    return Math.max(MIN_POLL_SECONDS, Number.isFinite(seconds) ? seconds : DEFAULT_POLL_SECONDS) * 1000;
  }

  function onTick() {
    // Reloads the stored overview only; agents are polled when someone presses Refresh Status.
    if (requestsInFlight > 0 || pendingTemp.size > 0 || globalBusy) return;
    if (document.visibilityState === "hidden") return;
    if (Date.now() - lastOverviewAt < pollIntervalMs()) return;
    loadOverview(false, true);
  }

  renderTopbar();
  loadOverview(false);
  setInterval(onTick, TICK_MS);
})();
