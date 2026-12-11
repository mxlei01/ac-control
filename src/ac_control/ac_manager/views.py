"""Views and REST endpoints for the Mitsubishi AC Control WebUI.

No authentication is embedded in this repository so it can be shared publicly
and run directly on a private home LAN or behind a reverse proxy. State-changing
POST endpoints are protected by Django's CSRF middleware: the dashboard exposes the
token in a `<meta name="csrf-token">` tag and every POST must send it as `X-CSRFToken`.
"""

from __future__ import annotations

import json
import logging
import math
from typing import Any, Dict, Optional

from django.core.management.base import CommandError
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from ac_control.ac_manager.client import (
    fetch_units_state,
    is_unanswered_note,
    push_unit_ota_update,
    send_unit_command,
    toggle_unit_power,
)
from ac_control.ac_manager.config_loader import (
    get_home_config_metadata,
    require_home_config,
    sync_from_home_config,
)
from ac_control.ac_manager.models import ACSchedule, ACUnit, CommandLog
from ac_control.rpi_agent.cn105 import FAN_MAP, MODE_MAP, POWER_MAP, VANE_MAP, WIDE_VANE_MAP
from ac_control.rpi_agent.ota import compute_agent_version

logger: logging.Logger = logging.getLogger(__name__)

CONTROL_CHOICES: Dict[str, Dict[str, int]] = {
    "power": POWER_MAP,
    "mode": MODE_MAP,
    "fan_speed": FAN_MAP,
    "vane": VANE_MAP,
    "wide_vane": WIDE_VANE_MAP,
}
CONTROL_FIELDS: tuple[str, ...] = ("power", "mode", "target_temp", "fan_speed", "vane", "wide_vane")


def _sync_and_log_notes() -> Dict[str, Any]:
    """Sync `AC_CONTROL_HOME` into SQLite and log each sync note once, as a WARNING.

    The loader only returns its notes, so a sync started from the WebUI reaches the journal
    through this log; the `sync_home_config` command prints them instead.

    Returns:
        The counts returned by `sync_from_home_config`.

    Raises:
        CommandError: If the YAML files are invalid.

    """
    counts: Dict[str, Any] = sync_from_home_config()
    for note in counts["notes"]:
        logger.warning("%s", note)
    return counts


def _ensure_initial_sync() -> None:
    """Automatically sync units from `AC_CONTROL_HOME` on first request if DB is empty.

    A populated database is served as is, even while `units.yaml` is briefly missing (being
    edited, replaced by git, or on an unavailable mount).

    Raises:
        CommandError: If the database is empty and the home has no `units.yaml`, or the YAML
            files are invalid.

    """
    if not ACUnit.objects.exists():
        require_home_config()
        _sync_and_log_notes()
        fetch_units_state(list(ACUnit.objects.filter(enabled=True)), refresh=False)


def _enabled_unit_or_404(slug: str) -> ACUnit:
    """Look up a unit that `units.yaml` still lists.

    A unit removed from `units.yaml` is disabled by the sync; its old address may now belong to
    another device, so no command or OTA push may reach it.

    Args:
        slug: Unit slug from the URL.

    Returns:
        The enabled unit.

    Raises:
        Http404: If no enabled unit has this slug.

    """
    return get_object_or_404(ACUnit, slug=slug, enabled=True)


def _parse_json_body(request: HttpRequest) -> Optional[Dict[str, Any]]:
    """Decode a JSON request body into a dictionary.

    Args:
        request: Incoming Django `HttpRequest`.

    Returns:
        Decoded JSON dictionary (empty for an empty body), or `None` if the body is not a
        JSON object.

    """
    if not request.body:
        return {}
    try:
        parsed: Any = json.loads(request.body.decode("utf-8"))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _validate_control_changes(payload: Dict[str, Any]) -> tuple[Dict[str, Any], str, str]:
    """Check control fields against the CN105 protocol before anything reaches an agent.

    Args:
        payload: Decoded request body.

    Returns:
        Tuple of `(changes, error, field)`. `changes` holds normalised values (upper-case
        strings, float temperature) for the fields present; `error` and `field` are empty
        unless a value is invalid.

    """
    changes: Dict[str, Any] = {}
    for field in CONTROL_FIELDS:
        value: Any = payload.get(field)
        if value is None:
            continue
        if field == "target_temp":
            number: float = math.nan
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    number = float(value)
                except OverflowError:
                    number = math.inf
            if not math.isfinite(number):
                return {}, "target_temp must be a finite number of degrees Celsius", field
            # Out-of-range temperatures are clamped to 16-31 C by the agent, as designed.
            changes[field] = number
            continue
        allowed: Dict[str, int] = CONTROL_CHOICES[field]
        if field in ("fan_speed", "vane") and isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        if not isinstance(value, str) or value.strip().upper() not in allowed:
            return {}, f"{field} must be one of: {', '.join(allowed)}", field
        changes[field] = value.strip().upper()
    return changes, "", ""


