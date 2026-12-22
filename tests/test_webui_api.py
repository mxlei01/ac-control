"""Tests for the WebUI JSON API: CSRF, input validation, agent failure reporting and link state."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.message import Message
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Generator
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.backends.utils import CursorWrapper
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from ac_control.ac_manager import client as agent_client
from ac_control.ac_manager.config_loader import sync_from_home_config
from ac_control.ac_manager.models import ACUnit, CommandLog
from ac_control.rpi_agent.server import AgentRuntime

EXAMPLE_HOME: Path = Path(__file__).resolve().parents[1] / "examples" / "ac-control-home"
OTHER_ORIGIN: str = "https://other-origin.example"
REAL_HTTP_JSON: Callable[..., Dict[str, Any]] = agent_client._http_json


def agent_payload(*, power: str = "ON", connected: bool = True, mock_mode: bool = False) -> Dict[str, Any]:
    """Build a minimal agent `/api/state` reply.

    Args:
        power: Reported power state.
        connected: Reported CN105 link state.
        mock_mode: Reported simulator flag.

    Returns:
        Agent JSON payload.

    """
    return {
        "node": "fake-agent",
        "agent_version": "abc123def456",
        "state": {
            "power": power,
            "mode": "COOL",
            "target_temp": 22.0,
            "room_temp": 23.5,
            "fan_speed": "AUTO",
            "vane": "AUTO",
            "wide_vane": "|",
            "operating": power == "ON",
            "connected": connected,
            "mock_mode": mock_mode,
        },
        "gpio": {"led_state": power == "ON"},
    }


def http_error(code: int, body: Dict[str, Any]) -> Callable[..., Any]:
    """Return a `side_effect` that raises a fresh `HTTPError` with a JSON body on every call.

    Args:
        code: HTTP status code.
        body: JSON body sent by the fake agent.

    Returns:
        Callable usable as a mock `side_effect`.

    """

    def _raise(method: str, url: str, *args: Any, **kwargs: Any) -> Any:
        """Raise the HTTP error as `urlopen` would.

        Args:
            method: HTTP verb.
            url: Requested URL.
            *args: Ignored positional arguments.
            **kwargs: Ignored keyword arguments.

        Raises:
            HTTPError: Always.

        """
        raise HTTPError(url, code, "Bad Request", Message(), io.BytesIO(json.dumps(body).encode("utf-8")))

    return _raise


@override_settings(AC_CONTROL_HOME=EXAMPLE_HOME)
class WebUIApiTestBase(TestCase):
    """Common setup: the example home synced, fresh simulators, simulator fallback enabled."""

    def setUp(self) -> None:
        """Sync the example units and isolate the simulator cache."""
        self.enterContext(patch.dict(os.environ, {"AC_FALLBACK_SIMULATOR": "1"}))
        self.enterContext(patch.dict("ac_control.ac_manager.client._LOCAL_SIMULATORS", clear=True))
        # Never reach real loopback ports by accident; tests patch this again where they need an agent.
        self.enterContext(patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError))
        sync_from_home_config()
        self.slug: str = "living-room"

    def post_json(self, client: Client, path: str, body: Any, **extra: Any) -> Any:
        """POST a JSON body.

        Args:
            client: Django test client.
            path: URL path.
            body: Object to encode, or a raw string sent as is.
            **extra: Extra request headers.

        Returns:
            Test client response.

        """
        data: str = body if isinstance(body, str) else json.dumps(body)
        return client.post(path, data=data, content_type="application/json", **extra)


class CsrfProtectionTests(WebUIApiTestBase):
    """CsrfViewMiddleware refuses cross-site and token-less POSTs."""

    def setUp(self) -> None:
        """Use a client that enforces CSRF checks, as a browser would face."""
        super().setUp()
        self.enterContext(patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError))
        self.browser: Client = Client(enforce_csrf_checks=True)

    def test_post_without_token_is_refused_with_json(self) -> None:
        """A POST without the CSRF token gets a JSON 403 on every endpoint."""
        resp = self.post_json(self.browser, f"/api/units/{self.slug}/update", {"power": "ON"})
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.json()["ok"])
        self.assertIn("CSRF", resp.json()["error"])
        for path in ("/api/sync-config", "/api/ota-update-all", f"/api/units/{self.slug}/toggle"):
            with self.subTest(path=path):
                self.assertEqual(self.browser.post(path).status_code, 403)

    def test_cross_site_text_plain_post_is_refused(self) -> None:
        """A cross-site text/plain POST is refused and changes nothing."""
        before: str = ACUnit.objects.get(slug=self.slug).mode
        resp = self.browser.post(
            f"/api/units/{self.slug}/update",
            data='{"power": "ON", "mode": "HEAT", "target_temp": 31}',
            content_type="text/plain",
            HTTP_ORIGIN=OTHER_ORIGIN,
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(ACUnit.objects.get(slug=self.slug).mode, before)

    def test_dashboard_token_allows_same_origin_posts(self) -> None:
        """The token from the dashboard page allows same-origin POSTs only."""
        page = self.browser.get("/")
        self.assertEqual(page.status_code, 200)
        match = re.search(r'<meta name="csrf-token" content="([^"]+)">', page.content.decode("utf-8"))
        assert match is not None
        token: str = match.group(1)
        self.assertIn("csrftoken", self.browser.cookies)

        resp = self.post_json(
            self.browser,
            f"/api/units/{self.slug}/update",
            {"mode": "HEAT"},
            HTTP_X_CSRFTOKEN=token,
            HTTP_ORIGIN="http://testserver",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["unit"]["mode"], "HEAT")
        self.assertEqual(self.browser.post(f"/api/units/{self.slug}/toggle", HTTP_X_CSRFTOKEN=token).status_code, 200)

        foreign = self.post_json(
            self.browser,
            f"/api/units/{self.slug}/update",
            {"mode": "COOL"},
            HTTP_X_CSRFTOKEN=token,
            HTTP_ORIGIN=OTHER_ORIGIN,
        )
        self.assertEqual(foreign.status_code, 403)

    def test_dashboard_cannot_be_framed_by_another_page(self) -> None:
        """X-Frame-Options stops a framing page from tricking clicks on the dashboard."""
        self.assertEqual(self.browser.get("/")["X-Frame-Options"], "DENY")


class UpdateValidationTests(WebUIApiTestBase):
    """`/update` checks types before anything reaches an agent."""

    def test_wrong_typed_values_get_a_json_400_naming_the_field(self) -> None:
        """Each wrongly typed value gets a JSON 400 naming its field."""
        self.enterContext(patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError))
        cases: list[tuple[Any, str]] = [
            ({"power": 1}, "power"),
            ({"power": True}, "power"),
            ({"mode": 3}, "mode"),
            ({"mode": "INVALID"}, "mode"),
            ({"fan_speed": "TURBO"}, "fan_speed"),
            ({"wide_vane": 3}, "wide_vane"),
            ({"target_temp": True}, "target_temp"),
            ({"target_temp": "hot"}, "target_temp"),
            ('{"target_temp": Infinity}', "target_temp"),
            ('{"target_temp": 1e999}', "target_temp"),
            ('{"target_temp": NaN}', "target_temp"),
            ('{"target_temp": 1' + "0" * 400 + "}", "target_temp"),
        ]
        for body, field in cases:
            with self.subTest(body=body):
                resp = self.post_json(self.client, f"/api/units/{self.slug}/update", body)
                self.assertEqual(resp.status_code, 400)
                payload = resp.json()
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["field"], field)
                self.assertIn(field, payload["error"])
                self.assertIn("unit", payload)
                self.assertIn("logs", payload)

    def test_empty_or_non_object_bodies_are_rejected(self) -> None:
        """Bodies that are not a JSON object with a known field get a 400."""
        for body in ("not json", "[1, 2]", "{}", '{"unknown": 1}'):
            with self.subTest(body=body):
                resp = self.post_json(self.client, f"/api/units/{self.slug}/update", body)
                self.assertEqual(resp.status_code, 400)
                self.assertFalse(resp.json()["ok"])

    def test_numeric_steps_are_accepted_and_temperatures_clamped(self) -> None:
        """Numeric fan and vane steps work; temperatures are clamped."""
        self.enterContext(patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError))
        resp = self.post_json(
            self.client, f"/api/units/{self.slug}/update", {"fan_speed": 2, "vane": 3, "target_temp": 40}
        )
        self.assertEqual(resp.status_code, 200)
        unit = resp.json()["unit"]
        self.assertEqual((unit["fan_speed"], unit["vane"], unit["target_temp"]), ("2", "3", 31.0))

    def test_simulated_and_real_units_answer_bad_input_the_same_way(self) -> None:
        """Simulated and real units reject bad input alike."""
        with patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError):
            simulated = self.post_json(self.client, f"/api/units/{self.slug}/update", {"mode": "INVALID"})
        agent = MagicMock(return_value=agent_payload())
        with patch("ac_control.ac_manager.client._http_json", agent):
            real = self.post_json(self.client, f"/api/units/{self.slug}/update", {"mode": "INVALID"})
        agent.assert_not_called()
        self.assertEqual(simulated.status_code, real.status_code)
        self.assertEqual(set(simulated.json()), set(real.json()))
        self.assertEqual(simulated.json()["error"], real.json()["error"])

    def test_values_are_normalised_before_reaching_the_agent(self) -> None:
        """Values are upper-cased and typed before reaching the agent."""
        agent = MagicMock(return_value=agent_payload())
        with patch("ac_control.ac_manager.client._http_json", agent):
            resp = self.post_json(
                self.client, f"/api/units/{self.slug}/update", {"power": "on", "vane": 2, "target_temp": 21}
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(agent.call_args.kwargs["payload"], {"power": "ON", "target_temp": 21.0, "vane": "2"})

    def test_unexpected_error_gives_json_500(self) -> None:
        """An unexpected exception gives a JSON 500, never an HTML page."""
        with patch("ac_control.ac_manager.views.send_unit_command", side_effect=RuntimeError("bug")):
            resp = self.post_json(self.client, f"/api/units/{self.slug}/update", {"power": "ON"})
        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertFalse(resp.json()["ok"])


class AgentFailureReportingTests(WebUIApiTestBase):
    """Agent HTTP errors keep their reason and never fall back to the simulator."""

    def assert_http_failure(self, unit_data: Dict[str, Any]) -> None:
        """Check a unit after the fake agent answered HTTP 400.

        Args:
            unit_data: Serialized unit from the response.

        """
        self.assertTrue(unit_data["is_online"])
        self.assertFalse(unit_data["mock_mode"])
        self.assertIn("HTTP 400", unit_data["last_error"])
        self.assertIn("agent says no", unit_data["last_error"])
        self.assertFalse(CommandLog.objects.filter(source__contains="(sim)").exists())

    def test_http_errors_on_every_endpoint(self) -> None:
        """An agent's HTTP 400 keeps its reason on every endpoint and in polls."""
        self.enterContext(
            patch("ac_control.ac_manager.client._http_json", side_effect=http_error(400, {"error": "agent says no"}))
        )
        posts: list[tuple[str, Any]] = [
            (f"/api/units/{self.slug}/update", {"power": "ON"}),
            (f"/api/units/{self.slug}/toggle", None),
            (f"/api/units/{self.slug}/ota-update", None),
        ]
        for path, body in posts:
            with self.subTest(path=path):
                resp = self.post_json(self.client, path, body) if body else self.client.post(path)
                self.assertEqual(resp.status_code, 200)
                payload = resp.json()
                self.assertFalse(payload["ok"])
                self.assertIn("agent says no", payload["error"])
                self.assert_http_failure(payload["unit"])

        overview = self.client.get("/api/overview?refresh=1").json()
        self.assert_http_failure(next(u for u in overview["units"] if u["slug"] == self.slug))

    def test_ota_rejection_reason_is_kept(self) -> None:
        """The agent's reason for rejecting an OTA bundle reaches the response."""
        reason: str = "Syntax error in server.py (line 3): invalid syntax"
        with patch(
            "ac_control.ac_manager.client._http_json", side_effect=http_error(400, {"ok": False, "error": reason})
        ):
            resp = self.client.post(f"/api/units/{self.slug}/ota-update").json()
        self.assertFalse(resp["ok"])
        self.assertIn(reason, resp["error"])
        self.assertIn(reason, resp["unit"]["last_error"])

    def test_push_ota_command_fails_when_an_agent_rejects_the_bundle(self) -> None:
        """push_ota fails when an agent rejects the bundle."""
        with (
            patch("ac_control.ac_manager.client._http_json", side_effect=http_error(400, {"error": "agent says no"})),
            self.assertRaises(CommandError) as ctx,
        ):
            call_command("push_ota", stdout=io.StringIO())
        self.assertIn("failed for 2 unit(s)", str(ctx.exception))

    def test_http_503_marks_the_cn105_link_down(self) -> None:
        """An agent's 503 keeps the Pi online and marks its CN105 link down."""
        with patch("ac_control.ac_manager.client._http_json", return_value=agent_payload()):
            self.client.get("/api/overview?refresh=1")
        self.assertTrue(ACUnit.objects.get(slug=self.slug).cn105_connected)
        with patch(
            "ac_control.ac_manager.client._http_json", side_effect=http_error(503, {"error": "serial port unavailable"})
        ):
            resp = self.post_json(self.client, f"/api/units/{self.slug}/update", {"power": "ON"}).json()
        self.assertTrue(resp["unit"]["is_online"])
        self.assertFalse(resp["unit"]["cn105_connected"])
        self.assertIn("serial port unavailable", resp["error"])


