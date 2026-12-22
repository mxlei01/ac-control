"""Tests for the dashboard frontend: app.js behaviour under node, style.css rules and the template.

The JavaScript tests run the real `app.js` under node against a small hand-written DOM, fetch and
timer stub (`HARNESS_JS` below). The page they drive is the dashboard HTML that Django renders, and
the requests app.js makes are replayed through Django with CSRF checks enforced. They are skipped
when node is not installed, except on CI (the `CI` environment variable is set), where a missing
node fails them. `DashboardScriptSourceTests` checks the CSRF header and the timer rule without
node, so those guards never go unchecked.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

from django.test import Client

from ac_control.ac_manager import apps as ac_manager_apps
from tests.test_webui_api import WebUIApiTestBase

NODE: Optional[str] = shutil.which("node")
# On CI the app.js tests must run, so a missing node is a failure there rather than a skip.
NODE_REQUIRED: bool = bool(os.environ.get("CI"))
STATIC_DIR: Path = Path(ac_manager_apps.__file__).resolve().parent / "static" / "ac_manager"
APP_JS: Path = STATIC_DIR / "app.js"
STYLE_CSS: Path = STATIC_DIR / "style.css"
EVIL: str = '<img src=x onerror="alert(1)">'

HARNESS_JS: str = r"""
"use strict";
const fs = require("fs");

const [APP_PATH, INPUT_PATH] = process.argv.slice(2);
const INPUT = JSON.parse(fs.readFileSync(INPUT_PATH, "utf8"));
const STATUS_TEXT = { 200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
  500: "Internal Server Error", 502: "Bad Gateway" };
const unhandled = [];
const errors = [];
const describe = (err) => String((err && err.message) || err);
process.on("unhandledRejection", (err) => { unhandled.push(describe(err)); });

function unescapeHtml(s) {
  return String(s).replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">").replace(/&amp;/g, "&");
}
function escapeText(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function stripTags(html) {
  return unescapeHtml(String(html).replace(/<[^>]*>/g, " ")).replace(/\s+/g, " ").trim();
}
function parseAttrs(src) {
  const attrs = {};
  const re = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*"([^"]*)")?/g;
  let m;
  while ((m = re.exec(src)) !== null) {
    attrs[m[1].toLowerCase()] = m[2] === undefined ? "" : unescapeHtml(m[2]);
  }
  return attrs;
}

class FakeElement {
  constructor(doc, tag, attrs, parent) {
    this.doc = doc;
    this.tagName = tag.toUpperCase();
    this.attrs = Object.assign({}, attrs);
    this.parent = parent || null;
    this.html = "";
    this.text = undefined;
    this.kids = [];
    this.listeners = {};
    this.dataset = {};
    for (const [k, v] of Object.entries(this.attrs)) {
      if (k.startsWith("data-")) {
        this.dataset[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = v;
      }
    }
    this.hidden = "hidden" in this.attrs;
    this.disabled = "disabled" in this.attrs;
    this.className = this.attrs.class || "";
  }
  get innerHTML() { return this.html; }
  set innerHTML(value) {
    const html = String(value);
    this.doc.htmlWrites.push(html);
    const old = this.kids;
    this.html = html;
    this.text = undefined;
    this.kids = [];
    // Only buttons become child elements: they are all app.js queries or clicks inside a container.
    const re = /<button\b([^>]*)>([\s\S]*?)<\/button>/g;
    let m;
    while ((m = re.exec(html)) !== null) {
      const el = new FakeElement(this.doc, "button", parseAttrs(m[1]), this);
      el.html = m[2];
      this.kids.push(el);
    }
    for (const el of old) el.parent = null;
    // HTML focus fixup: removing the focused element leaves focus on <body>.
    if (old.includes(this.doc.activeElement)) this.doc.activeElement = this.doc.body;
  }
  get textContent() { return this.text !== undefined ? this.text : stripTags(this.html); }
  set textContent(value) {
    this.text = String(value);
    this.html = escapeText(value);
    this.kids = [];
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
  }
  setAttribute(name, value) {
    this.attrs[name] = String(value);
    if (name === "hidden") this.hidden = true;
    if (name === "disabled") this.disabled = true;
  }
  removeAttribute(name) {
    delete this.attrs[name];
    if (name === "hidden") this.hidden = false;
    if (name === "disabled") this.disabled = false;
  }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  closest(selector) {
    if (selector !== "button") throw new Error(`stub closest(${selector})`);
    for (let el = this; el; el = el.parent) if (el.tagName === "BUTTON") return el;
    return null;
  }
  contains(other) {
    for (let el = other; el; el = el.parent) if (el === this) return true;
    return false;
  }
  querySelectorAll(selector) {
    if (selector !== "button") throw new Error(`stub querySelectorAll(${selector})`);
    return this.kids.slice();
  }
  get isConnected() { return this.doc.body.contains(this); }
  get outerHTML() { return `<${this.tagName} ${JSON.stringify(this.attrs)}>${this.html}`; }
  focus() { if (!this.disabled) this.doc.activeElement = this; }
  click() {
    // Like a browser: a disabled button gets no click event, an aria-disabled one does.
    if (!this.disabled) this.dispatch("click");
  }
  dispatch(type, details) {
    const event = Object.assign({ type, target: this }, details);
    for (let el = this; el; el = el.parent) {
      for (const fn of el.listeners[type] || []) {
        try {
          const out = fn.call(el, event);
          if (out && typeof out.catch === "function") out.catch((err) => errors.push(describe(err)));
        } catch (err) {
          errors.push(describe(err));
        }
      }
    }
  }
}

function makeDocument(html) {
  const doc = { htmlWrites: [], title: "", visibilityState: "visible", cookie: "" };
  const bodyTag = /<body\b([^>]*)>/.exec(html);
  doc.body = new FakeElement(doc, "body", parseAttrs(bodyTag ? bodyTag[1] : ""), null);
  doc.activeElement = doc.body;
  const byId = {};
  const openTag = /<([a-zA-Z][a-zA-Z0-9]*)\b([^>]*)>/g;
  let m;
  while ((m = openTag.exec(html)) !== null) {
    const attrs = parseAttrs(m[2]);
    if (!attrs.id) continue;
    const el = new FakeElement(doc, m[1], attrs, doc.body);
    const rest = html.slice(openTag.lastIndex);
    const close = rest.indexOf(`</${m[1]}>`);
    el.html = close >= 0 ? rest.slice(0, close) : "";
    byId[attrs.id] = el;
  }
  const metas = [];
  const metaRe = /<meta\b([^>]*)>/g;
  while ((m = metaRe.exec(html)) !== null) metas.push(new FakeElement(doc, "meta", parseAttrs(m[1]), null));
  const h1 = /<h1\b([^>]*)>([\s\S]*?)<\/h1>/.exec(html);
  const heading = h1 ? new FakeElement(doc, "h1", parseAttrs(h1[1]), doc.body) : null;
  if (heading) heading.html = h1[2];
  doc.getElementById = (id) => byId[id] || null;
  doc.querySelector = (selector) => {
    if (selector === 'meta[name="csrf-token"]') return metas.find((el) => el.attrs.name === "csrf-token") || null;
    if (selector === ".topbar h1") return heading;
    throw new Error(`stub querySelector(${selector})`);
  };
  doc.addEventListener = () => {};
  return doc;
}

const clock = { now: Date.parse((INPUT.overview.meta || {}).server_time) || Date.parse("2026-01-01T12:00:00Z") };
Date.now = () => clock.now;
const timers = [];
let nextTimerId = 1;
function addTimer(fn, ms, every) {
  const id = nextTimerId;
  nextTimerId += 1;
  timers.push({ id, fn, due: clock.now + Math.max(0, Number(ms) || 0), every });
  return id;
}
const fakeSetTimeout = (fn, ms) => addTimer(fn, ms, 0);
const fakeSetInterval = (fn, ms) => addTimer(fn, ms, Math.max(1, Number(ms) || 1));
const fakeClearTimer = (id) => {
  const i = timers.findIndex((t) => t.id === id);
  if (i >= 0) timers.splice(i, 1);
};
async function flush(rounds = 5) {
  for (let i = 0; i < rounds; i += 1) await new Promise((resolve) => setImmediate(resolve));
}
async function advance(ms) {
  const end = clock.now + ms;
  for (let guard = 0; guard < 100000; guard += 1) {
    let next = null;
    for (const t of timers) if (t.due <= end && (!next || t.due < next.due)) next = t;
    if (!next) break;
    clock.now = next.due;
    if (next.every) next.due += next.every; else fakeClearTimer(next.id);
    try { next.fn(); } catch (err) { errors.push(describe(err)); }
    await flush(2);
  }
  clock.now = end;
}

function makeServer(overview) {
  const state = JSON.parse(JSON.stringify(overview));
  const findUnit = (slug) => state.units.find((u) => u.slug === slug);
  const snapshot = () => Object.assign({}, state, {
    meta: Object.assign({}, state.meta, { server_time: new Date(clock.now + h.serverOffsetMs).toISOString() }),
  });
  return {
    state,
    respond(req) {
      const url = new URL(req.url, "http://testserver");
      if (req.method === "GET" && url.pathname === "/api/overview") return { json: snapshot() };
      const m = /^\/api\/units\/([^/]+)\/([a-z-]+)$/.exec(url.pathname);
      if (req.method === "POST" && m) {
        const u = findUnit(decodeURIComponent(m[1]));
        if (!u) return { status: 404, text: "<h1>Not Found</h1>" };
        const reply = (extra) => ({ json: Object.assign({ ok: true, unit: u, logs: state.logs }, extra || {}) });
        if (m[2] === "update") {
          Object.assign(u, JSON.parse(req.body || "{}"));
          return reply();
        }
        if (m[2] === "toggle") {
          u.power = u.power === "ON" ? "OFF" : "ON";
          return reply();
        }
        if (m[2] === "ota-update") return reply({ ota: { ok: true, new_version: "feedface0000", restarting: true } });
      }
      if (req.method === "POST" && url.pathname === "/api/ota-update-all") {
        const results = {};
        for (const u of state.units) results[u.slug] = { ok: true, new_version: "feedface0000" };
        return { json: { ok: true, results, units: state.units, logs: state.logs } };
      }
      if (req.method === "POST" && url.pathname === "/api/sync-config") {
        const synced = { units: state.units.length, schedules: state.schedules.length, units_disabled: 0,
          schedules_deleted: 0 };
        return { json: Object.assign({ ok: true, synced }, snapshot()) };
      }
      return { status: 404, text: "<h1>Not Found</h1>" };
    },
  };
}

function makeResponse(spec) {
  const status = spec.status || 200;
  const isJson = spec.json !== undefined;
  const body = isJson ? JSON.stringify(spec.json) : String(spec.text || "");
  const type = spec.contentType || (isJson ? "application/json" : "text/html; charset=utf-8");
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: STATUS_TEXT[status] || "",
    headers: { get: (name) => (String(name).toLowerCase() === "content-type" ? type : null) },
    json: async () => JSON.parse(body),
    text: async () => body,
  };
}