def _recent_logs() -> list[Dict[str, Any]]:
    """Serialize the 20 most recent command log entries.

    Returns:
        List of log dictionaries, newest first.

    """
    return [entry.to_dict() for entry in CommandLog.objects.select_related("unit").all()[:20]]


def _home_meta() -> Dict[str, Any]:
    """Return home metadata plus the local agent version and the server's clock.

    Returns:
        Metadata dictionary for the dashboard and JSON API.

    """
    meta: Dict[str, Any] = get_home_config_metadata()
    meta["local_agent_version"] = compute_agent_version()
    # Lets the browser age `last_synced_at` against the server clock rather than its own.
    meta["server_time"] = timezone.now().isoformat()
    return meta


def _unit_response(
    unit: ACUnit,
    *,
    status: int = 200,
    error: str = "",
    field: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> JsonResponse:
    """Build the common JSON answer for single-unit actions.

    Every answer has `ok`, `unit` and `logs`; a failed one also has `error` (and `field` for
    a rejected input value), whether the unit is simulated or a real agent. A `last_error` that only
    names readings the indoor unit did not answer (`is_unanswered_note`) is a note on the card, not a
    failure: a command that succeeded with it is answered with `ok` true.

    Args:
        unit: Unit to report.
        status: HTTP status code.
        error: Request error to report; when empty, the unit's own `last_error` decides `ok` (unless it is
            only the unanswered-readings note).
        field: Name of the rejected input field, if any.
        extra: Additional top-level keys.

    Returns:
        JSON response.

    """
    ok: bool = not error and unit.is_online and (not unit.last_error or is_unanswered_note(unit.last_error))
    body: Dict[str, Any] = {"ok": ok, "unit": unit.to_dict(), "logs": _recent_logs()}
    if not ok:
        body["error"] = error or unit.last_error or f"{unit.name} is offline"
    if field:
        body["field"] = field
    if extra:
        body.update(extra)
    return JsonResponse(body, status=status)


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    """Answer a request rejected by the CSRF middleware with JSON the dashboard can show.

    Args:
        request: Rejected request.
        reason: Django's explanation of the failure.

    Returns:
        HTTP 403 JSON response.

    """
    return JsonResponse(
        {"ok": False, "error": f"Request refused by CSRF protection: {reason} Reload the dashboard and retry."},
        status=403,
    )


def dashboard(request: HttpRequest) -> HttpResponse:
    """Render the main Mitsubishi AC Control WebUI dashboard.

    Args:
        request: Incoming HTTP request.

    Returns:
        Rendered dashboard HTML response.

    """
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    _ensure_initial_sync()
    # Sets the CSRF cookie; the template exposes the token for app.js in <meta name="csrf-token">.
    get_token(request)
    meta: Dict[str, Any] = _home_meta()
    units = ACUnit.objects.filter(enabled=True)
    schedules = ACSchedule.objects.select_related("unit").all()
    recent_logs = CommandLog.objects.select_related("unit").all()[:20]

    return render(
        request,
        "ac_manager/dashboard.html",
        {
            "meta": meta,
            "units": units,
            "schedules": schedules,
            "recent_logs": recent_logs,
        },
    )


def _overview_payload(units: list[ACUnit]) -> Dict[str, Any]:
    """Build the overview snapshot shared by the overview and sync endpoints.

    Args:
        units: Units to include.

    Returns:
        Dictionary with `meta`, `units`, `schedules` and `logs`.

    """
    schedules = ACSchedule.objects.select_related("unit").all()
    return {
        "meta": _home_meta(),
        "units": [u.to_dict() for u in units],
        "schedules": [s.to_dict() for s in schedules],
        "logs": _recent_logs(),
    }


def api_overview(request: HttpRequest) -> HttpResponse:
    """Return full JSON snapshot of all AC units, schedules, and recent logs.

    Refresh Status (`?refresh=1`) asks every enabled unit's agent at once (`fetch_units_state`), so
    it takes about as long as the slowest agent; the replies are stored here, in this request's thread.

    Args:
        request: Incoming HTTP request (`?refresh=1` triggers live CN105 polling).

    Returns:
        `JsonResponse` containing metadata, units, schedules, and command logs.

    """
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    _ensure_initial_sync()
    refresh: bool = request.GET.get("refresh", "0") in ("1", "true", "yes")
    units: list[ACUnit] = list(ACUnit.objects.filter(enabled=True))
    if refresh:
        units = fetch_units_state(units, refresh=True)
    return JsonResponse(_overview_payload(units))


def api_unit_update(request: HttpRequest, slug: str) -> HttpResponse:
    """Update a Mitsubishi AC unit's power, mode, target_temp, fan_speed, or vane.

    Args:
        request: Incoming POST request with JSON control fields.
        slug: Unique slug of the target `ACUnit`.

    Returns:
        `JsonResponse` with updated unit state and recent command log entries. Invalid input
        gives HTTP 400 with `error` and `field`; a failed command gives `ok: false` and `error`.

    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    unit: ACUnit = _enabled_unit_or_404(slug)
    payload: Optional[Dict[str, Any]] = _parse_json_body(request)
    if payload is None:
        return _unit_response(unit, status=400, error="Request body must be a JSON object")

    changes, error, field = _validate_control_changes(payload)
    if error:
        return _unit_response(unit, status=400, error=error, field=field)
    if not changes:
        return _unit_response(unit, status=400, error="No valid control fields provided")

    try:
        unit = send_unit_command(unit, changes, source="webui")
    except Exception:
        # Backstop so a bug never turns into an HTML 500 page for the dashboard.
        logger.exception("Command for unit %s failed unexpectedly", slug)
        return JsonResponse(
            {
                "ok": False,
                "error": "Internal error while sending the command; see the WebUI log",
                "unit": unit.to_dict(),
            },
            status=500,
        )
    return _unit_response(unit)


def api_unit_toggle(request: HttpRequest, slug: str) -> HttpResponse:
    """Toggle power `ON` or `OFF` for a specific AC unit.

    Args:
        request: Incoming POST request.
        slug: Unique slug of the target `ACUnit`.

    Returns:
        `JsonResponse` with updated unit state and recent command log entries.

    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    unit: ACUnit = _enabled_unit_or_404(slug)
    unit = toggle_unit_power(unit, source="webui")
    return _unit_response(unit)


def api_unit_ota_update(request: HttpRequest, slug: str) -> HttpResponse:
    """Push the local `rpi_agent/*.py` code Over-The-Air (OTA) to a single Raspberry Pi Zero 2 W node.

    Args:
        request: Incoming POST request.
        slug: Unique slug of the target `ACUnit`.

    Returns:
        `JsonResponse` with OTA result, updated unit state, and recent logs.

    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    unit: ACUnit = _enabled_unit_or_404(slug)
    ota_res: Dict[str, Any] = push_unit_ota_update(unit, restart=True)
    unit.refresh_from_db()
    ok: bool = bool(ota_res.get("ok", False))
    body: Dict[str, Any] = {"ok": ok, "ota": ota_res, "unit": unit.to_dict(), "logs": _recent_logs()}
    if not ok:
        body["error"] = str(ota_res.get("error") or unit.last_error or "OTA update failed")
    return JsonResponse(body)


def api_ota_update_all(request: HttpRequest) -> HttpResponse:
    """Push the local `rpi_agent/*.py` code Over-The-Air (OTA) to all enabled Raspberry Pi Zero 2 W nodes.

    Args:
        request: Incoming POST request.

    Returns:
        `JsonResponse` with per-unit OTA results, updated units, and recent logs.

    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    units: list[ACUnit] = list(ACUnit.objects.filter(enabled=True))
    results: Dict[str, Any] = {}
    # One unit after another, 5 s per connect and per read: six to ten powered-off Pis can take this request past
    # Gunicorn's 30 s worker timeout. Not yet parallel like the refresh (`fetch_units_state`).
    for unit in units:
        results[unit.slug] = push_unit_ota_update(unit, restart=True)
        unit.refresh_from_db()

    failed: list[str] = [slug for slug, res in results.items() if not res.get("ok", False)]
    body: Dict[str, Any] = {
        "ok": not failed,
        "results": results,
        "units": [u.to_dict() for u in units],
        "logs": _recent_logs(),
    }
    if failed:
        body["error"] = f"OTA update failed for: {', '.join(failed)}"
    return JsonResponse(body)


def api_sync_config(request: HttpRequest) -> HttpResponse:
    """Reload `units.yaml` and `schedules.yaml` from `AC_CONTROL_HOME` into SQLite.

    Args:
        request: Incoming POST request.

    Returns:
        `JsonResponse` with sync counts (including `notes`, each also logged once as a WARNING),
        metadata, units, schedules, and logs. An invalid YAML file gives HTTP 400 with `error`
        and leaves the database unchanged.

    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    try:
        require_home_config()
        counts: Dict[str, Any] = _sync_and_log_notes()
    except CommandError as exc:
        logger.error("Sync Home Config failed: %s", exc)
        current: list[ACUnit] = list(ACUnit.objects.filter(enabled=True))
        return JsonResponse({"ok": False, "error": str(exc), **_overview_payload(current)}, status=400)

    # The agents are asked at once; their replies are stored here, in the units' order.
    units: list[ACUnit] = fetch_units_state(list(ACUnit.objects.filter(enabled=True)), refresh=True)
    if units:
        CommandLog.objects.create(
            unit=units[0],
            source="config",
            summary=(
                f"Synced {counts['units']} units & {counts['schedules']} schedules from AC_CONTROL_HOME "
                f"({counts['units_disabled']} units disabled, {counts['schedules_deleted']} schedules removed)"
            ),
            success=True,
        )
    return JsonResponse({"ok": True, "synced": counts, **_overview_payload(units)})