class SimulatorFallbackTests(WebUIApiTestBase):
    """The loopback simulator answers only refused connections, and only when enabled."""

    def refresh_unit(self) -> Dict[str, Any]:
        """Run a refresh poll and return the living-room unit.

        Returns:
            Serialized unit.

        """
        overview = self.client.get("/api/overview?refresh=1").json()
        return next(u for u in overview["units"] if u["slug"] == self.slug)

    def test_fallback_is_off_by_default_without_debug(self) -> None:
        """Without DEBUG a refused connection is reported, not simulated."""
        os.environ.pop("AC_FALLBACK_SIMULATOR")
        with (
            override_settings(DEBUG=False),
            patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError),
        ):
            unit = self.refresh_unit()
        self.assertFalse(unit["is_online"])
        self.assertFalse(unit["mock_mode"])
        self.assertIn("connection refused", unit["last_error"])

    def test_fallback_defaults_to_on_in_debug_mode(self) -> None:
        """With DEBUG the simulator answers a refused loopback connection."""
        os.environ.pop("AC_FALLBACK_SIMULATOR")
        with (
            override_settings(DEBUG=True),
            patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError),
        ):
            unit = self.refresh_unit()
        self.assertTrue(unit["is_online"])
        self.assertTrue(unit["mock_mode"])

    def test_timeouts_and_bad_replies_never_fall_back(self) -> None:
        """Timeouts, bad replies and resets are reported, never simulated."""
        failures: list[tuple[BaseException, str]] = [
            (TimeoutError("timed out"), "sent no reply within 9 s"),
            (URLError(TimeoutError("timed out")), "connection timed out after 4 s"),
            (json.JSONDecodeError("Expecting value", "<html>", 0), "Invalid reply"),
            (URLError(ConnectionResetError("reset")), "Unreachable"),
        ]
        for exc, expected in failures:
            with self.subTest(exc=repr(exc)):
                with patch("ac_control.ac_manager.client._http_json", side_effect=exc):
                    unit = self.refresh_unit()
                    upd = self.post_json(self.client, f"/api/units/{self.slug}/update", {"power": "ON"})
                self.assertFalse(unit["is_online"])
                self.assertFalse(unit["mock_mode"])
                self.assertIn(expected, unit["last_error"])
                self.assertFalse(upd.json()["ok"])
        self.assertFalse(CommandLog.objects.filter(source__contains="(sim)").exists())

    def test_failure_clears_simulator_and_link_flags(self) -> None:
        """A failed poll clears the simulator and CN105 link flags."""
        with patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError):
            self.assertTrue(self.refresh_unit()["mock_mode"])
        os.environ["AC_FALLBACK_SIMULATOR"] = "0"
        with patch("ac_control.ac_manager.client._http_json", side_effect=URLError(ConnectionRefusedError())):
            unit = self.refresh_unit()
        self.assertEqual((unit["is_online"], unit["mock_mode"], unit["cn105_connected"]), (False, False, False))


class TimeoutAndLinkStateTests(WebUIApiTestBase):
    """Refresh polls get 9 s, commands 11 s, cheap reads 2.5 s; CN105 link state is stored per unit."""

    def test_refresh_polls_use_the_longer_timeout(self) -> None:
        """Each kind of agent request gets its own timeout.

        The agent paces CN105 frames at least 1 s apart and settles 2 s after reopening its port. Its longest
        refresh (reopen, handshake, three requests) takes up to about 6.7 s and its longest toggle (reopen,
        handshake, a power read that hits a serial error, reopen, handshake, SET, two read-backs) up to about
        9.9 s, so 9 s and 11 s keep about 2 s and 1.1 s of margin.
        """
        agent = MagicMock(return_value=agent_payload())
        unit = ACUnit.objects.get(slug=self.slug)
        with patch("ac_control.ac_manager.client._http_json", agent):
            agent_client.fetch_unit_state(unit, refresh=True)
            self.assertEqual(agent.call_args.kwargs["timeout"], 9.0)
            agent_client.fetch_unit_state(unit, refresh=False)
            self.assertEqual(agent.call_args.kwargs["timeout"], 2.5)
            for command in (
                lambda: agent_client.send_unit_command(unit, {"power": "OFF"}),
                lambda: agent_client.toggle_unit_power(unit),
            ):
                command()
                self.assertEqual(agent.call_args.kwargs.get("timeout", agent_client.DEFAULT_TIMEOUT_SECONDS), 11.0)
        with patch("ac_control.ac_manager.client._http_json", side_effect=TimeoutError("timed out")):
            resp = self.client.post(f"/api/units/{self.slug}/toggle").json()
        self.assertIn("sent no reply within 11 s", resp["error"])

    def test_silent_agent_is_reported_as_a_timeout(self) -> None:
        """An agent that accepts but never replies is reported as a timeout."""
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        accepted: list[socket.socket] = []
        acceptor = threading.Thread(target=lambda: accepted.append(listener.accept()[0]), daemon=True)
        acceptor.start()
        try:
            unit = ACUnit.objects.get(slug=self.slug)
            unit.port = listener.getsockname()[1]
            unit.save()
            with (
                patch.object(agent_client, "_http_json", REAL_HTTP_JSON),
                patch.object(agent_client, "REFRESH_TIMEOUT_SECONDS", 0.3),
            ):
                agent_client.fetch_unit_state(unit, refresh=True)
            unit.refresh_from_db()
            self.assertFalse(unit.is_online)
            self.assertFalse(unit.mock_mode)
            self.assertIn("accepted the connection but sent no reply within 0.3 s", unit.last_error)
        finally:
            acceptor.join(timeout=2)
            for conn in accepted:
                conn.close()
            listener.close()

    def test_cn105_link_state_is_stored_and_exposed(self) -> None:
        """The link state is stored; only a confirmed reply sets `last_synced_at`."""
        with patch("ac_control.ac_manager.client._http_json", return_value=agent_payload(connected=False)):
            overview = self.client.get("/api/overview?refresh=1").json()
        unit = next(u for u in overview["units"] if u["slug"] == self.slug)
        self.assertTrue(unit["is_online"])
        self.assertFalse(unit["cn105_connected"])
        self.assertIsNone(unit["last_synced_at"], "no settings were confirmed by the indoor unit yet")

        with patch("ac_control.ac_manager.client._http_json", return_value=agent_payload(connected=True)):
            overview = self.client.get("/api/overview?refresh=1").json()
        unit = next(u for u in overview["units"] if u["slug"] == self.slug)
        self.assertTrue(unit["cn105_connected"])
        self.assertIsNotNone(unit["last_synced_at"])

    def test_link_down_reply_keeps_the_last_confirmed_settings(self) -> None:
        """A link-down agent's cached values never replace confirmed settings."""
        confirmed: Dict[str, Any] = agent_payload(power="ON")
        confirmed["state"].update({"mode": "HEAT", "target_temp": 25.0, "room_temp": 21.0, "fan_speed": "QUIET"})
        with patch("ac_control.ac_manager.client._http_json", return_value=confirmed):
            self.client.get("/api/overview?refresh=1")
        before = ACUnit.objects.get(slug=self.slug)
        self.assertIsNotNone(before.last_synced_at)

        # A freshly restarted agent that has never heard from the unit reports its defaults.
        stale: Dict[str, Any] = agent_payload(power="OFF", connected=False)
        stale["state"]["link_error"] = "No valid 0x7A handshake reply from the indoor unit on /dev/serial0"
        stale["running_version"] = "feedfacecafe"
        with patch("ac_control.ac_manager.client._http_json", return_value=stale):
            self.client.get("/api/overview?refresh=1")
        after = ACUnit.objects.get(slug=self.slug)
        fields: tuple[str, ...] = ("power", "mode", "target_temp", "room_temp", "fan_speed", "vane", "wide_vane")
        self.assertEqual(
            [getattr(after, name) for name in fields], [getattr(before, name) for name in fields], "settings kept"
        )
        self.assertEqual(after.last_synced_at, before.last_synced_at, "the age still describes the confirmed state")
        self.assertEqual((after.is_online, after.cn105_connected, after.operating), (True, False, False))
        self.assertIn("0x7A handshake", after.last_error)
        self.assertEqual(after.running_version, "feedfacecafe", "agent facts are still stored")

    def test_link_down_command_reply_is_logged_as_a_failure(self) -> None:
        """A 200 command reply without a confirmed link changes nothing and is not logged as a success."""
        ACUnit.objects.filter(slug=self.slug).update(power="OFF", cn105_connected=True)
        with patch("ac_control.ac_manager.client._http_json", return_value=agent_payload(power="ON", connected=False)):
            toggled = self.client.post(f"/api/units/{self.slug}/toggle").json()
            updated = self.post_json(self.client, f"/api/units/{self.slug}/update", {"power": "ON"}).json()
        for resp in (toggled, updated):
            self.assertFalse(resp["ok"])
            self.assertEqual(resp["unit"]["power"], "OFF")
            self.assertIn("CN105 link to the indoor unit is down", resp["error"])
        self.assertFalse(CommandLog.objects.filter(success=True).exists())
        self.assertEqual(CommandLog.objects.filter(success=False).count(), 2)

    def test_overview_exposes_poll_interval_server_time_and_schedule_flags(self) -> None:
        """The overview carries the poll interval, server time and schedule flags."""
        overview = self.client.get("/api/overview").json()
        self.assertEqual(overview["meta"]["poll_interval_seconds"], 15)
        self.assertIn("server_time", overview["meta"])
        self.assertTrue(all("enabled" in s for s in overview["schedules"]))
        self.assertTrue(all("cn105_connected" in u and "last_synced_at" in u for u in overview["units"]))