function fakeFetch(url, opts) {
  const options = opts || {};
  const req = {
    url: String(url),
    method: String(options.method || "GET").toUpperCase(),
    headers: Object.assign({}, options.headers || {}),
    body: options.body === undefined ? null : options.body,
    credentials: options.credentials || null,
    signal: Boolean(options.signal),
  };
  h.requests.push(req);
  return new Promise((resolve, reject) => {
    let settled = false;
    const deliver = (spec) => {
      if (settled) return;
      settled = true;
      if (spec.networkError) reject(new TypeError(spec.networkError));
      else resolve(makeResponse(spec));
    };
    // Like a browser: aborting the request's signal rejects the pending fetch.
    const signal = options.signal;
    if (signal) {
      const onAbort = () => {
        if (settled) return;
        settled = true;
        h.aborted.push(req.url);
        reject(new Error("The operation was aborted."));
      };
      if (signal.aborted) {
        onAbort();
        return;
      }
      signal.addEventListener("abort", onAbort);
    }
    if (h.hold && h.hold(req)) h.held.push({ req, deliver });
    else deliver(h.respond(req));
  });
}

const h = {
  html: INPUT.html,
  clock,
  requests: [],
  held: [],
  aborted: [],
  confirms: [],
  confirmAnswer: true,
  serverOffsetMs: 0,
  hold: null,
  doc: null,
  text: stripTags,
  flush,
  advance,
  respond: (req) => h.server.respond(req),
  async start() {
    h.doc = makeDocument(h.html);
    const win = { document: h.doc, confirm: (msg) => { h.confirms.push(String(msg)); return h.confirmAnswer; } };
    const run = new Function("window", "document", "fetch", "setTimeout", "setInterval", "clearTimeout",
      "clearInterval", "confirm", fs.readFileSync(APP_PATH, "utf8"));
    run(win, h.doc, fakeFetch, fakeSetTimeout, fakeSetInterval, fakeClearTimer, fakeClearTimer, win.confirm);
    await flush();
  },
  async release(spec) {
    const item = h.held.shift();
    item.deliver(spec || h.respond(item.req));
    await flush();
  },
  byId: (id) => h.doc.getElementById(id),
  grid: () => h.doc.getElementById("units-grid"),
  button(match, text) {
    return h.grid().querySelectorAll("button").find((b) =>
      Object.entries(match).every(([k, v]) => b.dataset[k] === v)
      && (text === undefined || stripTags(b.html) === text)) || null;
  },
  cards: () => h.grid().innerHTML.split("<article").slice(1).map((c) => stripTags(`<article${c}`)),
  // Press a button, let something happen, release over the button that is then in its place. A browser makes the
  // click itself when that is the same element and, for a touch, whenever the finger leaves the screen.
  async press(find, meanwhile, pointerType = "mouse", mouseButton = 0) {
    const began = find();
    began.dispatch("pointerdown", { pointerType, button: mouseButton });
    await meanwhile();
    const ended = find();
    ended.dispatch("pointerup", { pointerType, button: mouseButton });
    if (mouseButton === 0 && (ended === began || pointerType === "touch")) ended.click();
    await flush();
  },
  posts: () => h.requests.filter((r) => r.method === "POST"),
  notice() {
    const box = h.doc.getElementById("notice");
    const text = h.doc.getElementById("notice-text");
    return box && text ? { hidden: box.hidden, text: text.textContent, className: box.className } : null;
  },
};
h.server = makeServer(INPUT.overview);