class DisabledUnitTests(WebUIApiTestBase):
    """A unit removed from units.yaml is disabled and can no longer be commanded."""

    def test_disabled_unit_endpoints_give_404_without_contacting_the_agent(self) -> None:
        """Its old address may belong to another device now, so nothing is sent there."""
        ACUnit.objects.filter(slug=self.slug).update(enabled=False)
        agent = MagicMock(return_value=agent_payload())
        with patch("ac_control.ac_manager.client._http_json", agent):
            for endpoint in ("update", "toggle", "ota-update"):
                with self.subTest(endpoint=endpoint):
                    resp = self.post_json(self.client, f"/api/units/{self.slug}/{endpoint}", {"power": "ON"})
                    self.assertEqual(resp.status_code, 404)
            enabled = self.client.post("/api/units/master-bedroom/toggle")
        self.assertEqual(enabled.status_code, 200)
        self.assertEqual(agent.call_count, 1, "only the enabled unit's agent was contacted")
        self.assertEqual(agent.call_args.args[1], "http://127.0.0.1:8082/api/toggle")
        self.assertFalse(CommandLog.objects.filter(unit__slug=self.slug).exists())


class NoPhysicalSwitchTests(WebUIApiTestBase):
    """The design has no physical switch: no button route, no stored press count, old agent keys ignored."""

    def test_button_route_is_gone_and_contacts_no_agent(self) -> None:
        """POST /api/units/<slug>/button is a 404 and reaches no agent."""
        agent = MagicMock(return_value=agent_payload())
        with patch("ac_control.ac_manager.client._http_json", agent):
            resp = self.client.post(f"/api/units/{self.slug}/button")
        self.assertEqual(resp.status_code, 404)
        agent.assert_not_called()
        self.assertFalse(CommandLog.objects.exists())

    def test_agent_gpio_keys_from_older_and_newer_agents(self) -> None:
        """A 0.1.2 agent's button keys are ignored; a reply without gpio falls back to the power for the LED."""
        old_agent: Dict[str, Any] = agent_payload(power="ON")
        old_agent["gpio"] = {
            "led_pin": 17,
            "button_pin": 27,
            "led_state": True,
            "button_press_count": 9,
            "last_button_press": 1.5,
            "mock_mode": False,
        }
        with patch("ac_control.ac_manager.client._http_json", return_value=old_agent):
            unit = next(u for u in self.client.get("/api/overview?refresh=1").json()["units"] if u["slug"] == self.slug)
        self.assertTrue(unit["led_state"])
        self.assertFalse([key for key in unit if "button" in key])

        no_gpio: Dict[str, Any] = agent_payload(power="OFF")
        del no_gpio["gpio"]
        with patch("ac_control.ac_manager.client._http_json", return_value=no_gpio):
            unit = next(u for u in self.client.get("/api/overview?refresh=1").json()["units"] if u["slug"] == self.slug)
        self.assertFalse(unit["led_state"])

    def test_a_gpio_value_that_is_not_an_object_counts_as_empty(self) -> None:
        """`"gpio": null` (or a list or text) leaves a reachable Pi reachable, with the LED following power."""
        for bad_gpio in (None, [], "led"):
            for power in ("ON", "OFF"):
                with self.subTest(gpio=bad_gpio, power=power):
                    reply: Dict[str, Any] = agent_payload(power=power)
                    reply["gpio"] = bad_gpio
                    with patch("ac_control.ac_manager.client._http_json", return_value=reply):
                        overview: Dict[str, Any] = self.client.get("/api/overview?refresh=1").json()
                    unit = next(u for u in overview["units"] if u["slug"] == self.slug)
                    self.assertTrue(unit["is_online"])
                    self.assertEqual(unit["last_error"], "")
                    self.assertEqual(unit["power"], power)
                    self.assertEqual(unit["led_state"], power == "ON")


class HomeFileAvailabilityTests(WebUIApiTestBase):
    """A populated database is served while units.yaml is briefly missing."""

    def test_overview_and_dashboard_survive_a_missing_units_yaml(self) -> None:
        """Git or an editor can replace the file at any moment; the stored units are still shown."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir)
            with override_settings(AC_CONTROL_HOME=home):
                overview = self.client.get("/api/overview")
                page = self.client.get("/")
        self.assertEqual(overview.status_code, 200)
        self.assertEqual(overview["Content-Type"], "application/json")
        self.assertEqual(len(overview.json()["units"]), 2)
        self.assertEqual(page.status_code, 200)

    def test_empty_database_without_units_yaml_still_fails(self) -> None:
        """With nothing stored and no units.yaml there is nothing to show, which stays an error."""
        ACUnit.objects.all().delete()
        with tempfile.TemporaryDirectory() as tmp_dir, override_settings(AC_CONTROL_HOME=Path(tmp_dir)):
            with self.assertRaises(CommandError):
                self.client.get("/api/overview")


class SyncEndpointTests(WebUIApiTestBase):
    """`/api/sync-config` answers a bad YAML file with JSON and leaves the database alone."""

    def test_bad_yaml_gives_json_400(self) -> None:
        """A bad units.yaml gives a JSON 400 and leaves the database unchanged."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir)
            (home / "units.yaml").write_text('units:\n  - slug: "x"\n    port: abc\n', encoding="utf-8")
            with (
                override_settings(AC_CONTROL_HOME=home),
                patch("ac_control.ac_manager.client._http_json", side_effect=ConnectionRefusedError),
            ):
                resp = self.client.post("/api/sync-config")
        self.assertEqual(resp.status_code, 400)
        payload = resp.json()
        self.assertFalse(payload["ok"])
        self.assertIn("'port'", payload["error"])
        self.assertEqual(ACUnit.objects.filter(enabled=True).count(), 2)
        self.assertIn("units", payload)


def serve_stalled_error_body(stop: threading.Event, test: TestCase) -> int:
    """Start a stand-in agent that sends a 503's status line and headers, then stalls before the body.

    Args:
        stop: Set it to let the connections close and the listener stop.
        test: The test that owns the listener, which closes it at clean-up.

    Returns:
        The port it listens on, on 127.0.0.1.

    """
    listener: socket.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.settimeout(0.1)
    test.addCleanup(listener.close)

    def answer(conn: socket.socket) -> None:
        """Read the request, send the headers and one byte of a 200-byte body, then wait.

        Args:
            conn: The accepted connection.

        """
        with conn:
            conn.recv(65536)
            conn.sendall(
                b"HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\nContent-Length: 200\r\n\r\n{"
            )
            stop.wait(10.0)

    def accept() -> None:
        """Answer every connection until the test stops."""
        while not stop.is_set() and listener.fileno() != -1:
            try:
                conn, _ = listener.accept()
            except OSError:
                continue
            threading.Thread(target=answer, args=(conn,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return listener.getsockname()[1]


class FakeAgents:
    """Agents for the parallel-poll tests: each call waits until all are being asked, and the last answers first.

    The calls record their thread and timeout. A call waits (on a barrier, never on a timer) until every unit's
    agent is being asked at once, so a WebUI that asked them one after another would break the barrier and
    store failures. Then the last unit's agent answers first, so storing the replies in the units' order cannot
    come from the order in which the replies arrived.
    """

    def __init__(self, units: list[ACUnit]) -> None:
        """Prepare one reply per unit, each with its own room temperature.

        Args:
            units: The enabled units, in the order the WebUI lists them.

        """
        self.room_temps: Dict[int, float] = {unit.port: 20.0 + index for index, unit in enumerate(units)}
        self.last_port: int = units[-1].port
        self.barrier: threading.Barrier = threading.Barrier(len(units), timeout=5.0)
        self.last_answered: threading.Event = threading.Event()
        self.lock: threading.Lock = threading.Lock()
        # (port, thread ident, timeout) of each call, and the ports in the order their replies were returned.
        self.calls: list[tuple[int, int, float]] = []
        self.answered: list[int] = []
        self.urls: list[str] = []

    def __call__(self, method: str, url: str, payload: Any = None, timeout: float = 0.0) -> Dict[str, Any]:
        """Answer one state poll once every agent is being asked.

        Args:
            method: HTTP verb.
            url: Requested URL.
            payload: Request body (unused).
            timeout: Socket timeout the WebUI gave.

        Returns:
            A confirmed agent reply whose room temperature identifies the unit.

        """
        port: int = int(url.split(":")[2].split("/", maxsplit=1)[0])
        with self.lock:
            self.calls.append((port, threading.get_ident(), timeout))
            self.urls.append(url)
        self.barrier.wait()
        if port != self.last_port:
            self.last_answered.wait(5.0)
        reply: Dict[str, Any] = agent_payload()
        reply["state"]["room_temp"] = self.room_temps[port]
        with self.lock:
            self.answered.append(port)
        if port == self.last_port:
            self.last_answered.set()
        return reply


class ParallelPollTests(WebUIApiTestBase):
    """Refresh Status, Sync and `poll_units` ask the agents at once and store the replies in the request's thread."""

    def setUp(self) -> None:
        """Record the thread of every SQL statement and of every store of an agent reply."""
        super().setUp()
        self.main_thread: int = threading.get_ident()
        self.query_threads: list[int] = []
        self.stored: list[tuple[str, int]] = []
        real_execute: Callable[..., Any] = CursorWrapper.execute
        real_executemany: Callable[..., Any] = CursorWrapper.executemany
        real_store: Callable[..., ACUnit] = agent_client._apply_agent_response_to_unit

        def execute(wrapper: CursorWrapper, sql: str, params: Any = None) -> Any:
            """Record the thread, then run the statement.

            Args:
                wrapper: Django's cursor wrapper.
                sql: SQL text.
                params: Statement parameters.

            Returns:
                What Django's own `execute` returns.

            """
            self.query_threads.append(threading.get_ident())
            return real_execute(wrapper, sql, params)

        def executemany(wrapper: CursorWrapper, sql: str, param_list: Any) -> Any:
            """Record the thread, then run the statements.

            Args:
                wrapper: Django's cursor wrapper.
                sql: SQL text.
                param_list: Parameters for each run.

            Returns:
                What Django's own `executemany` returns.

            """
            self.query_threads.append(threading.get_ident())
            return real_executemany(wrapper, sql, param_list)

        def store(unit: ACUnit, data: Dict[str, Any]) -> ACUnit:
            """Record which unit is stored, and in which thread, then store it.

            Args:
                unit: Unit to update.
                data: Agent reply.

            Returns:
                The saved unit.

            """
            self.stored.append((unit.slug, threading.get_ident()))
            return real_store(unit, data)

        self.enterContext(patch.object(CursorWrapper, "execute", execute))
        self.enterContext(patch.object(CursorWrapper, "executemany", executemany))
        self.enterContext(patch.object(agent_client, "_apply_agent_response_to_unit", store))
        self.units: list[ACUnit] = list(ACUnit.objects.filter(enabled=True))
        self.assertEqual(len(self.units), 2)
        self.query_threads.clear()

    def check_parallel_poll(self, agents: FakeAgents, timeout: float) -> None:
        """Check that the agents were asked at once with their own timeout and that SQLite stayed in this thread.

        Args:
            agents: The fake agents after the poll.
            timeout: The socket timeout each call must have had.

        """
        slugs: list[str] = [unit.slug for unit in self.units]
        ports: list[int] = [unit.port for unit in self.units]
        self.assertEqual(sorted(port for port, _, _ in agents.calls), sorted(ports))
        self.assertEqual({call_timeout for _, _, call_timeout in agents.calls}, {timeout})
        agent_threads: set[int] = {thread for _, thread, _ in agents.calls}
        self.assertEqual(len(agent_threads), len(self.units), "each agent was asked on its own thread")
        self.assertNotIn(self.main_thread, agent_threads, "the request's thread does no network wait")
        self.assertEqual(agents.answered, list(reversed(ports)), "the last unit's agent answered first")
        self.assertEqual(self.stored, [(slug, self.main_thread) for slug in slugs], "stored in order, here")
        self.assertTrue(self.query_threads, "the poll wrote to SQLite")
        self.assertEqual(set(self.query_threads), {self.main_thread}, "every SQL statement ran in this thread")
        for unit, port in zip(ACUnit.objects.filter(enabled=True), ports):
            self.assertEqual((unit.is_online, unit.room_temp), (True, agents.room_temps[port]), unit.slug)

    def test_refresh_status_asks_the_agents_at_once(self) -> None:
        """`/api/overview?refresh=1`: parallel calls with the 9 s timeout, units listed and stored in order."""
        agents: FakeAgents = FakeAgents(self.units)
        with patch.object(agent_client, "_http_json", agents):
            overview: Dict[str, Any] = self.client.get("/api/overview?refresh=1").json()
        self.check_parallel_poll(agents, 9.0)
        self.assertEqual([u["slug"] for u in overview["units"]], [unit.slug for unit in self.units])
        self.assertTrue(all(url.endswith("/api/state?refresh=1") for url in agents.urls))

    def test_sync_asks_the_agents_at_once(self) -> None:
        """`/api/sync-config`: the same parallel refresh after the YAML sync, and one config log entry."""
        agents: FakeAgents = FakeAgents(self.units)
        with patch.object(agent_client, "_http_json", agents):
            payload: Dict[str, Any] = self.client.post("/api/sync-config").json()
        self.assertTrue(payload["ok"], payload)
        self.check_parallel_poll(agents, 9.0)
        self.assertEqual([u["slug"] for u in payload["units"]], [unit.slug for unit in self.units])
        self.assertEqual(CommandLog.objects.filter(source="config").count(), 1)

    def test_poll_units_command_asks_the_agents_at_once(self) -> None:
        """`ac-control-manage poll_units`: parallel calls, one line per unit in the units' order."""
        agents: FakeAgents = FakeAgents(self.units)
        out: io.StringIO = io.StringIO()
        with patch.object(agent_client, "_http_json", agents):
            call_command("poll_units", stdout=out)
        self.check_parallel_poll(agents, 9.0)
        lines: list[str] = out.getvalue().splitlines()
        self.assertEqual([line.split("]")[0] + "]" for line in lines], [f"[{unit.slug}]" for unit in self.units])
        self.assertTrue(all("ONLINE (CN105 link up)" in line for line in lines), lines)

    def test_first_request_on_an_empty_database_reads_the_cached_states_at_once(self) -> None:
        """The first page load syncs the YAML and reads every agent's cached state in parallel, with 2.5 s each."""
        ACUnit.objects.all().delete()
        self.query_threads.clear()
        agents: FakeAgents = FakeAgents(self.units)
        with patch.object(agent_client, "_http_json", agents):
            self.assertEqual(self.client.get("/api/overview").status_code, 200)
        self.units = list(ACUnit.objects.filter(enabled=True))
        self.check_parallel_poll(agents, 2.5)
        self.assertTrue(all(url.endswith("/api/state") for url in agents.urls))

    def test_at_most_eight_agents_are_asked_at_once(self) -> None:
        """With twelve units the pool is eight wide: eight calls run together and the other four after them."""
        widths: list[int] = []

        class RecordingPool(ThreadPoolExecutor):
            """The real thread pool, recording the width the WebUI asks for."""

            def __init__(self, max_workers: int, **kwargs: Any) -> None:
                """Record the width, then create the pool.

                Args:
                    max_workers: Pool width.
                    **kwargs: Other `ThreadPoolExecutor` options.

                """
                widths.append(max_workers)
                super().__init__(max_workers, **kwargs)

        self.enterContext(patch.object(agent_client, "ThreadPoolExecutor", RecordingPool))
        for index in range(10):
            ACUnit.objects.create(slug=f"extra-{index}", name=f"Extra {index}", host="127.0.0.1", port=9100 + index)
        total: int = ACUnit.objects.filter(enabled=True).count()
        self.assertEqual(total, 12)
        state: Dict[str, int] = {"active": 0, "most": 0, "started": 0}
        changed: threading.Condition = threading.Condition()

        def agent(method: str, url: str, payload: Any = None, timeout: float = 0.0) -> Dict[str, Any]:
            """Count the calls in flight; wait until eight are, or until every call has started.

            Args:
                method: HTTP verb.
                url: Requested URL.
                payload: Request body (unused).
                timeout: Socket timeout (unused).

            Returns:
                A confirmed agent reply.

            """
            with changed:
                state["active"] += 1
                state["started"] += 1
                state["most"] = max(state["most"], state["active"])
                changed.notify_all()
                changed.wait_for(lambda: state["active"] >= 8 or state["started"] == total, timeout=2.0)
                state["active"] -= 1
            return agent_payload()

        with patch.object(agent_client, "_http_json", agent):
            overview: Dict[str, Any] = self.client.get("/api/overview?refresh=1").json()
        self.assertEqual(widths, [8])
        self.assertEqual(state["most"], 8)
        self.assertEqual(state["started"], 12)
        self.assertTrue(all(u["is_online"] for u in overview["units"]))
        self.assertEqual(set(self.query_threads), {self.main_thread})

    def test_an_agent_that_never_finishes_its_reply_is_cut_off_at_the_polls_deadline(self) -> None:
        """A call stuck past its socket timeout (a reply sent a byte at a time) does not hold the refresh.

        The poll's deadline is one socket timeout plus 1 s for up to eight units, so with a 0.3 s timeout the
        refresh ends after about 1.3 s: the answering agent is stored, the stuck one as timed out.
        """
        stuck, answering = self.units
        release: threading.Event = threading.Event()
        self.addCleanup(release.set)

        def agent(method: str, url: str, payload: Any = None, timeout: float = 0.0) -> Dict[str, Any]:
            """Answer at once, except the stuck unit's agent, which never finishes within the test.

            Args:
                method: HTTP verb.
                url: Requested URL.
                payload: Request body (unused).
                timeout: Socket timeout (unused).

            Returns:
                A confirmed agent reply.

            """
            if f":{stuck.port}/" in url:
                release.wait(10.0)
            return agent_payload()

        self.enterContext(patch.object(agent_client, "REFRESH_TIMEOUT_SECONDS", 0.3))
        started: float = time.monotonic()
        with patch.object(agent_client, "_http_json", agent):
            overview: Dict[str, Any] = self.client.get("/api/overview?refresh=1").json()
        took: float = time.monotonic() - started
        self.assertLess(took, 3.0, "the refresh waited for the stuck agent")
        self.assertGreaterEqual(took, 1.2, "the refresh did not give the agents their deadline")
        cards: Dict[str, Dict[str, Any]] = {u["slug"]: u for u in overview["units"]}
        self.assertTrue(cards[answering.slug]["is_online"])
        self.assertFalse(cards[stuck.slug]["is_online"])
        self.assertIn("no complete reply within the poll's 1.3 s deadline", cards[stuck.slug]["last_error"])
        self.assertEqual(set(self.query_threads), {self.main_thread})

    def test_a_command_a_toggle_and_a_push_end_at_their_own_deadline(self) -> None:
        """One call to an agent that never finishes its reply ends after connect time, read time and 1 s more."""
        unit: ACUnit = self.units[0]
        release: threading.Event = threading.Event()
        self.addCleanup(release.set)
        os.environ["AC_FALLBACK_SIMULATOR"] = "0"
        self.enterContext(patch.object(agent_client, "COMMAND_TIMEOUT_SECONDS", 0.3))
        self.enterContext(patch.object(agent_client, "OTA_TIMEOUT_SECONDS", 0.3))
        self.enterContext(
            patch.object(agent_client, "_http_json", side_effect=lambda *args, **kwargs: release.wait(20.0))
        )
        for path, action, name in (
            ("update", "Command", "command"),
            ("toggle", "Toggle", "toggle"),
            ("ota-update", "OTA update", "OTA update"),
        ):
            with self.subTest(path=path):
                started: float = time.monotonic()
                self.client.post(
                    f"/api/units/{unit.slug}/{path}", data='{"power": "ON"}', content_type="application/json"
                )
                self.assertLess(time.monotonic() - started, 6.0, "the request waited for the agent")
                unit.refresh_from_db()
                self.assertEqual(
                    unit.last_error,
                    f"{action} failed: Timed out at {unit.host}:{unit.port}: no complete reply within the "
                    f"{name}'s 1.6 s deadline",
                )
        self.assertEqual(set(self.query_threads), {self.main_thread})

    def test_the_deadline_grows_one_socket_timeout_per_eight_units_up_to_its_cap(self) -> None:
        """One 9 s timeout plus 1 s for up to eight units, one more timeout per further eight, never over 25 s."""
        for count, deadline in ((1, 10.0), (8, 10.0), (9, 19.0), (16, 19.0), (17, 25.0), (100, 25.0)):
            with self.subTest(count=count):
                self.assertEqual(agent_client._poll_deadline(count, 9.0), deadline)

    def test_a_unit_still_queued_at_the_deadline_is_stored_as_not_asked(self) -> None:
        """Nine units, eight stuck agents: the ninth call is cancelled before it starts and never reaches its agent.

        The pool is eight wide, so the ninth unit waits for a free thread. At the deadline (two rounds of the 0.3 s
        timeout plus 1 s) the refresh ends without an exception: the eight are stored as timed out, the ninth as
        not asked. Even once the stuck calls end and the pool has finished, the ninth agent was never asked.
        """
        pools: list[ThreadPoolExecutor] = []

        class RecordingPool(ThreadPoolExecutor):
            """The real thread pool, kept so that the test can wait for its threads afterwards."""

            def __init__(self, max_workers: int, **kwargs: Any) -> None:
                """Create the pool and keep it.

                Args:
                    max_workers: Pool width.
                    **kwargs: Other `ThreadPoolExecutor` options.

                """
                super().__init__(max_workers, **kwargs)
                pools.append(self)

        self.enterContext(patch.object(agent_client, "ThreadPoolExecutor", RecordingPool))
        for index in range(7):
            ACUnit.objects.create(slug=f"extra-{index}", name=f"Extra {index}", host="127.0.0.1", port=9300 + index)
        units: list[ACUnit] = list(ACUnit.objects.filter(enabled=True))
        self.assertEqual(len(units), 9)
        release: threading.Event = threading.Event()
        self.addCleanup(release.set)
        asked: list[str] = []
        lock: threading.Lock = threading.Lock()

        def agent(method: str, url: str, payload: Any = None, timeout: float = 0.0) -> Dict[str, Any]:
            """Record the call, then hang until the test releases every agent.

            Args:
                method: HTTP verb.
                url: Requested URL.
                payload: Request body (unused).
                timeout: Socket timeout (unused).

            Returns:
                A confirmed agent reply, too late for the refresh.

            """
            with lock:
                asked.append(url)
            release.wait(10.0)
            return agent_payload()

        self.enterContext(patch.object(agent_client, "REFRESH_TIMEOUT_SECONDS", 0.3))
        started: float = time.monotonic()
        with patch.object(agent_client, "_http_json", agent):
            response = self.client.get("/api/overview?refresh=1")
        took: float = time.monotonic() - started
        self.assertEqual(response.status_code, 200)
        self.assertLess(took, 3.0, "the refresh waited for the stuck agents")
        self.assertGreaterEqual(took, 1.5, "the refresh did not give nine units two rounds of the timeout")
        cards: Dict[str, Dict[str, Any]] = {u["slug"]: u for u in response.json()["units"]}
        queued: ACUnit = units[-1]
        self.assertEqual(len(asked), 8)
        self.assertNotIn(f":{queued.port}/", " ".join(asked))
        self.assertFalse(cards[queued.slug]["is_online"])
        self.assertIn(
            f"Not asked: the poll's 1.6 s deadline ran out before 127.0.0.1:{queued.port} could be asked",
            cards[queued.slug]["last_error"],
        )
        for unit in units[:-1]:
            self.assertIn("no complete reply within the poll's 1.6 s deadline", cards[unit.slug]["last_error"])
        release.set()
        (pool,) = pools
        pool.shutdown(wait=True)
        self.assertEqual(len(asked), 8, "the queued call ran after the refresh: it was not cancelled")
        self.assertEqual(set(self.query_threads), {self.main_thread})

    def test_an_error_reply_whose_body_stalls_is_read_within_the_deadline(self) -> None:
        """Four agents send a 503's status and headers, then stall: their bodies are read on the pool threads.

        `urlopen` raises the HTTP error before the body arrives. Read later on the request's thread, one unit after
        another, four stalled bodies would take four socket timeouts (2 s here) against a 1.5 s deadline.
        """
        stop: threading.Event = threading.Event()
        self.addCleanup(stop.set)
        for index in range(2):
            ACUnit.objects.create(slug=f"stalled-{index}", name=f"Stalled {index}", host="127.0.0.1", port=1)
        units: list[ACUnit] = list(ACUnit.objects.filter(enabled=True))
        self.assertEqual(len(units), 4)
        for unit in units:
            unit.host, unit.port = "127.0.0.1", serve_stalled_error_body(stop, self)
            unit.save()
        self.query_threads.clear()
        self.enterContext(patch.object(agent_client, "REFRESH_TIMEOUT_SECONDS", 0.5))
        deadline: float = agent_client._poll_deadline(len(units), 0.5)
        self.assertEqual(deadline, 1.5)
        started: float = time.monotonic()
        with patch.object(agent_client, "_http_json", REAL_HTTP_JSON):
            done: list[ACUnit] = agent_client.fetch_units_state(units, refresh=True)
        took: float = time.monotonic() - started
        self.assertLess(took, deadline, "a stalled error body was read outside the poll's deadline")
        for unit in done:
            self.assertTrue(unit.is_online, unit.slug)
            self.assertIn("is reachable, but the indoor unit's CN105 link is down", unit.last_error)
        self.assertEqual(set(self.query_threads), {self.main_thread})


class ParallelOtaTests(WebUIApiTestBase):
    """OTA Update All sends the bundle to every agent at once and stores the results in the request's thread."""

    def setUp(self) -> None:
        """Replace the example units by eight others and record the thread of every SQL statement."""
        super().setUp()
        ACUnit.objects.update(enabled=False)
        self.slugs: list[str] = [f"room-{index}" for index in range(8)]
        for index, slug in enumerate(self.slugs):
            ACUnit.objects.create(slug=slug, name=slug, host="192.0.2.8", port=9400 + index)
        self.query_threads: list[int] = []
        real_execute: Callable[..., Any] = CursorWrapper.execute

        def execute(wrapper: CursorWrapper, sql: str, params: Any = None) -> Any:
            """Record the thread, then run the statement.

            Args:
                wrapper: Django's cursor wrapper.
                sql: SQL text.
                params: Statement parameters.

            Returns:
                What Django's own `execute` returns.

            """
            self.query_threads.append(threading.get_ident())
            return real_execute(wrapper, sql, params)

        self.enterContext(patch.object(CursorWrapper, "execute", execute))

    def test_eight_agents_that_never_answer_all_get_a_result_by_the_deadline(self) -> None:
        """The push ends at its deadline (connect and read time, 0.3 s each here, plus 1 s) and names all eight."""
        release: threading.Event = threading.Event()
        self.addCleanup(release.set)
        asked: list[str] = []

        def agent(method: str, url: str, payload: Any = None, timeout: float = 0.0) -> Dict[str, Any]:
            """Hang until the test is over.

            Args:
                method: HTTP verb.
                url: Requested URL.
                payload: Request body (unused).
                timeout: Socket timeout (unused).

            Returns:
                An empty reply, far too late.

            """
            asked.append(f"{method} {url}")
            release.wait(20.0)
            return {}

        self.enterContext(patch.object(agent_client, "OTA_TIMEOUT_SECONDS", 0.3))
        started: float = time.monotonic()
        with patch.object(agent_client, "_http_json", agent):
            body: Dict[str, Any] = self.client.post("/api/ota-update-all").json()
        took: float = time.monotonic() - started
        self.assertLess(took, 6.0, "the push waited for the agents one after another")
        self.assertEqual(sorted(asked), [f"POST http://192.0.2.8:{port}/api/ota/update" for port in range(9400, 9408)])
        self.assertFalse(body["ok"])
        self.assertEqual(list(body["results"]), self.slugs)
        self.assertEqual(
            body["error"],
            "OTA update failed for: room-0, room-1, room-2, room-3, room-4, room-5, room-6, room-7",
        )
        for index, (slug, unit) in enumerate(zip(self.slugs, body["units"])):
            reason: str = (
                f"OTA update failed: Timed out at 192.0.2.8:{9400 + index}: no complete reply within the OTA "
                "update's 1.6 s deadline"
            )
            self.assertEqual(body["results"][slug], {"ok": False, "error": reason})
            self.assertEqual((unit["slug"], unit["is_online"], unit["last_error"]), (slug, False, reason))
        self.assertEqual(CommandLog.objects.filter(source="ota", success=False).count(), 8)
        self.assertEqual(set(self.query_threads), {threading.get_ident()})

    def test_answers_are_stored_in_the_units_order_with_each_agents_own_reason(self) -> None:
        """All eight are asked at once; one refuses the bundle, one is off, one had the files, the rest restart."""
        together: threading.Barrier = threading.Barrier(8, timeout=20.0)
        payloads: list[Any] = []

        def agent(method: str, url: str, payload: Any = None, timeout: float = 0.0) -> Dict[str, Any]:
            """Answer once all eight agents are being asked.

            Args:
                method: HTTP verb.
                url: Requested URL.
                payload: The bundle.
                timeout: Socket timeout the WebUI gave.

            Returns:
                The agent's OTA reply.

            """
            together.wait()
            payloads.append((payload["restart"], sorted(payload["files"]), timeout))
            if ":9401/" in url:
                http_error(400, {"ok": False, "error": "Syntax error in server.py"})(method, url)
            if ":9402/" in url:
                raise URLError(TimeoutError("timed out"))
            files: list[str] = [] if ":9403/" in url else ["server.py"]
            return {"ok": True, "new_version": "feedface0000", "updated_files": files, "restarting": True}

        with patch.object(agent_client, "_http_json", agent):
            body: Dict[str, Any] = self.client.post("/api/ota-update-all").json()
        self.assertEqual(list(body["results"]), self.slugs)
        self.assertEqual(body["error"], "OTA update failed for: room-1, room-2")
        self.assertIn("answered HTTP 400: Syntax error in server.py", body["results"]["room-1"]["error"])
        self.assertIn("connection timed out after 4 s", body["results"]["room-2"]["error"])
        self.assertEqual([unit["is_online"] for unit in body["units"]], [True, True, False, *[True] * 5])
        self.assertEqual(body["units"][7]["agent_version"], "feedface0000")
        bundled: list[str] = ["__init__.py", "__main__.py", "cn105.py", "gpio_controller.py", "ota.py", "server.py"]
        self.assertEqual(payloads, [(True, bundled, 5.0)] * 8)
        logs: list[str] = list(CommandLog.objects.order_by("id").values_list("unit__slug", flat=True))
        self.assertEqual(logs, self.slugs)
        self.assertEqual(
            CommandLog.objects.get(unit__slug="room-3").summary,
            "OTA update pushed (6 files, already installed -> version feedface0000); agent restarting",
        )
        self.assertEqual(
            CommandLog.objects.get(unit__slug="room-4").summary,
            "OTA update pushed (6 files -> version feedface0000); agent restarting",
        )
        self.assertEqual(set(self.query_threads), {threading.get_ident()})


class RowChangedWhileWaitingTests(WebUIApiTestBase):
    """What another process stores on a unit while an agent call waits is not overwritten by the old copy."""

    CONFIG: Dict[str, Any] = {
        "enabled": False,
        "host": "192.0.2.77",
        "port": 9077,
        "name": "Renamed",
        "room": "Attic",
        "model_name": "Other model",
        "serial_port": "/dev/ttyAMA0",
        "led_gpio": 27,
    }

    @contextlib.contextmanager
    def changing(self, reply: Any, **changes: Any) -> Generator[None]:
        """Let the agent answer, and change the unit's row before that answer is stored.

        The row changes in the request's own thread, because a pool thread cannot see the test's transaction.

        Args:
            reply: The agent's reply, or an exception it raises.
            **changes: Columns another process writes meanwhile; a function is called then for its value.

        Yields:
            Nothing; the stand-ins are in place meanwhile.

        """
        real_ask: Callable[..., Any] = agent_client._ask_at_once

        def ask(calls: Any, deadline: float) -> Any:
            """Run the calls, then change the row.

            Args:
                calls: The agent calls.
                deadline: Their deadline.

            Returns:
                The replies.

            """
            replies: Any = real_ask(calls, deadline)
            values: Dict[str, Any] = {name: value() if callable(value) else value for name, value in changes.items()}
            ACUnit.objects.filter(slug=self.slug).update(**values)
            return replies

        answer: Dict[str, Any] = {"side_effect": reply} if isinstance(reply, BaseException) else {"return_value": reply}
        with patch.object(agent_client, "_http_json", **answer), patch.object(agent_client, "_ask_at_once", ask):
            yield

    def row(self, *names: str) -> Dict[str, Any]:
        """Return columns of the unit's row.

        Args:
            *names: Column names.

        Returns:
            Name -> stored value.

        """
        return ACUnit.objects.values(*names).get(slug=self.slug)

    def test_configuration_changed_while_a_call_waits_survives(self) -> None:
        """Host, port, enabled and the other units.yaml columns stay as the config sync left them."""
        calls: Dict[str, Callable[[ACUnit], Any]] = {
            "command": lambda unit: agent_client.send_unit_command(unit, {"power": "ON"}),
            "toggle": agent_client.toggle_unit_power,
            "poll": agent_client.fetch_unit_state,
            "push": agent_client.push_unit_ota_update,
        }
        original: Dict[str, Any] = self.row(*self.CONFIG)
        # An answer, and a refused connection after which the local simulator stands in.
        for reply in (agent_payload(), ConnectionRefusedError()):
            for name, call in calls.items():
                with self.subTest(call=name, reply=repr(reply)[:30]):
                    ACUnit.objects.filter(slug=self.slug).update(**original)
                    unit: ACUnit = ACUnit.objects.get(slug=self.slug)
                    with self.changing(reply, **self.CONFIG):
                        call(unit)
                    self.assertEqual(self.row(*self.CONFIG), self.CONFIG)
                    self.assertTrue(self.row("is_online")["is_online"], "the reply itself was stored")

    def test_a_reply_without_confirmed_state_leaves_newer_settings_alone(self) -> None:
        """An agent whose indoor unit does not answer changes no setting, also not back to the old copy."""
        unit: ACUnit = ACUnit.objects.get(slug=self.slug)
        changes: Dict[str, Any] = {"power": "ON", "mode": "HEAT", "target_temp": 26.0, "room_temp": 19.0}
        with self.changing(agent_payload(connected=False), **changes):
            agent_client.send_unit_command(unit, {"power": "OFF"})
        self.assertEqual(self.row(*changes), changes)
        self.assertFalse(self.row("cn105_connected")["cn105_connected"])

    def test_a_poll_older_than_the_row_is_not_stored(self) -> None:
        """A command confirmed after the poll had started wins over the poll's reply and over its failure."""
        newer: Dict[str, Any] = {"power": "ON", "target_temp": 27.0, "last_error": "", "is_online": True}
        os.environ["AC_FALLBACK_SIMULATOR"] = "0"
        for reply in (agent_payload(power="OFF"), TimeoutError("timed out"), ConnectionRefusedError()):
            for parallel in (True, False):
                with self.subTest(reply=repr(reply)[:30], parallel=parallel):
                    ACUnit.objects.filter(slug=self.slug).update(power="OFF", target_temp=20.0, last_synced_at=None)
                    unit: ACUnit = ACUnit.objects.get(slug=self.slug)
                    with self.changing(reply, **newer, last_synced_at=timezone.now):
                        if parallel:
                            (returned,) = agent_client.fetch_units_state([unit])
                        else:
                            returned = agent_client.fetch_unit_state(unit)
                    self.assertEqual(self.row(*newer), newer)
                    self.assertEqual({name: getattr(returned, name) for name in newer}, newer)

    def test_a_poll_newer_than_the_row_is_stored(self) -> None:
        """Settings confirmed before the poll started do not hold its reply back."""
        ACUnit.objects.filter(slug=self.slug).update(
            power="ON", last_synced_at=timezone.now() - timedelta(milliseconds=1)
        )
        with patch.object(agent_client, "_http_json", return_value=agent_payload(power="OFF")):
            agent_client.fetch_unit_state(ACUnit.objects.get(slug=self.slug))
        self.assertEqual(self.row("power"), {"power": "OFF"})

    def test_a_time_still_to_come_does_not_hold_polls_back(self) -> None:
        """Settings stored before the clock was set back by hours are replaced by the next poll."""
        ACUnit.objects.filter(slug=self.slug).update(power="ON", last_synced_at=timezone.now() + timedelta(hours=8))
        with patch.object(agent_client, "_http_json", return_value=agent_payload(power="OFF")):
            unit: ACUnit = agent_client.fetch_unit_state(ACUnit.objects.get(slug=self.slug))
        self.assertEqual(self.row("power"), {"power": "OFF"})
        assert unit.last_synced_at is not None
        self.assertLess(unit.last_synced_at, timezone.now() + timedelta(minutes=1))


class SetpointStepTests(WebUIApiTestBase):
    """The setpoint step an agent reports is stored with the settings and served to the page."""

    def refresh(self, **state: Any) -> Any:
        """Refresh the unit against an agent whose state has the given extra values.

        Args:
            **state: Values to put into the agent's `state`.

        Returns:
            The `target_temp_step` the overview then has.

        """
        reply: Dict[str, Any] = agent_payload()
        reply["state"].update(state)
        with patch.object(agent_client, "_http_json", return_value=reply):
            overview: Dict[str, Any] = self.client.get("/api/overview?refresh=1").json()
        return next(u for u in overview["units"] if u["slug"] == self.slug)["target_temp_step"]

    def test_only_half_and_whole_degrees_are_accepted(self) -> None:
        """1 and 0.5 are stored; an agent that sends nothing or anything else counts as 0.5."""
        self.assertEqual(self.client.get("/api/overview").json()["units"][0]["target_temp_step"], 0.5)
        for sent, stored in (
            (1.0, 1.0), (1, 1.0), (0.5, 0.5), (0.1, 0.5), (2, 0.5), (0, 0.5), (True, 0.5), ("1.0", 0.5), (None, 0.5),
            ([1.0], 0.5), (float("nan"), 0.5),
        ):  # fmt: skip
            with self.subTest(sent=sent):
                self.assertEqual(self.refresh(target_temp_step=1.0), 1.0)
                self.assertEqual(self.refresh(target_temp_step=sent), stored)
        self.assertEqual(self.refresh(target_temp_step=1.0), 1.0)
        self.assertEqual(self.refresh(), 0.5)

    def test_a_reply_without_confirmed_state_keeps_the_step(self) -> None:
        """A restarted agent that has not heard its indoor unit yet reports its own default, which is not stored."""
        self.assertEqual(self.refresh(target_temp_step=1.0), 1.0)
        self.assertEqual(self.refresh(target_temp_step=0.5, connected=False), 1.0)


class SimulatorCreationTests(WebUIApiTestBase):
    """The development server's threads share one simulator per unit."""

    def test_two_threads_get_the_same_simulator(self) -> None:
        """Two requests that need a unit's simulator at the same time create it once."""
        unit: ACUnit = ACUnit.objects.get(slug=self.slug)
        created: list[AgentRuntime] = []
        both: threading.Barrier = threading.Barrier(2, timeout=10.0)

        def slow_runtime(**kwargs: Any) -> AgentRuntime:
            """Create a simulator slowly enough for the other thread to look for one meanwhile.

            Args:
                **kwargs: `AgentRuntime` options.

            Returns:
                The simulator.

            """
            created.append(AgentRuntime(**kwargs))
            time.sleep(0.3)
            return created[-1]

        def ask() -> AgentRuntime:
            """Ask for the simulator together with the other thread.

            Returns:
                The simulator.

            """
            both.wait()
            return agent_client._get_local_simulator(unit)

        with (
            patch.object(agent_client, "AgentRuntime", slow_runtime),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first, second = [future.result() for future in [pool.submit(ask), pool.submit(ask)]]
        self.assertEqual(len(created), 1)
        self.assertIs(first, second)


class SlowServer(BaseHTTPRequestHandler):
    """Stand-in for an agent and for the WebUI: answers every GET after `delay` seconds."""

    delay: float = 0.0

    def do_GET(self) -> None:  # noqa: N802
        """Send one body that satisfies both the agent client and the smoke check."""
        time.sleep(type(self).delay)
        body: bytes = json.dumps({"title": "Mitsubishi CN105", "units": [], "meta": {}}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Log nothing.

        Args:
            format: Message format.
            *args: Message arguments.

        """


class AgentConnectionTests(TestCase):
    """How the WebUI opens its connections to the Pis, and the smoke check its own to the WebUI."""

    def setUp(self) -> None:
        """Serve on loopback."""
        server: ThreadingHTTPServer = ThreadingHTTPServer(("127.0.0.1", 0), SlowServer)
        thread: threading.Thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url: str = f"http://127.0.0.1:{server.server_port}"

    def test_proxy_variables_are_ignored(self) -> None:
        """Calls to an agent and the smoke check go straight to their host in a process started with a proxy set.

        Nothing listens at the proxy's address, so a call that used it would fail.
        """
        code: str = (
            "import sys, django; django.setup(); "
            "from ac_control.ac_manager.client import _http_json; "
            "from ac_control.smoke_check import run_smoke_check; "
            "print(_http_json('GET', sys.argv[1] + '/api/state')['title']); run_smoke_check(sys.argv[1])"
        )
        result: subprocess.CompletedProcess[str] = subprocess.run(
            [sys.executable, "-c", code, self.url],
            env={
                "PATH": os.defpath,
                "PYTHONPATH": str(Path(agent_client.__file__).resolve().parents[2]),
                "DJANGO_SETTINGS_MODULE": "ac_control.webui.settings",
                "http_proxy": "http://127.0.0.1:9",
                "HTTP_PROXY": "http://127.0.0.1:9",
                "all_proxy": "http://127.0.0.1:9",
            },
            cwd=self.enterContext(tempfile.TemporaryDirectory()),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            ["Mitsubishi CN105", f"Smoke check passed for {self.url} (0 units configured)"],
        )

    def test_connecting_has_its_own_shorter_limit_and_reads_keep_the_full_one(self) -> None:
        """A connection is given 4 s, or the call's own timeout when shorter; each read has the call's timeout."""
        limits: list[Any] = []
        sockets: list[socket.socket] = []
        real_connect: Callable[..., socket.socket] = socket.create_connection

        def connect(address: Any, timeout: Any = None, source_address: Any = None) -> socket.socket:
            """Record the limit, then connect.

            Args:
                address: Host and port.
                timeout: The limit for connecting.
                source_address: Local address.

            Returns:
                The connected socket.

            """
            limits.append(timeout)
            sockets.append(real_connect(address, timeout, source_address))
            return sockets[-1]

        read_limits: list[Any] = []
        real_getresponse: Callable[..., Any] = HTTPConnection.getresponse

        def getresponse(connection: HTTPConnection) -> Any:
            """Record the socket's timeout when the reply is about to be read.

            Args:
                connection: The connection.

            Returns:
                The response.

            """
            read_limits.append(connection.sock.gettimeout())
            return real_getresponse(connection)

        with (
            patch("socket.create_connection", connect),
            patch.object(HTTPConnection, "getresponse", getresponse),
        ):
            for timeout in (11.0, 9.0, 2.5):
                REAL_HTTP_JSON("GET", f"{self.url}/api/state", timeout=timeout)
        self.assertEqual(limits, [4.0, 4.0, 2.5])
        self.assertEqual(read_limits, [11.0, 9.0, 2.5])

    def test_a_reply_slower_than_the_connect_limit_is_still_read(self) -> None:
        """With 0.3 s to connect, a reply that takes 0.8 s arrives within the call's 10 s."""
        with patch.object(SlowServer, "delay", 0.8), patch.object(agent_client, "CONNECT_TIMEOUT_SECONDS", 0.3):
            self.assertEqual(REAL_HTTP_JSON("GET", f"{self.url}/api/state", timeout=10.0)["units"], [])

    def test_a_pi_that_is_off_and_one_that_is_silent_are_told_apart(self) -> None:
        """The message names the limit that ran out: 4 s to connect, or the call's own timeout for the reply."""
        unit: ACUnit = ACUnit(slug="den", name="Den", host="127.0.0.1", port=int(self.url.rsplit(":", 1)[1]))
        unit.save()
        with patch("socket.create_connection", side_effect=TimeoutError("timed out")):
            agent_client.send_unit_command(unit, {"power": "ON"})
        self.assertEqual(
            unit.last_error,
            f"Command failed: Unreachable at 127.0.0.1:{unit.port} (connection timed out after 4 s)",
        )
        with patch.object(SlowServer, "delay", 1.5), patch.object(agent_client, "DEFAULT_TIMEOUT_SECONDS", 0.5):
            agent_client.fetch_unit_state(unit, refresh=False)
        self.assertEqual(
            unit.last_error,
            f"Poll failed: Timed out at 127.0.0.1:{unit.port}: the agent accepted the connection but sent no reply "
            "within 0.5 s",
        )


class RecordingAgent(BaseHTTPRequestHandler):
    """Stand-in for an agent that notes the commands it gets and never ends its reply to a poll."""

    commands: list[str] = []

    def do_POST(self) -> None:  # noqa: N802
        """Note the command and answer that the unit now has the requested power."""
        command: str = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
        type(self).commands.append(command)
        body: bytes = json.dumps(agent_payload(power=json.loads(command)["power"])).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        """Send one byte after another until the client goes."""
        self.send_response(200)
        self.end_headers()
        with contextlib.suppress(OSError):
            while True:
                self.wfile.write(b" ")
                time.sleep(0.05)

    def log_message(self, format: str, *args: Any) -> None:
        """Log nothing.

        Args:
            format: Message format.
            *args: Message arguments.

        """


class GivenUpCallTests(TestCase):
    """A call given up at its deadline sends nothing afterwards, and its thread ends."""

    def setUp(self) -> None:
        """Start the agent and store its unit."""
        self.enterContext(patch.object(RecordingAgent, "commands", []))
        server: ThreadingHTTPServer = ThreadingHTTPServer(("127.0.0.1", 0), RecordingAgent)
        thread: threading.Thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.unit: ACUnit = ACUnit.objects.create(slug="den", name="Den", host="den.lan", port=server.server_port)

    def assert_calls_end(self) -> None:
        """Check that no agent call runs on; the threads get 10 s to notice."""
        calls: list[threading.Thread] = [t for t in threading.enumerate() if t.name.startswith("agent-call")]
        for call in calls:
            call.join(10.0)
        self.assertEqual([call.name for call in calls if call.is_alive()], [])

    def test_a_command_given_up_before_it_was_sent_is_never_sent(self) -> None:
        """A name lookup that ends after the deadline does not let the old command through behind a newer one."""
        looked_up: threading.Event = threading.Event()
        self.addCleanup(looked_up.set)
        lookups: list[str] = []
        real_getaddrinfo: Callable[..., Any] = socket.getaddrinfo

        def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            """Look the unit's name up as loopback; the first lookup waits.

            Args:
                host: Host name.
                *args: Port and the like.
                **kwargs: Family and the like.

            Returns:
                The addresses.

            """
            if host != "den.lan":
                return real_getaddrinfo(host, *args, **kwargs)
            lookups.append(host)
            if len(lookups) == 1:
                looked_up.wait(30.0)
            return real_getaddrinfo("127.0.0.1", *args, **kwargs)

        self.enterContext(patch("socket.getaddrinfo", getaddrinfo))
        with patch.object(agent_client, "COMMAND_TIMEOUT_SECONDS", 0.3):
            agent_client.send_unit_command(self.unit, {"power": "ON"})
        self.assertIn("no complete reply within the command's 1.6 s deadline", self.unit.last_error)
        agent_client.send_unit_command(self.unit, {"power": "OFF"})
        self.assertEqual((self.unit.power, self.unit.last_error), ("OFF", ""))
        looked_up.set()
        self.assert_calls_end()
        self.assertEqual(RecordingAgent.commands, ['{"power": "OFF"}'])

    def test_a_reply_that_never_ends_does_not_keep_its_thread(self) -> None:
        """The connection is cut at the deadline, so neither a command's exit nor the server's stop waits for the Pi."""
        self.unit.host = "127.0.0.1"
        with patch.object(agent_client, "DEFAULT_TIMEOUT_SECONDS", 0.3):
            agent_client.fetch_unit_state(self.unit, refresh=False)
        self.assertIn("no complete reply within the poll's 1.6 s deadline", self.unit.last_error)
        self.assert_calls_end()


class UnreportedWideVaneTests(WebUIApiTestBase):
    """A unit that does not report its wide vane: stored as empty text, and a 202 that does not advise a refresh."""

    def reply_202(self, unconfirmed: Any, unreported: Any, error: str) -> Dict[str, Any]:
        """Build the agent's 202 for a wide-vane command, as agents from 0.1.4 on send it.

        Args:
            unconfirmed: The `unconfirmed` list, or None to leave it out (an older agent).
            unreported: The `unreported` list, or None to leave it out.
            error: The agent's reason.

        Returns:
            Agent JSON payload.

        """
        reply: Dict[str, Any] = agent_payload()
        reply["state"]["wide_vane"] = ""
        reply.update({"applied": True, "confirmed": False, "requested": {"wide_vane": "<<"}, "error": error})
        if unconfirmed is not None:
            reply["unconfirmed"] = unconfirmed
        if unreported is not None:
            reply["unreported"] = unreported
        return reply

    def test_a_wide_vane_the_unit_does_not_report_is_logged_without_refresh_advice(self) -> None:
        """The log says the command was sent and the unit does not report it; the card shows no wide vane."""
        reason: str = (
            "CN105 command sent; this unit does not report its wide vane, so that cannot be confirmed (the "
            "indoor unit acknowledged the command with 0x61 on /dev/serial0)"
        )
        with patch.object(
            agent_client, "_http_json", return_value=self.reply_202(["wide_vane"], ["wide_vane"], reason)
        ):
            resp: Dict[str, Any] = self.post_json(
                self.client, f"/api/units/{self.slug}/update", {"wide_vane": "<<"}
            ).json()
        log: CommandLog = CommandLog.objects.latest("id")
        self.assertEqual(log.summary, "wide_vane=<< (sent; this unit does not report its wide vane)")
        self.assertFalse(log.success)
        self.assertEqual(resp["unit"]["wide_vane"], "")
        self.assertEqual(resp["error"], reason)
        self.assertNotIn("refresh", resp["error"])

    def test_other_unconfirmed_fields_or_an_older_agent_still_advise_a_refresh(self) -> None:
        """A field the unit does report but did not show, or a 202 without the lists, keeps the refresh advice."""
        for unconfirmed, unreported in ((["mode", "wide_vane"], ["wide_vane"]), (["wide_vane"], []), (None, None)):
            with self.subTest(unconfirmed=unconfirmed, unreported=unreported):
                reply: Dict[str, Any] = self.reply_202(unconfirmed, unreported, "applied but not confirmed")
                with patch.object(agent_client, "_http_json", return_value=reply):
                    self.post_json(self.client, f"/api/units/{self.slug}/update", {"wide_vane": "<<"})
                self.assertEqual(
                    CommandLog.objects.latest("id").summary,
                    "wide_vane=<< (applied, not confirmed: refresh before retrying)",
                )

    def test_simulator_starts_for_a_unit_stored_without_a_wide_vane(self) -> None:
        """The loopback simulator stands in for a unit stored with an empty wide vane instead of failing."""
        ACUnit.objects.filter(slug=self.slug).update(wide_vane="")
        overview = self.client.get("/api/overview?refresh=1")
        self.assertEqual(overview.status_code, 200)
        unit: Dict[str, Any] = next(u for u in overview.json()["units"] if u["slug"] == self.slug)
        self.assertEqual((unit["is_online"], unit["mock_mode"]), (True, True))


# The card's note for unanswered readings. It must hold when the unit has never answered (the card then shows a
# placeholder) and keeps the words "did not answer", "room temperature" and "compressor status".
ROOM_NOTE: str = (
    "The indoor unit did not answer the agent's last room temperature (0x03) request (or has not been asked for it "
    "since the agent started); the room temperature shown is the last one stored, or a placeholder if the unit has "
    "never reported one (the CN105 link is up)"
)
STATUS_NOTE: str = (
    "The indoor unit did not answer the agent's last compressor status (0x06) request (or has not been asked for it "
    "since the agent started); the compressor status shown is the last one stored, or a placeholder if the unit has "
    "never reported one (the CN105 link is up)"
)
BOTH_NOTE: str = (
    "The indoor unit did not answer the agent's last room temperature (0x03) or compressor status (0x06) requests (or "
    "has not been asked for them since the agent started); the room temperature and compressor status shown are the "
    "last ones stored, or placeholders if the unit has never reported them (the CN105 link is up)"
)


class UnansweredReadingTests(WebUIApiTestBase):
    """Agents from 0.1.6 on list unanswered readings in `state.unanswered`; the card keeps and names them."""

    def reply(self, unanswered: Any, room_temp: float = 24.0, operating: bool = False) -> Dict[str, Any]:
        """Build a confirmed agent reply with the given `unanswered` value.

        Args:
            unanswered: The `state.unanswered` value; `...` leaves the key out (an agent older than 0.1.6).
            room_temp: The agent's room temperature.
            operating: The agent's compressor state.

        Returns:
            Agent JSON payload.

        """
        reply: Dict[str, Any] = agent_payload(power="ON")
        reply["state"].update({"room_temp": room_temp, "operating": operating})
        if unanswered is not ...:
            reply["state"]["unanswered"] = unanswered
        return reply

    def refresh(self, reply: Dict[str, Any]) -> Dict[str, Any]:
        """Run Refresh Status against one agent reply and return the living-room card.

        Args:
            reply: What every agent answers.

        Returns:
            The serialized unit.

        """
        with patch.object(agent_client, "_http_json", return_value=reply):
            overview: Dict[str, Any] = self.client.get("/api/overview?refresh=1").json()
        return next(u for u in overview["units"] if u["slug"] == self.slug)

    def test_unanswered_readings_keep_their_stored_values_and_are_named(self) -> None:
        """Both unanswered: the stored 21.5 C and running compressor stay, the note names both, settings still move."""
        self.refresh(self.reply([], room_temp=21.5, operating=True))
        unit: Dict[str, Any] = self.refresh(self.reply(["room_temp", "operating"], room_temp=24.0, operating=False))
        self.assertEqual((unit["room_temp"], unit["operating"]), (21.5, True))
        self.assertEqual((unit["is_online"], unit["cn105_connected"], unit["power"]), (True, True, "ON"))
        self.assertIsNotNone(unit["last_synced_at"])
        self.assertEqual(unit["last_error"], BOTH_NOTE)

        unit = self.refresh(self.reply(["operating"], room_temp=20.0, operating=False))
        self.assertEqual((unit["room_temp"], unit["operating"], unit["last_error"]), (20.0, True, STATUS_NOTE))
        unit = self.refresh(self.reply(["room_temp"], room_temp=26.0, operating=False))
        self.assertEqual((unit["room_temp"], unit["operating"], unit["last_error"]), (20.0, False, ROOM_NOTE))
        unit = self.refresh(self.reply([], room_temp=22.0, operating=True))
        self.assertEqual((unit["room_temp"], unit["operating"], unit["last_error"]), (22.0, True, ""))

    def test_a_successful_command_shows_the_note_and_counts_as_a_success(self) -> None:
        """A confirmed command's reply that lists a reading: the value is kept, the card names it, the call succeeds."""
        self.refresh(self.reply([], room_temp=21.5))
        with patch.object(agent_client, "_http_json", return_value=self.reply(["room_temp"], room_temp=24.0)):
            resp: Dict[str, Any] = self.post_json(
                self.client, f"/api/units/{self.slug}/update", {"mode": "COOL"}
            ).json()
        self.assertTrue(resp["ok"], resp)
        self.assertNotIn("error", resp)
        self.assertEqual((resp["unit"]["last_error"], resp["unit"]["room_temp"]), (ROOM_NOTE, 21.5))
        self.assertTrue(CommandLog.objects.latest("id").success)
        with patch.object(agent_client, "_http_json", return_value=self.reply(["operating"], operating=False)):
            resp = self.post_json(self.client, f"/api/units/{self.slug}/toggle", None).json()
        self.assertTrue(resp["ok"], resp)
        self.assertEqual(resp["unit"]["last_error"], STATUS_NOTE)
        self.assertTrue(CommandLog.objects.latest("id").success)
        # Nothing listed: the next successful command clears the note.
        with patch.object(agent_client, "_http_json", return_value=self.reply([], room_temp=22.0)):
            resp = self.post_json(self.client, f"/api/units/{self.slug}/update", {"mode": "HEAT"}).json()
        self.assertEqual((resp["ok"], resp["unit"]["last_error"], resp["unit"]["room_temp"]), (True, "", 22.0))

    def test_a_failed_command_shows_its_own_failure(self) -> None:
        """A 503 or a 202 whose state lists a reading shows the command's failure, never the note, and logs it."""
        self.refresh(self.reply(["room_temp"], room_temp=21.5))
        body: Dict[str, Any] = {
            "error": "CN105 command not acknowledged: no valid 0x61 reply",
            **self.reply(["room_temp"]),
        }
        with patch.object(agent_client, "_http_json", side_effect=http_error(503, body)):
            resp: Dict[str, Any] = self.post_json(
                self.client, f"/api/units/{self.slug}/update", {"mode": "COOL"}
            ).json()
        self.assertFalse(resp["ok"])
        self.assertIn("CN105 command not acknowledged", resp["error"])
        self.assertEqual(resp["unit"]["last_error"], resp["error"])
        self.assertFalse(CommandLog.objects.latest("id").success)

        unconfirmed: Dict[str, Any] = self.reply(["room_temp"])
        reason: str = "CN105 command applied but not confirmed: after 2 settings read-backs it still reports mode HEAT"
        unconfirmed.update({"applied": True, "confirmed": False, "requested": {"mode": "COOL"}, "error": reason})
        with patch.object(agent_client, "_http_json", return_value=unconfirmed):
            resp = self.post_json(self.client, f"/api/units/{self.slug}/update", {"mode": "COOL"}).json()
        self.assertFalse(resp["ok"])
        self.assertEqual((resp["error"], resp["unit"]["last_error"]), (reason, reason))
        self.assertEqual(ACUnit.objects.get(slug=self.slug).last_error, reason)
        self.assertFalse(CommandLog.objects.latest("id").success)

    def test_the_note_is_stored_and_shown_again_without_asking_the_agent(self) -> None:
        """The note is saved: a reload of the database and an overview without refresh still show it."""
        self.refresh(self.reply(["room_temp", "operating"]))
        self.assertEqual(ACUnit.objects.get(slug=self.slug).last_error, BOTH_NOTE)
        with patch.object(agent_client, "_http_json", side_effect=AssertionError("no agent call expected")):
            overview: Dict[str, Any] = self.client.get("/api/overview").json()
        unit: Dict[str, Any] = next(u for u in overview["units"] if u["slug"] == self.slug)
        self.assertEqual(unit["last_error"], BOTH_NOTE)
        with patch.object(agent_client, "_http_json", return_value=self.reply(["room_temp"])):
            self.post_json(self.client, f"/api/units/{self.slug}/update", {"mode": "COOL"})
        self.assertEqual(ACUnit.objects.get(slug=self.slug).last_error, ROOM_NOTE)

    def test_the_simulator_answers_both_readings(self) -> None:
        """The loopback simulator lists nothing: no note after a refresh or a command; its room reading is stored."""
        unit: Dict[str, Any] = next(
            u for u in self.client.get("/api/overview?refresh=1").json()["units"] if u["slug"] == self.slug
        )
        self.assertEqual((unit["mock_mode"], unit["last_error"]), (True, ""))
        simulator: Any = agent_client._LOCAL_SIMULATORS[self.slug]
        self.assertEqual(simulator.cn105.state.unanswered, [])
        resp: Dict[str, Any] = self.post_json(
            self.client, f"/api/units/{self.slug}/update", {"power": "ON", "target_temp": 30.0}
        ).json()
        self.assertEqual((resp["ok"], resp["unit"]["last_error"]), (True, ""))
        before: float = resp["unit"]["room_temp"]
        unit = next(u for u in self.client.get("/api/overview?refresh=1").json()["units"] if u["slug"] == self.slug)
        # The simulator moves its room 0.5 C towards the target on each refresh, and the card stores it.
        self.assertEqual((unit["room_temp"], unit["last_error"]), (before + 0.5, ""))

    def test_only_the_notes_count_as_notes(self) -> None:
        """`is_unanswered_note` knows every note the card can show, in either order, and nothing else."""
        reversed_note: str = (
            "The indoor unit did not answer the agent's last compressor status (0x06) or room temperature (0x03) "
            "requests (or has not been asked for them since the agent started); the compressor status and room "
            "temperature shown are the last ones stored, or placeholders if the unit has never reported them (the "
            "CN105 link is up)"
        )
        for note in (ROOM_NOTE, STATUS_NOTE, BOTH_NOTE, reversed_note):
            with self.subTest(note=note[:60]):
                self.assertTrue(agent_client.is_unanswered_note(note))
        for text in (
            "",
            "Pi reachable, but the CN105 link to the indoor unit is down: x",
            ROOM_NOTE + ".",
            BOTH_NOTE[:-1],
        ):
            with self.subTest(text=text[:60]):
                self.assertFalse(agent_client.is_unanswered_note(text))

    def test_odd_values_and_older_agents(self) -> None:
        """No key (older agent), text, null or unknown names count as nothing unanswered; known names still count."""
        for unanswered in (..., "room_temp", None, {"room_temp": True}, ["x", 5, None]):
            with self.subTest(unanswered=repr(unanswered)):
                unit: Dict[str, Any] = self.refresh(self.reply(unanswered, room_temp=19.0))
                self.assertEqual((unit["room_temp"], unit["last_error"]), (19.0, ""))
        unit = self.refresh(self.reply(["x", "room_temp", 5], room_temp=30.0))
        self.assertEqual((unit["room_temp"], unit["last_error"]), (19.0, ROOM_NOTE))

    def test_a_link_down_reply_shows_the_link_s_reason(self) -> None:
        """With the link down nothing is stored anyway, and the card names the link, not the readings."""
        reply: Dict[str, Any] = self.reply(["room_temp"])
        reply["state"].update({"connected": False, "link_error": "No valid reply to CN105 info request 0x02"})
        unit: Dict[str, Any] = self.refresh(reply)
        self.assertEqual(unit["cn105_connected"], False)
        self.assertIn(
            "CN105 link to the indoor unit is down: No valid reply to CN105 info request 0x02", unit["last_error"]
        )

    def test_poll_units_prints_the_note(self) -> None:
        """`ac-control-manage poll_units` (make poll) shows the note after "CN105 link up"."""
        out: io.StringIO = io.StringIO()
        with patch.object(agent_client, "_http_json", return_value=self.reply(["room_temp"])):
            call_command("poll_units", stdout=out)
        self.assertIn(f"[{self.slug}] ONLINE (CN105 link up; {ROOM_NOTE})", out.getvalue())
        out = io.StringIO()
        with patch.object(agent_client, "_http_json", return_value=self.reply([])):
            call_command("poll_units", stdout=out)
        self.assertIn(f"[{self.slug}] ONLINE (CN105 link up) |", out.getvalue())