setImmediate(async () => {
  let result = null;
  let failure = null;
  try {
    result = await scenario(h);
  } catch (err) {
    failure = String((err && err.stack) || err);
  }
  await flush();
  process.stdout.write(`${JSON.stringify({ result, failure, unhandled, errors })}\n`);
});
"""


def run_dashboard_script(html: str, overview: Dict[str, Any], scenario: str) -> Dict[str, Any]:
    """Run `app.js` under node with the stub DOM and a scenario, and return what it reports.

    Args:
        html: Dashboard HTML as Django rendered it.
        overview: `/api/overview` payload the fake server starts from.
        scenario: JavaScript source defining `async function scenario(h)`.

    Returns:
        The scenario's return value plus any unhandled rejections and listener errors.

    Raises:
        AssertionError: If node is missing, node fails or the scenario throws.

    """
    if NODE is None:
        raise AssertionError("node is required for the app.js tests on CI (the CI environment variable is set)")
    with tempfile.TemporaryDirectory() as tmp:
        script: Path = Path(tmp) / "harness.js"
        script.write_text(HARNESS_JS + "\n" + scenario, encoding="utf-8")
        data: Path = Path(tmp) / "input.json"
        data.write_text(json.dumps({"html": html, "overview": overview}), encoding="utf-8")
        proc: subprocess.CompletedProcess[str] = subprocess.run(
            [NODE, str(script), str(APP_JS), str(data)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            cwd=tmp,
        )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise AssertionError(f"node exited with {proc.returncode}: {proc.stderr}")
    report: Dict[str, Any] = json.loads(proc.stdout.strip().splitlines()[-1])
    if report["failure"]:
        raise AssertionError(f"scenario failed: {report['failure']}")
    return report


@unittest.skipIf(NODE is None and not NODE_REQUIRED, "node is not installed")
class DashboardScriptTests(WebUIApiTestBase):
    """Behaviour of app.js in the rendered dashboard, driven through node."""

    def setUp(self) -> None:
        """Render the dashboard and its overview the way a browser first loads them."""
        super().setUp()
        self.browser: Client = Client(enforce_csrf_checks=True)
        page = self.browser.get("/")
        self.assertEqual(page.status_code, 200)
        self.html: str = page.content.decode("utf-8")
        self.overview: Dict[str, Any] = self.client.get("/api/overview").json()

    def run_script(self, scenario: str, *, clean: bool = True) -> Any:
        """Run a scenario against the rendered dashboard.

        Args:
            scenario: JavaScript source defining `async function scenario(h)`.
            clean: Also require that no promise rejection or listener error went unhandled.

        Returns:
            The scenario's return value.

        """
        report: Dict[str, Any] = run_dashboard_script(self.html, self.overview, scenario)
        if clean:
            self.assertEqual(report["unhandled"], [], "unhandled promise rejections")
            self.assertEqual(report["errors"], [], "errors in event listeners")
        return report["result"]

    def test_every_post_carries_the_csrf_token_that_django_accepts(self) -> None:
        """Every POST app.js sends carries the page's CSRF token, and Django accepts it."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              await h.start();
              const slug = h.server.state.units[0].slug;
              h.button({ slug, action: "toggle" }).click(); await h.flush();
              h.button({ slug, action: "ota" }).click(); await h.flush();
              h.button({ slug, field: "mode", value: "HEAT" }).click(); await h.flush();
              h.button({ slug, action: "temp-step" }, "+").click(); await h.flush();
              h.byId("btn-ota-all").click(); await h.flush();
              h.byId("btn-sync-config").click(); await h.flush();
              h.byId("btn-refresh").click(); await h.flush();
              return { requests: h.requests };
            }
            """
        )
        match = re.search(r'<meta name="csrf-token" content="([^"]+)">', self.html)
        assert match is not None
        token: str = match.group(1)
        posts: List[Dict[str, Any]] = [r for r in result["requests"] if r["method"] == "POST"]
        endpoints: set[str] = {r["url"].rsplit("/", 1)[-1] for r in posts}
        self.assertEqual(endpoints, {"ota-update", "update", "ota-update-all", "sync-config"})
        for req in posts:
            with self.subTest(url=req["url"]):
                self.assertEqual(req["headers"].get("X-CSRFToken"), token)

        # Replay exactly what app.js sent, plus the cookie and Origin the browser adds itself.
        for req in posts:
            body: str = req["body"] or ""
            content_type: str = req["headers"].get("Content-Type", "")
            with self.subTest(replay=req["url"]):
                resp = self.browser.generic(
                    "POST",
                    req["url"],
                    data=body,
                    content_type=content_type,
                    HTTP_X_CSRFTOKEN=req["headers"].get("X-CSRFToken", ""),
                    HTTP_ORIGIN="http://testserver",
                )
                self.assertEqual(resp.status_code, 200, resp.content[:300])
                self.assertTrue(resp.json()["ok"], resp.json())
                refused = self.browser.generic(
                    "POST", req["url"], data=body, content_type=content_type, HTTP_ORIGIN="http://testserver"
                )
                self.assertEqual(refused.status_code, 403)

    def test_failures_are_shown_instead_of_failing_silently(self) -> None:
        """Every kind of failure is shown in the message area."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const out = {};
              let overviewCalls = 0;
              h.respond = (req) => {
                if (req.url.startsWith("/api/overview") && overviewCalls++ === 0) {
                  return { status: 502, text: "<html><body>Bad Gateway</body></html>" };
                }
                return h.server.respond(req);
              };
              await h.start();
              out.badLoad = { notice: h.notice(), buttons: h.grid().querySelectorAll("button").length };
              await h.advance(16000);
              out.recovered = { notice: h.notice(), buttons: h.grid().querySelectorAll("button").length };

              const slug = h.server.state.units[0].slug;
              const unit = h.server.state.units[0];
              h.respond = (req) => req.url === "/api/sync-config"
                ? { status: 500, text: "<h1>Server Error (500)</h1>" } : h.server.respond(req);
              h.byId("btn-sync-config").click(); await h.flush();
              out.sync500 = { notice: h.notice(), buttons: h.grid().querySelectorAll("button").length };

              h.respond = (req) => req.url.endsWith("/update")
                ? { networkError: "Failed to fetch" } : h.server.respond(req);
              h.button({ slug, action: "toggle" }).click(); await h.flush();
              out.network = { notice: h.notice() };
              // The failed request must not leave the page believing a request is still in flight.
              const getsBefore = h.requests.filter((r) => r.method === "GET").length;
              await h.advance(16000);
              out.network.reloads = h.requests.filter((r) => r.method === "GET").length - getsBefore;

              h.respond = (req) => req.url.endsWith("/update")
                ? { status: 400, json: { ok: false, error: "mode must be one of: COOL, HEAT", field: "mode",
                    unit, logs: [] } }
                : h.server.respond(req);
              h.button({ slug, field: "mode", value: "DRY" }).click(); await h.flush();
              out.badRequest = { notice: h.notice() };

              const down = "Command failed: Unreachable at 127.0.0.1:8081 (connection refused)";
              h.respond = (req) => req.url.endsWith("/update")
                ? { json: { ok: false, error: down, unit: Object.assign({}, unit, { is_online: false,
                    last_error: down }), logs: [] } }
                : h.server.respond(req);
              h.button({ slug, action: "toggle" }).click(); await h.flush();
              out.agentDown = { notice: h.notice(), card: h.cards()[0] };

              h.respond = (req) => h.server.respond(req);
              const dismiss = h.byId("notice-dismiss");
              if (dismiss) dismiss.click();
              out.dismissed = { notice: h.notice() };
              return out;
            }
            """
        )
        self.assertIsNotNone(result["badLoad"]["notice"])
        self.assertFalse(result["badLoad"]["notice"]["hidden"])
        self.assertIn("HTTP 502", result["badLoad"]["notice"]["text"])
        self.assertTrue(result["recovered"]["notice"]["hidden"], "a later successful reload clears the message")
        self.assertGreater(result["recovered"]["buttons"], 0)

        self.assertIn("Sync Home Config failed", result["sync500"]["notice"]["text"])
        self.assertIn("HTTP 500", result["sync500"]["notice"]["text"])
        self.assertEqual(result["sync500"]["buttons"], result["recovered"]["buttons"], "units stay on screen")

        self.assertIn("Cannot reach the WebUI server", result["network"]["notice"]["text"])
        self.assertIn("Failed to fetch", result["network"]["notice"]["text"])
        self.assertGreaterEqual(result["network"]["reloads"], 1, "timed reloads go on after a network error")
        self.assertIn("mode must be one of", result["badRequest"]["notice"]["text"])
        self.assertIn("Command failed: Unreachable", result["agentDown"]["notice"]["text"])
        self.assertIn("notice-error", result["agentDown"]["notice"]["className"])
        self.assertIn("Offline: Pi not reachable", result["agentDown"]["card"])
        self.assertTrue(result["dismissed"]["notice"]["hidden"])

    def test_quick_taps_add_up_and_pending_controls_ignore_repeat_clicks(self) -> None:
        """Quick temperature taps add up and pending controls ignore repeat clicks."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const out = {};
              h.server.state.units[0].target_temp = 22.0;
              await h.start();
              const slug = h.server.state.units[0].slug;
              const temps = () => h.posts().filter((r) => r.url.endsWith("/update"))
                .map((r) => JSON.parse(r.body).target_temp);
              h.hold = (req) => req.method === "POST";

              const plus = () => h.button({ slug, action: "temp-step" }, "+");
              plus().click(); plus().click(); plus().click(); await h.flush();
              out.firstPending = { temps: temps(), card: h.cards()[0] };
              await h.release();
              out.secondPending = { temps: temps() };
              await h.release();
              out.settled = { temps: temps(), held: h.held.length, card: h.cards()[0] };

              let before = h.posts().length;
              h.button({ slug, action: "toggle" }).click();
              h.button({ slug, action: "toggle" }).click();
              await h.flush();
              out.toggle = { newPosts: h.posts().length - before,
                locked: h.button({ slug, action: "toggle" }).getAttribute("aria-disabled"),
                busy: /aria-busy="true"/.test(h.grid().innerHTML) };
              await h.release();

              h.confirmAnswer = false;
              before = h.posts().length;
              h.button({ slug, action: "ota" }).click(); await h.flush();
              out.otaCancelled = { newPosts: h.posts().length - before, confirms: h.confirms.length };
              h.confirmAnswer = true;
              before = h.posts().length;
              h.button({ slug, action: "ota" }).click(); await h.flush();
              h.button({ slug, action: "ota" }).click(); await h.flush();
              // The agent restarts after OTA, so a temperature tap must not queue behind the push.
              h.button({ slug, action: "temp-step" }, "+").click(); await h.flush();
              const ota = h.button({ slug, action: "ota" });
              out.otaPending = { newPosts: h.posts().length - before, label: h.text(ota.html),
                locked: ota.getAttribute("aria-disabled") };
              out.stepDuringOta = h.button({ slug, action: "temp-step" }, "+").getAttribute("aria-disabled");
              await h.release();
              out.otaDone = { label: h.text(h.button({ slug, action: "ota" }).html), notice: h.notice(),
                newPosts: h.posts().length - before, held: h.held.length };

              before = h.posts().length;
              h.byId("btn-ota-all").click(); await h.flush();
              h.byId("btn-ota-all").click(); await h.flush();
              out.otaAllPending = { newPosts: h.posts().length - before, label: h.byId("btn-ota-all").textContent,
                locked: h.byId("btn-ota-all").getAttribute("aria-disabled"),
                unitOta: h.button({ slug, action: "ota" }).getAttribute("aria-disabled") };
              await h.release();
              out.otaAllDone = { label: h.byId("btn-ota-all").textContent, notice: h.notice(),
                locked: h.byId("btn-ota-all").getAttribute("aria-disabled") };
              h.hold = null;
              h.byId("btn-refresh").click(); await h.flush();
              out.afterRefresh = { notice: h.notice(), last: h.requests[h.requests.length - 1].url };
              return out;
            }
            """
        )
        self.assertEqual(result["firstPending"]["temps"], [22.5], "one request while the first is pending")
        self.assertIn("23.5°C", result["firstPending"]["card"], "the card shows the requested value")
        self.assertEqual(result["secondPending"]["temps"], [22.5, 23.5], "the later taps are sent together")
        self.assertEqual(result["settled"]["temps"], [22.5, 23.5])
        self.assertEqual(result["settled"]["held"], 0)
        self.assertIn("23.5°C", result["settled"]["card"])

        self.assertEqual(result["toggle"], {"newPosts": 1, "locked": "true", "busy": True})
        self.assertEqual(result["otaCancelled"], {"newPosts": 0, "confirms": 1})
        self.assertEqual(result["otaPending"], {"newPosts": 1, "label": "Pushing…", "locked": "true"})
        self.assertEqual(result["stepDuringOta"], "true")
        self.assertEqual(result["otaDone"]["label"], "Push OTA")
        self.assertIn("OTA pushed", result["otaDone"]["notice"]["text"])
        self.assertEqual((result["otaDone"]["newPosts"], result["otaDone"]["held"]), (1, 0), "no queued step")

        self.assertEqual(result["otaAllPending"]["newPosts"], 1)
        self.assertEqual(result["otaAllPending"]["label"], "Pushing OTA…")
        self.assertEqual(result["otaAllPending"]["locked"], "true")
        self.assertEqual(result["otaAllPending"]["unitOta"], "true")
        self.assertEqual(result["otaAllDone"]["label"], "OTA Update All RPi")
        self.assertIsNone(result["otaAllDone"]["locked"])
        self.assertIn("OTA pushed to 2 of 2 units", result["otaAllDone"]["notice"]["text"])
        self.assertEqual(result["afterRefresh"]["last"], "/api/overview?refresh=1")
        self.assertTrue(result["afterRefresh"]["notice"]["hidden"], "a manual refresh replaces the old message")

    def test_ota_message_repeats_only_what_the_agent_reported(self) -> None:
        """The OTA message repeats only what the agent reported."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              await h.start();
              const slug = h.server.state.units[0].slug;
              const unit = h.server.state.units[0];
              const replies = [
                { ok: true, new_version: "aaaa11112222", restarting: true },
                { ok: true, new_version: "bbbb11112222", restarting: false, restart_skipped_reason: "mock mode" },
                { ok: true, new_version: "cccc11112222", restarting: false },
                { ok: true, new_version: "dddd11112222", restarting: true, updated_files: ["cn105.py"] },
                { ok: true, new_version: "eeee11112222", restarting: true, updated_files: [] },
              ];
              const messages = [];
              for (const ota of replies) {
                h.respond = (req) => req.url.endsWith("/ota-update")
                  ? { json: { ok: true, ota, unit, logs: [] } } : h.server.respond(req);
                h.button({ slug, action: "ota" }).click(); await h.flush();
                messages.push(h.notice().text);
              }
              return { messages };
            }
            """
        )
        restarting, skipped, silent, changed, known = result["messages"]
        self.assertIn("version aaaa11112222", restarting)
        self.assertIn("Its agent restarts now.", restarting)
        self.assertIn("Restart skipped: mock mode.", skipped)
        self.assertNotIn("restart", silent.lower())
        self.assertIn("OTA pushed (version dddd11112222). Its agent restarts now.", changed)
        self.assertIn("OTA pushed (version eeee11112222, already installed). Its agent restarts now.", known)

    def test_fahrenheit_mode_steps_whole_degrees(self) -> None:
        """In Fahrenheit the setpoint steps by whole degrees within 16-31 C."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              h.server.state.units[0].target_temp = 16.0;
              await h.start();
              const slug = h.server.state.units[0].slug;
              if (h.byId("label-temp-unit").textContent.trim() !== "F") h.byId("btn-unit-toggle").click();
              const shown = () => {
                const m = /Target Setpoint - (\\S+) \\+/.exec(h.cards()[0]);
                return m ? m[1] : null;
              };
              const up = [shown()];
              for (let i = 0; i < 30; i += 1) {
                h.button({ slug, action: "temp-step" }, "+").click(); await h.flush();
                up.push(shown());
              }
              const down = [];
              for (let i = 0; i < 3; i += 1) {
                h.button({ slug, action: "temp-step" }, "-").click(); await h.flush();
                down.push(shown());
              }
              const sent = h.posts().map((r) => JSON.parse(r.body).target_temp);
              return { up, down, sent };
            }
            """
        )
        whole: List[str] = [f"{f}°F" for f in range(61, 89)]
        self.assertEqual(result["up"][: len(whole)], whole, "every whole degree from 61 to 88 °F is reachable")
        self.assertEqual(set(result["up"][len(whole) :]), {"88°F"}, "31 °C is the upper limit")
        self.assertEqual(result["down"], ["87°F", "86°F", "85°F"])
        for value in result["sent"]:
            self.assertTrue(16.0 <= value <= 31.0 and value * 2 == int(value * 2), value)

    def test_the_line_that_names_a_running_command_never_moves_the_controls(self) -> None:
        """The line is there before, during and after a command, so + stays under the finger between two taps."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const lines = () => h.grid().innerHTML.split("<article").slice(1)
                .map((card) => /<div class="unit-busy">([^<]*)<\\/div>\\s*<\\/div>\\s*<button/.exec(card)?.[1]);
              await h.start();
              const slug = h.server.state.units[0].slug;
              const out = { before: lines() };
              h.hold = (req) => req.method === "POST";
              h.button({ slug, action: "temp-step" }, "+").click(); await h.flush();
              out.during = lines();
              await h.release();
              out.after = lines();
              return out;
            }
            """
        )
        self.assertEqual(result["before"], ["&nbsp;", "&nbsp;"])
        self.assertEqual(result["during"], ["Sending…", "&nbsp;"])
        self.assertEqual(result["after"], ["&nbsp;", "&nbsp;"])

    def test_a_press_that_spans_a_redraw_counts_once(self) -> None:
        """The cards are redrawn whenever a reply arrives, also between the press and the release of a button."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              await h.start();
              const unit = h.server.state.units[0];
              unit.target_temp = 22.0;
              unit.power = "OFF";
              const redraw = async () => { h.byId("btn-refresh").click(); await h.flush(); };
              await redraw();
              const plus = () => h.button({ slug: unit.slug, action: "temp-step" }, "+");
              const minus = () => h.button({ slug: unit.slug, action: "temp-step" }, "-");
              const power = () => h.button({ slug: unit.slug, action: "toggle" });
              const sent = async (...press) => {
                const before = h.posts().length;
                await h.press(...press);
                return h.posts().slice(before).map((r) => JSON.parse(r.body));
              };
              const out = {};
              out.still = await sent(plus, async () => {});
              out.redrawn = await sent(plus, redraw);
              out.touch = await sent(plus, redraw, "touch");
              out.rightButton = await sent(plus, redraw, "mouse", 2);
              let button = plus;
              out.releasedElsewhere = await sent(() => button(), async () => { await redraw(); button = minus; });
              // Meanwhile the unit was switched on: the button now offers OFF, which nobody asked for.
              out.offersSomethingElse = await sent(power, async () => { unit.power = "ON"; await redraw(); });
              return out;
            }
            """
        )
        self.assertEqual(result["still"], [{"target_temp": 22.5}])
        self.assertEqual(result["redrawn"], [{"target_temp": 23}])
        self.assertEqual(result["touch"], [{"target_temp": 23.5}])
        self.assertEqual(result["rightButton"], [])
        self.assertEqual(result["releasedElsewhere"], [])
        self.assertEqual(result["offersSomethingElse"], [])

    def test_the_power_button_asks_for_the_state_it_offers(self) -> None:
        """The button sends OFF from a card that shows ON and ON from one that shows OFF, never "the other state"."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const [first, second] = h.server.state.units;
              first.power = "ON";
              second.power = "OFF";
              await h.start();
              // The remote control switches both units after the page has loaded.
              first.power = "OFF";
              second.power = "ON";
              for (const unit of [first, second]) {
                h.button({ slug: unit.slug, action: "toggle" }).click(); await h.flush();
              }
              return { posts: h.posts().map((r) => [r.url, JSON.parse(r.body)]), slugs: [first.slug, second.slug],
                power: [first.power, second.power],
                pressed: [first, second].map((u) => h.button({ slug: u.slug, action: "toggle" })
                  .getAttribute("aria-pressed")) };
            }
            """
        )
        first, second = result["slugs"]
        self.assertEqual(
            result["posts"],
            [[f"/api/units/{first}/update", {"power": "OFF"}], [f"/api/units/{second}/update", {"power": "ON"}]],
        )
        self.assertEqual(result["power"], ["OFF", "ON"])
        self.assertEqual(result["pressed"], ["false", "true"])

    def single_taps(self, step: float, fahrenheit: bool, temps: List[float]) -> Dict[str, List[float]]:
        """Tap + once and - once from each setpoint and return the setpoints the card asks for.

        Args:
            step: The unit's `target_temp_step`.
            fahrenheit: Whether the dashboard shows Fahrenheit.
            temps: Setpoints to start from, in Celsius.

        Returns:
            `up` and `down`: the requested setpoints, or the start value where the tap sent nothing.

        """
        return self.run_script(
            """
            async function scenario(h) {
              const [step, fahrenheit, temps] = %s;
              const unit = h.server.state.units[0];
              unit.target_temp_step = step;
              await h.start();
              if (fahrenheit) h.byId("btn-unit-toggle").click();
              const out = {};
              for (const [name, sign] of [["up", "+"], ["down", "-"]]) {
                out[name] = [];
                for (const start of temps) {
                  unit.target_temp = start;
                  h.byId("btn-refresh").click(); await h.flush();
                  const before = h.posts().length;
                  h.button({ slug: unit.slug, action: "temp-step" }, sign).click(); await h.flush();
                  const sent = h.posts().slice(before).map((r) => JSON.parse(r.body).target_temp);
                  out[name].push(sent.length ? sent[sent.length - 1] : start);
                }
              }
              return out;
            }
            """
            % json.dumps([step, fahrenheit, temps])
        )

    def test_a_tap_on_a_unit_with_half_degrees_moves_half_a_degree_or_one_fahrenheit(self) -> None:
        """From every setpoint: 0.5 C in Celsius, the nearest half degree to one F more or less in Fahrenheit."""
        temps: List[float] = [
            16.0, 16.5, 17.0, 17.5, 18.0, 18.5, 19.0, 19.5, 20.0, 20.5, 21.0, 21.5, 22.0, 22.5, 23.0, 23.5,
            24.0, 24.5, 25.0, 25.5, 26.0, 26.5, 27.0, 27.5, 28.0, 28.5, 29.0, 29.5, 30.0, 30.5, 31.0,
        ]  # fmt: skip
        self.assertEqual(self.single_taps(0.5, False, temps), {"up": [*temps[1:], 31.0], "down": [16.0, *temps[:-1]]})
        self.assertEqual(
            self.single_taps(0.5, True, temps),
            {
                "up": [
                    16.5, 17.0, 18.0, 18.5, 18.5, 19.0, 19.5, 20.0, 20.5, 21.0, 21.5, 22.0, 23.0, 23.5, 23.5, 24.0,
                    24.5, 25.0, 25.5, 26.0, 26.5, 27.0, 28.0, 28.5, 28.5, 29.0, 29.5, 30.0, 30.5, 31.0, 31.0,
                ],
                "down": [
                    16.0, 16.0, 16.5, 17.0, 17.0, 18.0, 18.5, 19.0, 19.5, 20.0, 20.5, 21.0, 21.5, 22.0, 22.0, 23.0,
                    23.5, 24.0, 24.5, 25.0, 25.5, 26.0, 26.5, 27.0, 27.0, 28.0, 28.5, 29.0, 29.5, 30.0, 30.5,
                ],
            },
        )  # fmt: skip

    def test_a_tap_on_a_whole_degree_unit_moves_a_whole_degree(self) -> None:
        """In both display units one tap moves such a unit to the next whole degree C, within 16 to 31."""
        temps: List[float] = [float(celsius) for celsius in range(16, 32)]
        for fahrenheit in (False, True):
            with self.subTest(fahrenheit=fahrenheit):
                self.assertEqual(
                    self.single_taps(1.0, fahrenheit, temps),
                    {
                        "up": [17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 31],
                        "down": [16, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30],
                    },
                )

    def test_card_shows_the_led_and_no_switch_control(self) -> None:
        """The GPIO strip shows the LED state and Push OTA only, even for a unit row that still has old switch keys."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const st = h.server.state;
              Object.assign(st.units[0], { power: "ON", led_state: true, led_gpio: 17 });
              Object.assign(st.units[1], { power: "OFF", led_state: false, button_gpio: 27, button_press_count: 4 });
              await h.start();
              const actions = h.grid().querySelectorAll("button").map((b) => b.dataset.action || "");
              return { cards: h.cards(), actions: [...new Set(actions)].sort() };
            }
            """
        )
        on, off = result["cards"]
        self.assertIn("MV5754A LED (GPIO17): ON", on)
        self.assertIn("MV5754A LED (GPIO17): OFF", off)
        for card in (on, off):
            self.assertNotIn("Switch", card)
            self.assertNotIn("GPIO27", card)
        self.assertEqual(result["actions"], ["", "ota", "temp-step", "toggle"])

    def test_a_wide_vane_the_unit_does_not_report_lights_no_chip(self) -> None:
        """An empty wide vane (not reported by the unit) lights no chip and says so; a reported one lights its chip."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const st = h.server.state;
              st.units[0].wide_vane = "";
              st.units[1].wide_vane = "|";
              await h.start();
              const lit = (slug) => h.grid().querySelectorAll("button")
                .filter((b) => b.dataset.slug === slug && b.dataset.field === "wide_vane"
                  && b.getAttribute("aria-pressed") === "true")
                .map((b) => b.dataset.value);
              return { cards: h.cards(), lit: [lit(st.units[0].slug), lit(st.units[1].slug)] };
            }
            """
        )
        unreported, reported = result["cards"]
        self.assertIn("Horizontal Wide Vane (not reported by this unit)", unreported)
        self.assertNotIn("not reported", reported)
        self.assertEqual(result["lit"], [[], ["|"]])

    def test_unit_badge_names_the_five_link_states(self) -> None:
        """Each link state has its own badge; a never-polled unit is not called unreachable."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const base = h.server.state.units[0];
              const down = "Poll failed: Unreachable at 127.0.0.1:8081 (connection refused: no agent listening)";
              const variants = [["a", "Alpha", true, false, true, ""], ["b", "Bravo", true, true, false, ""],
                ["c", "Charlie", true, false, false, "Pi reachable, but the CN105 link is down"],
                ["d", "Delta", false, false, false, down], ["e", "Echo", false, false, false, ""]];
              h.server.state.units = variants.map(([slug, name, online, mock, link, error]) => Object.assign({}, base,
                { slug, name, is_online: online, mock_mode: mock, cn105_connected: link, operating: true,
                  last_error: error, last_synced_at: null }));
              await h.start();
              return { cards: h.cards() };
            }
            """
        )
        online, simulated, no_link, offline, unchecked = result["cards"]
        self.assertIn("Online: AC responding", online)
        self.assertIn("Compressor: on", online)
        self.assertIn("Simulated: not a real AC", simulated)
        self.assertIn("Pi reachable, AC not responding", no_link)
        self.assertNotIn("Online: AC responding", no_link)
        self.assertNotIn("Compressor", no_link, "no compressor claim without a CN105 link")
        self.assertIn("Offline: Pi not reachable", offline)
        self.assertIn("Not checked yet", unchecked)
        self.assertNotIn("Offline", unchecked, "a unit nobody has asked yet is not called unreachable")

    def test_overview_reloads_on_a_timer_without_polling_agents(self) -> None:
        """The overview reloads on a timer while visible and idle, without polling agents."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const st = h.server.state;
              st.meta.poll_interval_seconds = 5;
              // The server clock runs an hour behind this browser; ages must use the server's clock.
              h.serverOffsetMs = -3600 * 1000;
              st.units[0].last_synced_at = new Date(h.clock.now - 3725 * 1000).toISOString();
              st.units[1].last_synced_at = null;
              await h.start();
              const out = { initial: h.requests.length, cards: h.cards() };
              await h.advance(4000);
              out.after4s = h.requests.length;
              await h.advance(1500);
              out.after5s = h.requests.length;
              h.hold = (req) => req.method === "GET";
              await h.advance(12000);
              out.whileHeld = h.requests.length;
              h.hold = null;
              await h.release();
              h.doc.visibilityState = "hidden";
              const beforeHidden = h.requests.length;
              await h.advance(30000);
              out.hiddenNew = h.requests.length - beforeHidden;
              h.doc.visibilityState = "visible";
              await h.advance(1000);
              out.visibleNew = h.requests.length - beforeHidden;
              out.urls = h.requests.map((r) => `${r.method} ${r.url}`);
              return out;
            }
            """
        )
        self.assertEqual(result["initial"], 1)
        self.assertEqual(result["after4s"], 1)
        self.assertEqual(result["after5s"], 2, "reloads every poll_interval_seconds")
        self.assertEqual(result["whileHeld"], 3, "no new reload while one is in flight")
        self.assertEqual(result["hiddenNew"], 0, "no reload while the tab is hidden")
        self.assertEqual(result["visibleNew"], 1)
        self.assertEqual(set(result["urls"]), {"GET /api/overview"}, "a timer never asks agents to poll")
        self.assertIn("Settings confirmed: 2 min ago", result["cards"][0])
        self.assertIn("No settings confirmed yet", result["cards"][1])

    def test_schedules_logs_and_versions_are_shown_and_escaped(self) -> None:
        """Schedules, logs and versions are shown, and every field from agents or YAML is escaped."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const st = h.server.state;
              const evil = %s;
              // Agents and units.yaml control every one of these fields.
              Object.assign(st.units[0], { name: evil, room: evil, model_name: evil, host: evil, ssh_command: evil,
                last_error: evil });
              st.meta.local_agent_version = "ba9876543210";
              st.units[0].agent_version = "0123456789ab";
              st.units[1].agent_version = "ba9876543210";
              st.units[1].running_version = evil;
              st.units.push(Object.assign({}, st.units[1], { slug: "third", name: "Third", agent_version: evil,
                running_version: "" }));
              st.schedules = [
                { name: "Morning off", unit_name: evil, time_of_day: "07:30", enabled: true, power: "OFF",
                  mode: "", target_temp: null, days: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] },
                { name: "<script>alert(2)</script>", unit_name: "Bedroom", time_of_day: "22:30", enabled: false,
                  power: "ON", mode: "COOL", target_temp: 24, days: ["mon", "fri"] },
              ];
              st.logs = [
                { unit_name: "Bedroom", summary: "Toggle FAILED: <b>no reply</b>", source: "webui", success: false,
                  created_at: new Date(h.clock.now - 90 * 1000).toISOString() },
                { unit_name: evil, summary: "Power ON", source: "webui", success: true,
                  created_at: new Date(h.clock.now - 7200 * 1000).toISOString() },
              ];
              await h.start();
              const slug = st.units[0].slug;
              h.respond = (req) => req.url.endsWith("/update")
                ? { json: { ok: false, error: `Toggle failed: ${evil}`, logs: st.logs } } : h.server.respond(req);
              h.button({ slug, action: "toggle" }).click(); await h.flush();
              const items = (id) => h.byId(id).innerHTML.split('class="list-item').slice(1).map(h.text);
              return { schedules: items("schedules-list"), logs: items("logs-list"), cards: h.cards(),
                notice: h.notice(), writes: h.doc.htmlWrites };
            }
            """
            % json.dumps(EVIL)
        )
        morning, night = result["schedules"]
        self.assertIn("Every day", morning)
        self.assertIn("Enabled", morning)
        self.assertIn("Disabled", night)
        self.assertIn("Mon, Fri", night)
        self.assertIn("<script>alert(2)</script>", night, "shown as text")

        failed, ok = result["logs"]
        self.assertIn("Failed", failed)
        self.assertIn("1 min ago", failed)
        self.assertNotIn("Failed", ok)
        self.assertIn("2 h ago", ok)

        self.assertIn("differs from this WebUI: push OTA", result["cards"][0])
        self.assertNotIn("differs from this WebUI", result["cards"][1])
        self.assertEqual(result["cards"][0].count(EVIL), 6, "name, room, model, host, SSH and error shown as text")
        self.assertIn(f"running {EVIL}", result["cards"][1])
        self.assertIn(f"Agent: {EVIL}", result["cards"][2])
        self.assertEqual(result["notice"]["text"], f"{EVIL}: Toggle failed: {EVIL}")
        for html in result["writes"]:
            for raw in ("<img", "<script", "<b>"):
                self.assertNotIn(raw, html)

    def test_running_and_installed_versions_and_skipped_restarts_are_shown(self) -> None:
        """A card tells the running code from the files on disk; OTA-all names agents that did not restart."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const st = h.server.state;
              st.meta.local_agent_version = "ba9876543210";
              Object.assign(st.units[0], { agent_version: "ba9876543210", running_version: "0123456789ab" });
              Object.assign(st.units[1], { agent_version: "ba9876543210", running_version: "ba9876543210" });
              await h.start();
              const cards = h.cards();
              const [first, second] = st.units;
              h.respond = (req) => req.url.endsWith("/api/ota-update-all")
                ? { json: { ok: true, units: st.units, logs: st.logs, results: {
                    [first.slug]: { ok: true, new_version: "ba9876543210", restarting: true },
                    [second.slug]: { ok: true, new_version: "ba9876543210", restarting: false,
                      restart_skipped_reason: "mock mode was requested" } } } }
                : h.server.respond(req);
              h.byId("btn-ota-all").click(); await h.flush();
              return { cards, notice: h.notice(), first: first.name, second: second.name };
            }
            """
        )
        pending, current = result["cards"]
        self.assertIn("running 0123456789ab", pending)
        self.assertIn("installed ba9876543210", pending)
        self.assertIn("restart pending", pending)
        self.assertNotIn("push OTA", pending, "the files on disk already match this WebUI")
        self.assertIn("Agent: ba9876543210", current)
        self.assertNotIn("restart pending", current)

        notice: str = result["notice"]["text"]
        self.assertIn("OTA pushed to 2 of 2 units.", notice)
        self.assertIn(f"Not restarted: {result['second']} (mock mode was requested).", notice)
        self.assertNotIn(f"{result['first']} (", notice)

    def test_focus_returns_to_the_control_that_was_used(self) -> None:
        """Re-rendering keeps keyboard focus on the control that was used."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              await h.start();
              const slug = h.server.state.units[0].slug;
              const attached = (el) => h.grid().querySelectorAll("button").includes(el);
              const describe = (el) => ({ action: el.dataset.action || null, field: el.dataset.field || null,
                value: el.dataset.value || null, text: h.text(el.html), attached: attached(el),
                locked: el.getAttribute("aria-disabled"), pressed: el.getAttribute("aria-pressed") });
              const out = {};
              const plus = h.button({ slug, action: "temp-step" }, "+");
              plus.focus(); plus.click(); await h.flush();
              out.afterStep = describe(h.doc.activeElement);

              h.hold = (req) => req.method === "POST";
              const chip = h.button({ slug, field: "fan_speed", value: "QUIET" });
              chip.focus(); chip.click(); await h.flush();
              out.whilePending = describe(h.doc.activeElement);
              h.hold = null;
              await h.release();
              out.afterChip = describe(h.doc.activeElement);
              out.fanChips = h.grid().querySelectorAll("button")
                .filter((b) => b.dataset.slug === slug && b.dataset.field === "fan_speed")
                .map((b) => [b.dataset.value, b.getAttribute("aria-pressed")]);
              out.power = h.button({ slug, action: "toggle" }).getAttribute("aria-pressed");
              await h.advance(16000);
              out.afterReload = describe(h.doc.activeElement);
              out.reloads = h.requests.filter((r) => r.method === "GET").length;
              return out;
            }
            """
        )
        self.assertEqual(result["afterStep"]["action"], "temp-step")
        self.assertEqual(result["afterStep"]["text"], "+")
        self.assertTrue(result["afterStep"]["attached"])
        self.assertEqual(result["whilePending"]["value"], "QUIET")
        self.assertEqual(result["whilePending"]["locked"], "true", "the pending chip keeps focus")
        self.assertTrue(result["whilePending"]["attached"])
        self.assertEqual(result["afterChip"]["value"], "QUIET")
        self.assertEqual(result["afterChip"]["pressed"], "true")
        self.assertTrue(result["afterChip"]["attached"])
        pressed: Dict[str, str] = dict(result["fanChips"])
        self.assertEqual(pressed.pop("QUIET"), "true")
        self.assertEqual(set(pressed.values()), {"false"})
        self.assertIn(result["power"], ("true", "false"))
        self.assertGreater(result["reloads"], 1)
        self.assertEqual(result["afterReload"]["value"], "QUIET", "a periodic reload keeps focus too")
        self.assertTrue(result["afterReload"]["attached"])

    def test_ota_pushes_never_overlap_with_each_other_or_with_unit_commands(self) -> None:
        """A unit OTA blocks OTA Update All, and OTA Update All locks every unit control."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              await h.start();
              const [first, second] = h.server.state.units.map((u) => u.slug);
              const attr = (match, text) => {
                const b = h.button(match, text);
                return b ? b.getAttribute("aria-disabled") : "missing";
              };
              const out = {};
              h.hold = (req) => req.method === "POST";
              h.button({ slug: first, action: "ota" }).click(); await h.flush();
              out.otaAllDuringUnitOta = h.byId("btn-ota-all").getAttribute("aria-disabled");
              h.byId("btn-ota-all").click(); await h.flush();
              out.postsDuringUnitOta = h.posts().map((r) => r.url);
              await h.release();
              out.otaAllAfterUnitOta = h.byId("btn-ota-all").getAttribute("aria-disabled");

              const before = h.posts().length;
              const confirmsBefore = h.confirms.length;
              h.byId("btn-ota-all").click(); await h.flush();
              out.otaAllConfirms = h.confirms.length - confirmsBefore;
              out.locks = {
                toggle: attr({ slug: second, action: "toggle" }),
                chip: attr({ slug: second, field: "mode", value: "HEAT" }),
                plus: attr({ slug: second, action: "temp-step" }, "+"),
                ota: attr({ slug: second, action: "ota" }),
              };
              out.card = h.cards()[1];
              h.button({ slug: second, field: "mode", value: "HEAT" }).click();
              h.button({ slug: second, action: "toggle" }).click();
              h.button({ slug: second, action: "temp-step" }, "+").click();
              await h.flush();
              out.postsDuringOtaAll = h.posts().slice(before).map((r) => r.url);
              await h.release();
              out.afterOtaAll = { toggle: attr({ slug: second, action: "toggle" }),
                chip: attr({ slug: second, field: "mode", value: "HEAT" }), held: h.held.length };
              return out;
            }
            """
        )
        slugs: List[str] = [u["slug"] for u in self.overview["units"]]
        self.assertEqual(result["otaAllDuringUnitOta"], "true")
        self.assertEqual(result["postsDuringUnitOta"], [f"/api/units/{slugs[0]}/ota-update"], "no second push")
        self.assertIsNone(result["otaAllAfterUnitOta"])
        self.assertEqual(result["otaAllConfirms"], 1, "OTA Update All asks before restarting every agent")
        self.assertEqual(set(result["locks"].values()), {"true"}, result["locks"])
        self.assertIn("Waiting for OTA Update All", result["card"])
        self.assertEqual(result["postsDuringOtaAll"], ["/api/ota-update-all"], "no unit command queued behind it")
        self.assertEqual(result["afterOtaAll"], {"toggle": None, "chip": None, "held": 0})

    def test_a_stale_background_reload_never_overwrites_newer_state(self) -> None:
        """A reload that started before a command finished is dropped."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              const st = h.server.state;
              st.meta.poll_interval_seconds = 5;
              await h.start();
              const slug = st.units[0].slug;
              const pressed = () => h.button({ slug, action: "toggle" }).getAttribute("aria-pressed");
              const out = { initial: pressed() };
              h.hold = (req) => req.method === "GET";
              await h.advance(5500);
              out.heldReloads = h.held.length;
              // The snapshot the held reload would have carried, taken before the toggle.
              const stale = JSON.parse(JSON.stringify(h.server.respond({ method: "GET", url: "/api/overview" })));
              h.hold = null;
              h.button({ slug, action: "toggle" }).click(); await h.flush();
              out.afterToggle = pressed();
              await h.release(stale);
              out.afterStale = pressed();
              return out;
            }
            """
        )
        self.assertEqual(result["heldReloads"], 1)
        self.assertNotEqual(result["afterToggle"], result["initial"])
        self.assertEqual(result["afterStale"], result["afterToggle"], "the older snapshot was dropped")

    def test_timer_reloads_never_run_faster_than_every_five_seconds(self) -> None:
        """A poll_interval_seconds below 5 is raised to 5 in the browser as well."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              h.server.state.meta.poll_interval_seconds = 1;
              await h.start();
              const gets = () => h.requests.filter((r) => r.method === "GET").length;
              await h.advance(4500);
              const before5s = gets();
              await h.advance(1000);
              return { before5s, after5s: gets() };
            }
            """
        )
        self.assertEqual(result, {"before5s": 1, "after5s": 2})

    def test_a_request_the_server_never_answers_is_given_up_after_a_deadline(self) -> None:
        """A silent network drop unlocks the controls with a message and lets reloads resume."""
        result: Any = self.run_script(
            """
            async function scenario(h) {
              await h.start();
              const slug = h.server.state.units[0].slug;
              const toggle = () => h.button({ slug, action: "toggle" });
              const gets = () => h.requests.filter((r) => r.method === "GET").length;
              const out = {};
              h.hold = (req) => req.method === "POST";
              toggle().click(); await h.flush();
              const getsBefore = gets();
              await h.advance(39000);
              out.before = { label: h.text(toggle().html), locked: toggle().getAttribute("aria-disabled"),
                noticeHidden: h.notice().hidden, reloads: gets() - getsBefore };
              await h.advance(2000);
              out.after = { label: h.text(toggle().html), locked: toggle().getAttribute("aria-disabled"),
                notice: h.notice(), aborted: h.aborted.slice() };
              h.hold = null;
              const getsAfter = gets();
              await h.advance(16000);
              out.reloadsAfter = gets() - getsAfter;
              out.everyRequestHasASignal = h.requests.every((r) => r.signal);
              return out;
            }
            """
        )
        slug: str = self.overview["units"][0]["slug"]
        self.assertEqual(
            result["before"], {"label": "Switching…", "locked": "true", "noticeHidden": True, "reloads": 0}
        )
        self.assertIn(result["after"]["label"], ("POWER ON", "POWER OFF"))
        self.assertIsNone(result["after"]["locked"])
        self.assertIn("did not answer within 40 s", result["after"]["notice"]["text"])
        self.assertEqual(result["after"]["aborted"], [f"/api/units/{slug}/update"])
        self.assertGreaterEqual(result["reloadsAfter"], 1, "timed reloads resume")
        self.assertTrue(result["everyRequestHasASignal"])


def css_rules(css: str) -> List[tuple[str, str]]:
    """Split a stylesheet into `(selector, declarations)` pairs, including rules inside `@media`.

    Args:
        css: Stylesheet text.

    Returns:
        Selector and declaration block pairs in source order.

    """
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def css_custom_properties(css: str) -> Dict[str, str]:
    """Collect the custom properties declared on `:root`.

    Args:
        css: Stylesheet text.

    Returns:
        Mapping of property name to value.

    """
    props: Dict[str, str] = {}
    for selector, body in css_rules(css):
        if selector == ":root":
            props.update(dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body)))
    return props


def declaration(body: str, name: str) -> Optional[str]:
    """Return the value of one declaration in a rule body.

    Args:
        body: Declaration block.
        name: Property name.

    Returns:
        The value, or `None` if the property is not set.

    """
    match = re.search(rf"(?:^|;|\s){re.escape(name)}\s*:\s*([^;]+);", body)
    return match.group(1).strip() if match else None


def contrast_ratio(foreground: str, background: str) -> float:
    """Compute the WCAG 2.x contrast ratio of two `#rrggbb` colours.

    Args:
        foreground: Text colour.
        background: Background colour.

    Returns:
        Contrast ratio between 1 and 21.

    """

    def luminance(colour: str) -> float:
        """Relative luminance of a `#rrggbb` colour.

        Args:
            colour: Hex colour.

        Returns:
            Relative luminance.

        """
        channels: List[float] = [int(colour.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        linear: List[float] = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


class DashboardStyleTests(unittest.TestCase):
    """Layout and contrast rules in style.css."""

    def setUp(self) -> None:
        """Read the stylesheet shipped in the package."""
        self.css: str = STYLE_CSS.read_text(encoding="utf-8")
        self.rules: List[tuple[str, str]] = css_rules(self.css)
        self.props: Dict[str, str] = css_custom_properties(self.css)

    def resolve(self, value: str) -> str:
        """Resolve a `var(--name)` reference against `:root`.

        Args:
            value: Declared value.

        Returns:
            The literal colour.

        """
        match = re.fullmatch(r"var\((--[\w-]+)\)", value.strip())
        return self.props[match.group(1)].strip() if match else value.strip()

    def test_grids_and_rows_fit_narrow_phones(self) -> None:
        """Grids and rows fit narrow phone screens."""
        self.assertNotIn("minmax(360px", self.css)
        for selector in (".units-grid", ".bottom-panels"):
            with self.subTest(selector=selector):
                bodies: List[str] = [body for sel, body in self.rules if sel == selector]
                self.assertTrue(bodies)
                self.assertIn("minmax(min(360px, 100%), 1fr)", declaration(bodies[0], "grid-template-columns") or "")
        for selector in (".topbar-actions", ".gpio-strip"):
            with self.subTest(selector=selector):
                values: List[Optional[str]] = [
                    declaration(body, "flex-wrap") for sel, body in self.rules if sel == selector
                ]
                self.assertIn("wrap", values)
        self.assertRegex(self.css, r"@media \(max-width: \d+px\)")

    def test_small_text_meets_wcag_aa_contrast(self) -> None:
        """Small coloured text meets the WCAG AA contrast ratio."""
        panel: str = self.resolve("var(--panel)")
        pairs: List[tuple[str, str]] = [(".unit-error", panel), (".unit-busy", panel)]
        for selector in (
            ".notice-error",
            ".notice-info",
            ".badge-online",
            ".badge-sim",
            ".badge-nolink",
            ".badge-offline",
            ".badge-unknown",
            ".tag-off",
        ):
            pairs.append((selector, ""))
        for selector, fixed_background in pairs:
            with self.subTest(selector=selector):
                bodies: List[str] = [
                    body for sel, body in self.rules if selector in [s.strip() for s in sel.split(",")]
                ]
                self.assertTrue(bodies, f"{selector} has no rule")
                colour: Optional[str] = next((declaration(b, "color") for b in bodies if declaration(b, "color")), None)
                background: Optional[str] = fixed_background or next(
                    (declaration(b, "background") for b in bodies if declaration(b, "background")), None
                )
                assert colour is not None and background is not None
                self.assertGreaterEqual(contrast_ratio(self.resolve(colour), self.resolve(background)), 4.5)

    def test_locked_controls_look_locked(self) -> None:
        """Every control app.js locks with aria-disabled is dimmed, the -/+ steps included."""
        for control in (".btn", ".chip", ".power-btn", ".step-btn"):
            with self.subTest(control=control):
                locked: str = f'{control}[aria-disabled="true"]'
                bodies: List[str] = [body for sel, body in self.rules if locked in [s.strip() for s in sel.split(",")]]
                self.assertTrue(bodies, f"{locked} has no rule")
                self.assertTrue(any(declaration(body, "opacity") for body in bodies))

    def test_message_stays_in_view_while_scrolling(self) -> None:
        """On a phone an error from a lower card is still seen at the top of the screen."""
        bodies: List[str] = [body for sel, body in self.rules if sel == ".notice-area"]
        self.assertTrue(bodies)
        self.assertEqual(declaration(bodies[0], "position"), "sticky")
        self.assertEqual(declaration(bodies[0], "top"), "0")


class DashboardScriptSourceTests(unittest.TestCase):
    """Guards in app.js checked without node, so they hold even where the node tests are skipped."""

    def setUp(self) -> None:
        """Read the script shipped in the package."""
        self.source: str = APP_JS.read_text(encoding="utf-8")

    def function_body(self, name: str) -> str:
        """Return the source of one top-level function of app.js.

        Args:
            name: Function name.

        Returns:
            The function's source up to its closing brace at the same indentation.

        """
        match = re.search(rf"\n(  )(?:async )?function {name}\(.*?\n\1\}}\n", self.source, flags=re.S)
        assert match is not None, f"{name} not found in app.js"
        return match.group(0)

    def test_every_post_sends_the_csrf_token(self) -> None:
        """All requests go through apiCall, which adds X-CSRFToken from the page's meta tag to every POST."""
        self.assertEqual(len(re.findall(r"\bfetch\(", self.source)), 1, "apiCall is the only caller of fetch")
        api_call: str = self.function_body("apiCall")
        self.assertRegex(
            api_call, r'if \(method !== "GET"\) \{(?:\s*//[^\n]*)*\s*opts\.headers\["X-CSRFToken"\] = csrfToken\(\);'
        )
        self.assertIn('meta[name="csrf-token"]', self.function_body("csrfToken"))

    def test_only_the_refresh_button_asks_agents_to_poll(self) -> None:
        """The timer reloads the stored overview; only Refresh Status passes refresh=true."""
        self.assertIn("setInterval(onTick, TICK_MS)", self.source)
        self.assertIn("loadOverview(false, true)", self.function_body("onTick"))
        self.assertEqual(re.findall(r"loadOverview\(true\b[^)]*\)", self.source), ["loadOverview(true)"])
        self.assertRegex(self.source, r'runGlobalAction\("refresh", \(\) => loadOverview\(true\)\)')


class DashboardTemplateTests(WebUIApiTestBase):
    """Static parts of the dashboard page."""

    def test_page_brings_its_own_icon(self) -> None:
        """The icon is in the page itself, so that no browser asks for `/favicon.ico`."""
        page: str = self.client.get("/").content.decode("utf-8")
        icons: List[str] = re.findall(r'<link rel="icon" type="image/png" href="data:image/png;base64,([^"]+)">', page)
        self.assertEqual(len(icons), 1)
        self.assertEqual(base64.b64decode(icons[0], validate=True)[:8], bytes.fromhex("89504e470d0a1a0a"))

    def test_page_has_a_message_region_and_says_schedules_are_not_run(self) -> None:
        """The page has a message region and says schedules are not executed."""
        page: str = self.client.get("/").content.decode("utf-8")
        self.assertIn('role="status"', page)
        self.assertIn('id="notice-text"', page)
        self.assertIn("not executed yet", page)
