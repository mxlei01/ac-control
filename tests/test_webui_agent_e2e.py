"""End-to-end tests: the WebUI drives a real in-process Pi agent over HTTP.

The agent runs on 127.0.0.1 with an OS-assigned port, and its OTA target is a temporary
directory, so nothing outside the test's own directories is written. The simulator fallback is
off, so every request below really crosses the agent's hardened HTTP layer (Origin, Host,
media-type and size checks). gpiozero is blocked, so GPIO always uses virtual pins, and the
agent's restart function is replaced by a recorder, so a scheduled restart can never end or
re-execute the test runner.

The hardware-mode tests start the agent without mock mode on a serial device path that does not
exist: the agent stays up with its CN105 link down, as on a Pi whose UART is not set up. The
silent-unit tests give it a serial port that opens but never answers, as with CN105 unplugged.
The read-back-lost tests give it a unit that acknowledges a command but then answers neither
settings read-back, so the agent replies 202 (applied, not confirmed); the read-back-differs tests
give it a unit that acknowledges a command but keeps reporting its old settings, which is also 202.
Neither unit reports its wide vane (data byte 10 of its settings reply is 0x00). The quiet-readings tests give
it a unit that answers the settings and commands but not always the room-temperature or compressor-status request,
and that may answer a command with response code 0xFF.
The dashboard-button tests run the page's app.js under node for the click and send what it posts on to the agent; one
of their units reports whole degrees only.
The agent's CN105 pacing (frames 1 s apart, 2 s after opening the port) runs on a fake clock, so
no test sleeps for it.
"""

from __future__ import annotations

import functools
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from ac_control.ac_manager.config_loader import sync_from_home_config
from ac_control.ac_manager.models import ACUnit, CommandLog
from ac_control.rpi_agent.ota import compute_agent_version
from ac_control.rpi_agent.server import create_server
from tests.test_webui_dashboard import NODE, NODE_REQUIRED, run_dashboard_script

EXAMPLE_HOME: Path = Path(__file__).resolve().parents[1] / "examples" / "ac-control-home"
SLUG: str = "living-room"


class SkippedSleepClock:
    """Stand-in for the `time` module inside `cn105.py` whose `sleep()` moves a fake monotonic clock."""

    def __init__(self) -> None:
        """Start the fake monotonic clock at 1000 s."""
        self.now: float = 1000.0
        self.lock: threading.Lock = threading.Lock()

    def monotonic(self) -> float:
        """Return the fake monotonic time.

        Returns:
            Seconds.

        """
        with self.lock:
            return self.now

    def time(self) -> float:
        """Return the real wall-clock time.

        Returns:
            Seconds since the epoch.

        """
        return time.time()

    def sleep(self, seconds: float) -> None:
        """Advance the fake clock instead of sleeping.

        Args:
            seconds: Requested sleep.

        """
        with self.lock:
            self.now += seconds


def restore_module(name: str, was_present: bool, module: Any) -> None:
    """Put back one `sys.modules` entry that a test replaced.

    Args:
        name: Module name.
        was_present: Whether the entry existed before the test.
        module: The previous value.

    """
    if was_present:
        sys.modules[name] = module
    else:
        sys.modules.pop(name, None)


class SilentSerial:
    """pyserial stand-in for a UART that opens but never answers, as with CN105 unplugged."""

    def __init__(self, frames: list[bytes], **kwargs: Any) -> None:
        """Record written frames in `frames`; pyserial's keyword arguments are ignored.

        Args:
            frames: List that receives every frame the agent writes.
            **kwargs: pyserial `Serial` options.

        """
        self.frames: list[bytes] = frames

    def reset_input_buffer(self) -> None:
        """Do nothing: there is never pending input."""

    def write(self, data: bytes) -> int:
        """Record a frame.

        Args:
            data: Frame bytes.

        Returns:
            Number of bytes written.

        """
        self.frames.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        """Do nothing: writes are recorded at once."""

    def read(self, size: int = 1) -> bytes:
        """Return no bytes, as a read that timed out does.

        Args:
            size: Requested byte count.

        Returns:
            Always `b""`.

        """
        return b""

    def close(self) -> None:
        """Do nothing."""


def cn105_frame(packet_type: int, payload: bytes) -> bytes:
    """Build a CN105 reply frame with its checksum: 0xFC minus the sum of the bytes before it, kept to the low byte.

    Args:
        packet_type: Packet type byte, such as `0x7A` or `0x62`.
        payload: Frame payload.

    Returns:
        The framed bytes.

    """
    body: bytes = bytes([0xFC, packet_type, 0x01, 0x30, len(payload)]) + payload
    return body + bytes([(0xFC - sum(body)) & 0xFF])


class ReadBackLostSerial(SilentSerial):
    """UART whose indoor unit answers until it acknowledges a SET, then never answers a settings read-back."""

    def __init__(self, frames: list[bytes], **kwargs: Any) -> None:
        """Start with the unit OFF in COOL at 22.0 C and nothing acknowledged yet.

        Args:
            frames: List that receives every frame the agent writes.
            **kwargs: pyserial `Serial` options.

        """
        super().__init__(frames, **kwargs)
        self.rx: bytearray = bytearray()
        self.set_acknowledged: bool = False

    def reset_input_buffer(self) -> None:
        """Discard unread reply bytes."""
        self.rx.clear()

    def write(self, data: bytes) -> int:
        """Record a frame and queue the unit's reply to it.

        Args:
            data: Frame bytes.

        Returns:
            Number of bytes written.

        """
        written: int = super().write(data)
        if data[1] == 0x5A:
            self.rx += cn105_frame(0x7A, b"\x00")
        elif data[1] == 0x41:
            # Acknowledged with response code 0x00 (OK); every 0x02 read-back after this is lost.
            self.set_acknowledged = True
            self.rx += cn105_frame(0x61, bytes(16))
        elif data[1] == 0x42 and not (data[5] == 0x02 and self.set_acknowledged):
            payload: bytearray = bytearray(16)
            payload[0] = data[5]
            if data[5] == 0x02:
                payload[3] = 0x00  # power OFF
                payload[4] = 0x03  # mode COOL
                payload[11] = 0x80 + 44  # enhanced setpoint byte: 22.0 C
                # Data byte 10 stays 0x00: this unit does not report its wide vane.
            elif data[5] == 0x03:
                payload[6] = 0x80 + 46  # enhanced room temperature byte: 23.0 C
            self.rx += cn105_frame(0x62, bytes(payload))
        return written

    def read(self, size: int = 1) -> bytes:
        """Return queued reply bytes, or none as a read that timed out does.

        Args:
            size: Requested byte count.

        Returns:
            Up to `size` bytes.

        """
        chunk: bytes = bytes(self.rx[:size])
        del self.rx[:size]
        return chunk


class SetIgnoredSerial(ReadBackLostSerial):
    """UART whose indoor unit acknowledges every SET but keeps answering read-backs with its old settings."""

    def write(self, data: bytes) -> int:
        """Record a frame and queue the unit's reply, never applying a SET.

        Args:
            data: Frame bytes.

        Returns:
            Number of bytes written.

        """
        written: int = super().write(data)
        # The parent stops answering 0x02 after an acknowledged SET; this unit keeps answering it, unchanged.
        self.set_acknowledged = False
        return written


class QuietReadingsSerial(SilentSerial):
    """UART whose unit answers handshake, settings and commands; room temperature and compressor status when told.

    Class attributes set by a test, read on every request: `answer_room` and `answer_status` (whether `0x03` and
    `0x06` are answered), `ack_code` (data byte 0 of the `0x61`), `apply_sets` (whether a SET's power and mode
    take effect) and `lose_settings` (how many settings requests, from the next one on, go unanswered).
    """

    answer_room: bool = False
    answer_status: bool = False
    ack_code: int = 0x00
    apply_sets: bool = True
    lose_settings: int = 0

    def __init__(self, frames: list[bytes], **kwargs: Any) -> None:
        """Start with the unit OFF in COOL at 22.0 C.

        Args:
            frames: List that receives every frame the agent writes.
            **kwargs: pyserial `Serial` options.

        """
        super().__init__(frames, **kwargs)
        self.rx: bytearray = bytearray()
        self.power: int = 0x00
        self.mode: int = 0x03

    def reset_input_buffer(self) -> None:
        """Discard unread reply bytes."""
        self.rx.clear()

    def write(self, data: bytes) -> int:
        """Record a frame and queue the unit's reply to it.

        Args:
            data: Frame bytes.

        Returns:
            Number of bytes written.

        """
        written: int = super().write(data)
        cls: type[QuietReadingsSerial] = type(self)
        if data[1] == 0x5A:
            self.rx += cn105_frame(0x7A, b"\x00")
        elif data[1] == 0x41:
            if cls.apply_sets:
                self.power = data[5 + 3] if data[5 + 1] & 0x01 else self.power
                self.mode = data[5 + 4] if data[5 + 1] & 0x02 else self.mode
            self.rx += cn105_frame(0x61, bytes([cls.ack_code]) + bytes(15))
        elif data[1] == 0x42:
            if data[5] == 0x02 and cls.lose_settings:
                # The unit is still starting up: this settings request goes unanswered.
                cls.lose_settings -= 1
                return written
            payload: bytearray = bytearray(16)
            payload[0] = data[5]
            if data[5] == 0x02:
                payload[3], payload[4], payload[11] = self.power, self.mode, 0x80 + 44
            elif data[5] == 0x03 and cls.answer_room:
                payload[6] = 0x80 + 41  # 20.5 C
            elif data[5] == 0x06 and cls.answer_status:
                payload[4] = 0x01  # operating
            if data[5] == 0x02 or (data[5] == 0x03 and cls.answer_room) or (data[5] == 0x06 and cls.answer_status):
                self.rx += cn105_frame(0x62, bytes(payload))
        return written

    def read(self, size: int = 1) -> bytes:
        """Return queued reply bytes, or none as a read that timed out does.

        Args:
            size: Requested byte count.

        Returns:
            Up to `size` bytes.

        """
        chunk: bytes = bytes(self.rx[:size])
        del self.rx[:size]
        return chunk


class WholeDegreeSerial(ReadBackLostSerial):
    """UART whose indoor unit keeps its setpoint in the one-byte form and drops the half-degree bit of a SET."""

    def __init__(self, frames: list[bytes], **kwargs: Any) -> None:
        """Start with the unit OFF in COOL at 22 C.

        Args:
            frames: List that receives every frame the agent writes.
            **kwargs: pyserial `Serial` options.

        """
        super().__init__(frames, **kwargs)
        self.setpoint: int = 31 - 22

    def write(self, data: bytes) -> int:
        """Record a frame and queue the unit's reply to it.

        Args:
            data: Frame bytes.

        Returns:
            Number of bytes written.

        """
        if data[1] == 0x42 and data[5] == 0x02:
            payload: bytearray = bytearray(16)
            payload[0], payload[4], payload[5] = 0x02, 0x03, self.setpoint
            self.frames.append(bytes(data))
            self.rx += cn105_frame(0x62, bytes(payload))
            return len(data)
        if data[1] == 0x41 and data[5 + 1] & 0x04:
            self.setpoint = data[5 + 5] & 0x0F
        return super().write(data)


@override_settings(AC_CONTROL_HOME=EXAMPLE_HOME)
class AgentEndToEndTestBase(TestCase):
    """Start a real agent for the living-room unit and disable the other example unit."""

    mock_agent: bool = True

    def setUp(self) -> None:
        """Start the agent on 127.0.0.1:0 and point the living-room unit at it."""
        self.enterContext(patch.dict(os.environ, {"AC_FALLBACK_SIMULATOR": "0"}))
        self.enterContext(patch.dict("ac_control.ac_manager.client._LOCAL_SIMULATORS", clear=True))
        # Real pins must never be touched, even where gpiozero is installed.
        self.swap_module("gpiozero", None)
        # The agent's CN105 pacing waits move a fake clock instead of sleeping.
        self.enterContext(patch("ac_control.rpi_agent.cn105.time", SkippedSleepClock()))
        self.install_fakes()
        self.restarts: threading.Event = threading.Event()
        # A real restart would exit or re-execute the test runner, so it is recorded instead.
        self.enterContext(patch("ac_control.rpi_agent.ota._restart_process", self.restarts.set))
        tmp: Path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ota_dir: Path = tmp / "rpi_agent"
        self.ota_dir.mkdir()
        self.serial_path: Path = tmp / "no-such-serial"
        self.server, self.runtime = create_server(
            host="127.0.0.1",
            port=0,
            node_name="e2e-node",
            serial_port=str(self.serial_path),
            mock=self.mock_agent,
            ota_target_dir=self.ota_dir,
        )
        # A short poll interval lets shutdown() return at once instead of after serve_forever's 0.5 s default.
        self.thread: threading.Thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()
        self.addCleanup(self.stop_server)

        sync_from_home_config()
        self.unit: ACUnit = ACUnit.objects.get(slug=SLUG)
        self.unit.port = self.server.server_port
        self.unit.save()
        # Only the unit wired to the test agent stays enabled, so no other local port is contacted.
        ACUnit.objects.exclude(pk=self.unit.pk).update(enabled=False)

    def swap_module(self, name: str, module: Any) -> None:
        """Replace one `sys.modules` entry for the duration of the test.

        Only this key is swapped: `patch.dict(sys.modules)` would also drop every module first
        imported during the test, such as the WebUI views, and break later tests.

        Args:
            name: Module name.
            module: Stand-in object, or None to make the import fail.

        """
        had: bool = name in sys.modules
        saved: Any = sys.modules.get(name)
        sys.modules[name] = module
        self.addCleanup(restore_module, name, had, saved)

    def install_fakes(self) -> None:
        """Install stand-ins needed before the agent starts; subclasses override it."""

    def stop_server(self) -> None:
        """Stop the agent's HTTP server and its thread."""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def post(self, path: str, body: Any = None) -> Any:
        """POST to the WebUI, with a JSON body when given.

        Args:
            path: URL path.
            body: Optional JSON-serialisable body.

        Returns:
            Decoded JSON response.

        """
        if body is None:
            return self.client.post(path).json()
        return self.client.post(path, data=body, content_type="application/json").json()

    def refresh(self) -> Dict[str, Any]:
        """Run the dashboard's Refresh Status and return the living-room unit.

        Returns:
            Serialized unit from `/api/overview?refresh=1`.

        """
        overview: Dict[str, Any] = self.client.get("/api/overview?refresh=1").json()
        return next(u for u in overview["units"] if u["slug"] == SLUG)

    def click_on_the_card(self, match: Dict[str, str], text: Optional[str] = None) -> Dict[str, Any]:
        """Click one button of the card as the page shows it now, and send on what app.js posts.

        Args:
            match: The button's `data-` attributes besides the slug.
            text: The button's text, where the attributes fit several.

        Returns:
            `label` (the button's text before the click), `body` (what app.js posted) and `reply` (the WebUI's).

        """
        page: str = self.client.get("/").content.decode("utf-8")
        overview: Dict[str, Any] = self.client.get("/api/overview").json()
        report: Dict[str, Any] = run_dashboard_script(
            page,
            overview,
            """
            async function scenario(h) {
              await h.start();
              const [match, text] = %s;
              const button = h.button(match, text === null ? undefined : text);
              const label = h.text(button.html);
              button.click(); await h.flush();
              return { label, posts: h.posts().map((r) => [r.url, r.body]) };
            }
            """
            % json.dumps([{"slug": SLUG, **match}, text]),
        )["result"]
        ((path, body),) = report["posts"]
        reply: Dict[str, Any] = self.post(path, json.loads(body) if body else None)
        return {"label": report["label"], "body": body, "reply": reply}

    def raw_agent_post(self, path: str, body: bytes, headers: Dict[str, str]) -> tuple[int, Dict[str, Any]]:
        """POST straight to the agent, bypassing the WebUI client.

        Args:
            path: Agent URL path.
            body: Raw request body.
            headers: Request headers.

        Returns:
            Tuple of HTTP status and decoded JSON body.

        """
        url: str = f"http://127.0.0.1:{self.server.server_port}{path}"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()


class RealAgentEndToEndTests(AgentEndToEndTestBase):
    """Update, toggle, refresh and OTA against `create_server(mock=True)`."""

    def test_update_toggle_and_refresh_reach_the_agent(self) -> None:
        """Every dashboard control reaches the agent and comes back as the agent's state."""
        upd = self.post(
            f"/api/units/{SLUG}/update",
            {"power": "ON", "mode": "HEAT", "target_temp": 24.5, "fan_speed": "QUIET", "vane": "2", "wide_vane": "<<"},
        )
        self.assertTrue(upd["ok"], upd)
        state = self.runtime.cn105.state
        self.assertEqual(
            (state.power, state.mode, state.target_temp, state.fan_speed, state.vane, state.wide_vane),
            ("ON", "HEAT", 24.5, "QUIET", "2", "<<"),
        )
        self.assertEqual((upd["unit"]["power"], upd["unit"]["mode"], upd["unit"]["target_temp"]), ("ON", "HEAT", 24.5))
        self.assertTrue(upd["unit"]["is_online"])
        self.assertTrue(upd["unit"]["cn105_connected"])
        self.assertTrue(upd["unit"]["led_state"])

        toggled = self.post(f"/api/units/{SLUG}/toggle")
        self.assertTrue(toggled["ok"])
        self.assertEqual(self.runtime.cn105.state.power, "OFF")
        self.assertEqual(ACUnit.objects.get(slug=SLUG).power, "OFF")

        toggled_back = self.post(f"/api/units/{SLUG}/toggle")
        self.assertTrue(toggled_back["ok"])
        self.assertEqual(self.runtime.cn105.state.power, "ON")
        self.assertEqual(toggled_back["unit"]["power"], "ON")
        self.assertTrue(toggled_back["unit"]["led_state"])

        unit = self.refresh()
        self.assertEqual(unit["room_temp"], self.runtime.cn105.state.room_temp)
        self.assertEqual(unit["agent_version"], compute_agent_version(self.ota_dir))
        self.assertIsNotNone(unit["last_synced_at"])

        sources = set(CommandLog.objects.values_list("source", flat=True))
        self.assertEqual(sources, {"webui"})

    def test_toggle_starts_from_the_units_state_not_the_stored_row(self) -> None:
        """The IR remote switched the unit on behind the WebUI's back; a toggle must switch it off."""
        ACUnit.objects.filter(pk=self.unit.pk).update(power="OFF")
        self.runtime.cn105.apply_settings(power="ON")

        toggled = self.post(f"/api/units/{SLUG}/toggle")
        self.assertTrue(toggled["ok"], toggled)
        self.assertEqual(self.runtime.cn105.state.power, "OFF")
        self.assertEqual(toggled["unit"]["power"], "OFF")
        self.assertEqual(CommandLog.objects.get(source="webui").summary, "Toggled power -> OFF")

    @unittest.skipIf(NODE is None and not NODE_REQUIRED, "node is not installed")
    def test_the_power_button_gives_the_state_the_user_asked_for(self) -> None:
        """The remote control switched the unit behind the WebUI's back; the button does what the card offers."""
        for shown, actual, label, wanted in (
            ("OFF", "ON", "POWER OFF", "ON"),
            ("ON", "OFF", "POWER ON", "OFF"),
            ("OFF", "OFF", "POWER OFF", "ON"),
            ("ON", "ON", "POWER ON", "OFF"),
        ):
            with self.subTest(shown=shown, actual=actual):
                ACUnit.objects.filter(pk=self.unit.pk).update(power=shown)
                self.runtime.cn105.apply_settings(power=actual)
                click: Dict[str, Any] = self.click_on_the_card({"action": "toggle"})
                self.assertEqual(click["label"], label)
                self.assertTrue(click["reply"]["ok"], click)
                self.assertEqual(self.runtime.cn105.state.power, wanted)
                self.assertEqual(click["reply"]["unit"]["power"], wanted)

    def test_a_second_push_of_the_same_code_keeps_the_version_before_it(self) -> None:
        """The WebUI's log and `push_ota` say that the files were installed already; `.ota-prev/` is left alone."""
        (self.ota_dir / "server.py").write_text("VERSION = 0\n", encoding="utf-8")
        self.assertTrue(self.post(f"/api/units/{SLUG}/ota-update")["ok"])
        previous: Path = self.ota_dir / ".ota-prev" / "server.py"
        self.assertEqual(previous.read_text(encoding="utf-8"), "VERSION = 0\n")

        result = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["ota"]["updated_files"], [])
        self.assertIn("(6 files, already installed -> version ", CommandLog.objects.latest("id").summary)
        out = io.StringIO()
        call_command("push_ota", unit=SLUG, stdout=out)
        self.assertRegex(out.getvalue(), r"OTA update OK -> version [0-9a-f]{12} already installed \(127\.0\.0\.1:")
        self.assertEqual(previous.read_text(encoding="utf-8"), "VERSION = 0\n")

    def test_ota_push_installs_the_bundle_in_the_target_directory(self) -> None:
        """The bundle lands in the temporary OTA directory and the unit records the new version."""
        empty_version: str = compute_agent_version(self.ota_dir)
        result = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["ota"]["previous_version"], empty_version)
        self.assertEqual(result["ota"]["new_version"], compute_agent_version())
        self.assertTrue((self.ota_dir / "server.py").is_file())
        self.assertEqual(ACUnit.objects.get(slug=SLUG).agent_version, compute_agent_version())

        out = io.StringIO()
        call_command("push_ota", unit=SLUG, stdout=out)
        self.assertIn("OTA update OK", out.getvalue())

    def test_a_push_without_a_restart_still_clears_a_stored_error(self) -> None:
        """A mock agent installs the bundle without restarting; the push clears an error that is not the note."""
        ACUnit.objects.filter(pk=self.unit.pk).update(last_error="Poll failed: Unreachable (timed out)")
        result = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["ota"]["restarting"])
        self.assertEqual(result["unit"]["last_error"], "")
        self.assertEqual(ACUnit.objects.get(pk=self.unit.pk).last_error, "")

    def test_skipped_restart_is_reported_in_the_log_and_by_push_ota(self) -> None:
        """A mock agent installs the bundle but does not restart, and every report says why."""
        result = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["ota"]["restarting"])
        self.assertIn("mock mode was requested", result["ota"]["restart_skipped_reason"])
        self.assertIn("agent NOT restarted: mock mode was requested", CommandLog.objects.get(source="ota").summary)

        out = io.StringIO()
        call_command("push_ota", unit=SLUG, stdout=out)
        self.assertIn("agent NOT restarted: mock mode was requested", out.getvalue())
        self.assertFalse(self.restarts.is_set())

    def test_running_and_installed_versions_are_kept_apart(self) -> None:
        """The unit stores the code the agent runs next to the files on its disk."""
        before = self.refresh()
        # The agent runs this package's modules, while its OTA directory starts empty.
        self.assertEqual(before["running_version"], compute_agent_version())
        self.assertEqual(before["agent_version"], compute_agent_version(self.ota_dir))
        self.assertNotEqual(before["running_version"], before["agent_version"])

        self.post(f"/api/units/{SLUG}/ota-update")
        after = self.refresh()
        self.assertEqual(after["running_version"], compute_agent_version())
        self.assertEqual(after["agent_version"], compute_agent_version())

    def test_the_agent_under_test_enforces_its_http_checks(self) -> None:
        """The checks the WebUI must satisfy are live here, and a refusal reaches the card with its reason."""
        json_headers: Dict[str, str] = {"Content-Type": "application/json"}
        body: bytes = b'{"power": "ON"}'
        status, reply = self.raw_agent_post(
            "/api/state", body, {**json_headers, "Origin": "https://other-origin.example"}
        )
        self.assertEqual((status, reply["ok"]), (403, False))
        status, _ = self.raw_agent_post("/api/state", body, {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, _ = self.raw_agent_post("/api/state", body, {**json_headers, "Host": "rebind.other-origin.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.runtime.cn105.state.power, "OFF", "no refused request changed the unit")

        with patch("ac_control.rpi_agent.server.is_allowed_host", return_value=False):
            unit = self.refresh()
        self.assertTrue(unit["is_online"])
        self.assertIn("HTTP 403", unit["last_error"])
        self.assertIn("RPI_AGENT_ALLOWED_HOSTS", unit["last_error"])
        self.assertTrue(self.refresh()["cn105_connected"])

    def test_agent_rejection_reason_reaches_the_dashboard(self) -> None:
        """A bundle the agent rejects keeps the agent's reason and leaves the target directory alone."""
        broken_bundle: dict[str, Any] = {"version": "broken", "files": {"server.py": "def broken(:\n"}}
        with patch("ac_control.ac_manager.client.collect_agent_bundle", return_value=broken_bundle):
            result = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertFalse(result["ok"])
        self.assertIn("Syntax error in server.py", result["error"])
        self.assertIn("Syntax error in server.py", result["unit"]["last_error"])
        self.assertTrue(result["unit"]["is_online"])
        self.assertFalse((self.ota_dir / "server.py").exists())


class HardwareModeAgentEndToEndTests(AgentEndToEndTestBase):
    """The agent runs without mock mode on a UART that cannot be opened."""

    mock_agent = False

    def assert_link_down(self, unit: Dict[str, Any], error: Optional[str] = None) -> None:
        """Check that a unit is shown as a reachable Pi whose CN105 link is down, with the reason.

        Args:
            unit: Serialized unit.
            error: Error text to check as well (defaults to the unit's `last_error`).

        """
        self.assertEqual((unit["is_online"], unit["cn105_connected"], unit["mock_mode"]), (True, False, False))
        text: str = unit["last_error"] if error is None else error
        self.assertIn("CN105 link", text)
        self.assertIn(f"Cannot open CN105 UART {self.serial_path}", text)

    def test_unopenable_uart_shows_a_reachable_pi_with_its_link_down(self) -> None:
        """Refresh, update and toggle all report the Pi as reachable and its link as down."""
        # Last confirmed settings; the agent's own defaults (OFF, COOL, 22.0) were never confirmed by the unit.
        ACUnit.objects.filter(pk=self.unit.pk).update(power="ON", mode="HEAT", target_temp=25.0)
        unit = self.refresh()
        self.assert_link_down(unit)
        self.assertIsNone(unit["last_synced_at"], "nothing was confirmed by the indoor unit")
        self.assertEqual((unit["power"], unit["mode"], unit["target_temp"]), ("ON", "HEAT", 25.0))

        state = self.runtime.cn105.state
        before: tuple[str, str, float] = (state.power, state.mode, state.target_temp)
        posts: list[tuple[str, Any]] = [
            (f"/api/units/{SLUG}/update", {"power": "ON", "mode": "HEAT"}),
            (f"/api/units/{SLUG}/toggle", None),
        ]
        for path, body in posts:
            with self.subTest(path=path):
                result = self.post(path, body)
                self.assertFalse(result["ok"])
                self.assertIn("is reachable, but the indoor unit's CN105 link is down", result["error"])
                self.assert_link_down(result["unit"], result["error"])
        self.assertEqual((state.power, state.mode, state.target_temp), before, "no command reached the cache")
        self.assertFalse(CommandLog.objects.filter(success=True).exists())
        self.assertFalse(CommandLog.objects.filter(source__contains="(sim)").exists())

        out = io.StringIO()
        call_command("poll_units", stdout=out)
        self.assertIn("ONLINE (agent reachable, CN105 not answering", out.getvalue())
        self.assertIn(str(self.serial_path), out.getvalue())

    def test_ota_restarts_the_agent_and_the_log_says_so(self) -> None:
        """Without mock mode the agent schedules its restart after OTA, and the WebUI records that."""
        result = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["ota"]["restarting"])
        self.assertEqual(result["ota"]["restart_skipped_reason"], "")
        self.assertTrue(self.restarts.wait(timeout=5), "the agent scheduled its restart")
        self.assertIn("agent restarting", CommandLog.objects.get(source="ota").summary)
        self.assertEqual(result["unit"]["agent_version"], compute_agent_version())
        self.assertEqual(result["unit"]["running_version"], "", "unknown until the restarted agent is polled")


class SilentIndoorUnitEndToEndTests(AgentEndToEndTestBase):
    """The UART opens but the indoor unit never answers, as on the desk before the Pi is wired to the board."""

    mock_agent = False

    def install_fakes(self) -> None:
        """Give the agent a serial port that takes frames and never replies."""
        self.frames: list[bytes] = []
        silent_serial: SimpleNamespace = SimpleNamespace(
            Serial=functools.partial(SilentSerial, self.frames),
            EIGHTBITS=8,
            PARITY_EVEN="E",
            STOPBITS_ONE=1,
        )
        self.swap_module("serial", silent_serial)

    def test_silent_indoor_unit_is_shown_as_reachable_with_its_link_down(self) -> None:
        """Refresh and commands report the Pi as reachable and the missing 0x7A handshake as the reason."""
        unit = self.refresh()
        self.assertEqual((unit["is_online"], unit["cn105_connected"], unit["mock_mode"]), (True, False, False))
        self.assertIn("0x7A handshake", unit["last_error"])

        for path, body in ((f"/api/units/{SLUG}/update", {"power": "ON"}), (f"/api/units/{SLUG}/toggle", None)):
            with self.subTest(path=path):
                result = self.post(path, body)
                self.assertFalse(result["ok"])
                self.assertIn("is reachable, but the indoor unit's CN105 link is down", result["error"])
                self.assertIn("0x7A handshake", result["error"])
                self.assertEqual((result["unit"]["is_online"], result["unit"]["cn105_connected"]), (True, False))
        self.assertEqual(self.runtime.cn105.state.power, "OFF", "an unanswered unit keeps the cached state")
        # Without a handshake reply no SET (0x41) or info request (0x42) frame is ever sent.
        self.assertTrue(self.frames)
        self.assertEqual({frame[:2] for frame in self.frames}, {b"\xfc\x5a"})


@unittest.skipIf(NODE is None and not NODE_REQUIRED, "node is not installed")
class WholeDegreeEndToEndTests(AgentEndToEndTestBase):
    """The indoor unit reports and keeps whole degrees only."""

    mock_agent = False

    def install_fakes(self) -> None:
        """Give the agent a serial port whose unit keeps whole degrees."""
        self.frames: list[bytes] = []
        serial_module: SimpleNamespace = SimpleNamespace(
            Serial=functools.partial(WholeDegreeSerial, self.frames),
            EIGHTBITS=8,
            PARITY_EVEN="E",
            STOPBITS_ONE=1,
        )
        self.swap_module("serial", serial_module)

    def test_every_tap_moves_the_setpoint_and_is_confirmed(self) -> None:
        """The agent reports a step of 1 C, so + and - ask for whole degrees that the unit then shows."""
        unit = self.refresh()
        self.assertEqual((unit["target_temp"], unit["target_temp_step"]), (22.0, 1.0))
        for sign, expected in (("+", 23.0), ("+", 24.0), ("-", 23.0)):
            with self.subTest(sign=sign, expected=expected):
                click: Dict[str, Any] = self.click_on_the_card({"action": "temp-step"}, sign)
                self.assertTrue(click["reply"]["ok"], click)
                self.assertEqual(click["reply"]["unit"]["target_temp"], expected)
                self.assertEqual(self.runtime.cn105.state.target_temp, expected)


class ReadBackLostEndToEndTests(AgentEndToEndTestBase):
    """The unit acknowledges a command (0x61) but its settings read-back is lost, so the agent answers 202."""

    mock_agent = False

    def install_fakes(self) -> None:
        """Give the agent a serial port whose unit stops answering settings requests after a SET."""
        self.frames: list[bytes] = []
        serial_module: SimpleNamespace = SimpleNamespace(
            Serial=functools.partial(ReadBackLostSerial, self.frames),
            EIGHTBITS=8,
            PARITY_EVEN="E",
            STOPBITS_ONE=1,
        )
        self.swap_module("serial", serial_module)

    def test_applied_but_unconfirmed_commands_keep_the_confirmed_state_and_say_so(self) -> None:
        """Toggle and update are logged as applied but not confirmed; the card keeps the confirmed settings."""
        unit = self.refresh()
        self.assertEqual((unit["cn105_connected"], unit["power"], unit["mode"]), (True, "OFF", "COOL"))
        confirmed_at: str = unit["last_synced_at"]

        toggled = self.post(f"/api/units/{SLUG}/toggle")
        self.assertFalse(toggled["ok"])
        self.assertIn("probably applied", toggled["error"])
        # The card keeps the link-down reason; the 202's own error text does not replace it.
        self.assertTrue(toggled["error"].startswith("Pi reachable, but the CN105 link to the indoor unit is down"))
        self.assertEqual((toggled["unit"]["is_online"], toggled["unit"]["cn105_connected"]), (True, False))
        self.assertEqual(toggled["unit"]["power"], "OFF", "the last confirmed power is kept")
        self.assertEqual(toggled["unit"]["last_synced_at"], confirmed_at)
        toggle_log: CommandLog = CommandLog.objects.latest("id")
        self.assertEqual(toggle_log.summary, "Toggled power -> ON (applied, not confirmed: refresh before retrying)")
        self.assertFalse(toggle_log.success)

        updated = self.post(f"/api/units/{SLUG}/update", {"mode": "HEAT"})
        self.assertFalse(updated["ok"])
        self.assertIn("probably applied", updated["error"])
        self.assertEqual(updated["unit"]["mode"], "COOL")
        update_log: CommandLog = CommandLog.objects.latest("id")
        self.assertEqual(update_log.summary, "mode=HEAT (applied, not confirmed: refresh before retrying)")
        self.assertFalse(update_log.success)
        self.assertFalse(CommandLog.objects.filter(success=True).exists())
        # Two SET frames were sent, and the link was marked down, so 0x5A was re-sent before the second one.
        kinds: list[int] = [frame[1] for frame in self.frames]
        sets: list[int] = [i for i, kind in enumerate(kinds) if kind == 0x41]
        self.assertEqual(len(sets), 2)
        self.assertIn(0x5A, kinds[sets[0] + 1 : sets[1]])


class ReadBackDiffersEndToEndTests(AgentEndToEndTestBase):
    """The unit acknowledges a command (0x61) but its two read-backs still show the old settings: 202, link up."""

    mock_agent = False

    def install_fakes(self) -> None:
        """Give the agent a serial port whose unit acknowledges every SET and never applies it."""
        self.frames: list[bytes] = []
        serial_module: SimpleNamespace = SimpleNamespace(
            Serial=functools.partial(SetIgnoredSerial, self.frames),
            EIGHTBITS=8,
            PARITY_EVEN="E",
            STOPBITS_ONE=1,
        )
        self.swap_module("serial", serial_module)

    def test_commands_the_unit_never_shows_are_reported_as_not_confirmed(self) -> None:
        """The card keeps what the unit reports, the dashboard says why, and a refresh clears the error."""
        unit = self.refresh()
        self.assertEqual((unit["cn105_connected"], unit["power"], unit["mode"]), (True, "OFF", "COOL"))
        del self.frames[:]

        updated = self.post(f"/api/units/{SLUG}/update", {"mode": "HEAT"})
        self.assertFalse(updated["ok"])
        self.assertIn("applied but not confirmed", updated["error"])
        self.assertIn("mode COOL (requested HEAT)", updated["error"])
        self.assertEqual((updated["unit"]["cn105_connected"], updated["unit"]["mode"]), (True, "COOL"))
        update_log: CommandLog = CommandLog.objects.latest("id")
        self.assertEqual(update_log.summary, "mode=HEAT (applied, not confirmed: refresh before retrying)")
        self.assertFalse(update_log.success)
        # The SET and two settings read-backs; the link stayed up, so no handshake was needed.
        self.assertEqual([(frame[1], frame[5]) for frame in self.frames], [(0x41, 0x01), (0x42, 0x02), (0x42, 0x02)])

        toggled = self.post(f"/api/units/{SLUG}/toggle")
        self.assertFalse(toggled["ok"])
        self.assertIn("power OFF (requested ON)", toggled["error"])
        self.assertEqual(toggled["unit"]["power"], "OFF")
        toggle_log: CommandLog = CommandLog.objects.latest("id")
        self.assertEqual(toggle_log.summary, "Toggled power -> ON (applied, not confirmed: refresh before retrying)")
        self.assertFalse(CommandLog.objects.filter(success=True).exists())

        unit = self.refresh()
        self.assertEqual((unit["cn105_connected"], unit["last_error"]), (True, ""))

    def test_a_wide_vane_the_unit_does_not_report_is_read_once_and_logged_as_such(self) -> None:
        """A unit whose settings reply leaves the wide-vane byte at 0x00: one read-back, no refresh advice."""
        unit = self.refresh()
        self.assertEqual((unit["cn105_connected"], unit["wide_vane"]), (True, ""), "not reported, not the default")
        del self.frames[:]

        updated = self.post(f"/api/units/{SLUG}/update", {"wide_vane": "<<"})
        self.assertFalse(updated["ok"])
        self.assertIn("sent; this unit does not report its wide vane", updated["error"])
        self.assertNotIn("refresh", updated["error"])
        self.assertEqual((updated["unit"]["cn105_connected"], updated["unit"]["wide_vane"]), (True, ""))
        # The SET and one settings read-back: reading again cannot show a wide vane the unit does not report.
        self.assertEqual([(frame[1], frame[5]) for frame in self.frames], [(0x41, 0x01), (0x42, 0x02)])
        log: CommandLog = CommandLog.objects.latest("id")
        self.assertEqual(log.summary, "wide_vane=<< (sent; this unit does not report its wide vane)")


ROOM_AND_STATUS_NOTE: str = (
    "The indoor unit did not answer the agent's last room temperature (0x03) or compressor status (0x06) requests (or "
    "has not been asked for them since the agent started); the room temperature and compressor status shown are the "
    "last ones stored, or placeholders if the unit has never reported them (the CN105 link is up)"
)
# The note when the unit answers the compressor-status request but not the room-temperature one.
ROOM_NOTE: str = (
    "The indoor unit did not answer the agent's last room temperature (0x03) request (or has not been asked for it "
    "since the agent started); the room temperature shown is the last one stored, or a placeholder if the unit has "
    "never reported one (the CN105 link is up)"
)


class QuietReadingsEndToEndTests(AgentEndToEndTestBase):
    """Room-temperature and compressor-status requests the unit does not answer, and commands answered with 0xFF."""

    mock_agent = False

    def install_fakes(self) -> None:
        """Give the agent a unit that answers neither 0x03 nor 0x06 until a test says so, and acknowledges with 0x00."""
        self.frames: list[bytes] = []
        for name, value in (
            ("answer_room", False),
            ("answer_status", False),
            ("ack_code", 0x00),
            ("apply_sets", True),
            ("lose_settings", 0),
        ):
            self.enterContext(patch.object(QuietReadingsSerial, name, value))
        serial_module: SimpleNamespace = SimpleNamespace(
            Serial=functools.partial(QuietReadingsSerial, self.frames),
            EIGHTBITS=8,
            PARITY_EVEN="E",
            STOPBITS_ONE=1,
        )
        self.swap_module("serial", serial_module)

    def test_unanswered_readings_keep_the_stored_values_and_the_card_says_so(self) -> None:
        """Link up; the stored 19.5 C and running compressor stay; a command keeps the note, a refresh clears it."""
        ACUnit.objects.filter(pk=self.unit.pk).update(room_temp=19.5, operating=True)
        self.assertEqual(self.runtime.cn105.state.unanswered, ["room_temp", "operating"])
        self.assertEqual(self.runtime.cn105.state.room_temp, 24.0, "the agent never heard a room temperature")
        unit: Dict[str, Any] = self.refresh()
        self.assertEqual(
            (unit["is_online"], unit["cn105_connected"], unit["power"], unit["mode"]), (True, True, "OFF", "COOL")
        )
        self.assertEqual((unit["room_temp"], unit["operating"]), (19.5, True))
        self.assertEqual(unit["last_error"], ROOM_AND_STATUS_NOTE)

        out: io.StringIO = io.StringIO()
        call_command("poll_units", stdout=out)
        self.assertIn(f"ONLINE (CN105 link up; {ROOM_AND_STATUS_NOTE})", out.getvalue())

        updated: Dict[str, Any] = self.post(f"/api/units/{SLUG}/update", {"mode": "HEAT"})
        self.assertTrue(updated["ok"], updated)
        self.assertEqual(
            (updated["unit"]["mode"], updated["unit"]["room_temp"], updated["unit"]["last_error"]),
            ("HEAT", 19.5, ROOM_AND_STATUS_NOTE),
        )

        QuietReadingsSerial.answer_room = True
        QuietReadingsSerial.answer_status = True
        unit = self.refresh()
        self.assertEqual((unit["room_temp"], unit["operating"], unit["last_error"]), (20.5, True, ""))
        self.assertEqual(self.runtime.cn105.state.unanswered, [])

    def test_a_successful_ota_push_keeps_the_note_and_clears_any_other_error(self) -> None:
        """A note for one reading or two stays through an OTA push; any other stored error goes, link up or down."""
        unit: Dict[str, Any] = self.refresh()
        self.assertEqual((unit["cn105_connected"], unit["last_error"]), (True, ROOM_AND_STATUS_NOTE))

        result: Dict[str, Any] = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["unit"]["last_error"], ROOM_AND_STATUS_NOTE)
        self.assertEqual(ACUnit.objects.get(pk=self.unit.pk).last_error, ROOM_AND_STATUS_NOTE)
        self.assertTrue(CommandLog.objects.get(source="ota").success)

        # Any other text goes, as before, also one that names the indoor unit or says it did not answer: the agent's
        # reason for a command the unit acknowledged but did not apply, the link-down reason after a command whose
        # settings read-backs went unanswered, and an unreachable agent's error.
        QuietReadingsSerial.apply_sets = False
        self.assertFalse(self.post(f"/api/units/{SLUG}/update", {"mode": "HEAT"})["ok"])
        not_applied: str = ACUnit.objects.get(pk=self.unit.pk).last_error
        self.assertTrue(
            not_applied.startswith("CN105 command applied but not confirmed: the indoor unit acknowledged it (0x61)"),
            not_applied,
        )
        # Pushed right after that 202, while the link is up: the reason goes and the link stays up.
        self.assertTrue(ACUnit.objects.get(pk=self.unit.pk).cn105_connected)
        result = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["unit"]["cn105_connected"], result["unit"]["last_error"]), (True, ""))
        stored: ACUnit = ACUnit.objects.get(pk=self.unit.pk)
        self.assertEqual((stored.cn105_connected, stored.last_error), (True, ""))
        QuietReadingsSerial.lose_settings = 2
        self.assertFalse(self.post(f"/api/units/{SLUG}/update", {"mode": "DRY"})["ok"])
        read_backs_lost: str = ACUnit.objects.get(pk=self.unit.pk).last_error
        self.assertTrue(read_backs_lost.startswith("Pi reachable, but the CN105 link to the indoor unit is down: "))
        self.assertIn("did not answer the settings read-back (0x02)", read_backs_lost)
        for error in (not_applied, read_backs_lost, "Poll failed: Unreachable (timed out)"):
            with self.subTest(error=error):
                ACUnit.objects.filter(pk=self.unit.pk).update(last_error=error)
                result = self.post(f"/api/units/{SLUG}/ota-update")
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["unit"]["last_error"], "")
                self.assertEqual(ACUnit.objects.get(pk=self.unit.pk).last_error, "")

        # A unit that answers the compressor status but not the room temperature: its one-reading note stays too.
        QuietReadingsSerial.apply_sets = True
        QuietReadingsSerial.answer_status = True
        unit = self.refresh()
        self.assertEqual((unit["cn105_connected"], unit["last_error"]), (True, ROOM_NOTE))
        result = self.post(f"/api/units/{SLUG}/ota-update")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["unit"]["last_error"], ROOM_NOTE)
        self.assertEqual(ACUnit.objects.get(pk=self.unit.pk).last_error, ROOM_NOTE)

    def test_an_error_code_is_judged_by_the_read_back(self) -> None:
        """0xFF and the unit applies the change: success. 0xFF and it does not: HTTP 502 with the agent's reason."""
        self.assertTrue(self.refresh()["cn105_connected"])
        QuietReadingsSerial.ack_code = 0xFF
        updated: Dict[str, Any] = self.post(f"/api/units/{SLUG}/update", {"mode": "HEAT"})
        self.assertTrue(updated["ok"], updated)
        self.assertEqual(updated["unit"]["mode"], "HEAT")

        QuietReadingsSerial.apply_sets = False
        updated = self.post(f"/api/units/{SLUG}/update", {"mode": "DRY"})
        self.assertFalse(updated["ok"])
        self.assertIn(
            "answered HTTP 502: CN105 command answered with an error: the indoor unit answered it with "
            "response code 0xFF (error), and after 2 settings read-backs (0x02)",
            updated["error"],
        )
        self.assertIn("still reports mode HEAT (requested DRY)", updated["error"])
        self.assertEqual((updated["unit"]["mode"], updated["unit"]["cn105_connected"]), ("HEAT", True))
        log: CommandLog = CommandLog.objects.latest("id")
        self.assertFalse(log.success)
        self.assertTrue(log.summary.startswith("mode=DRY (FAILED: Command failed: agent at 127.0.0.1:"))


class StartUpWithoutSettingsEndToEndTests(AgentEndToEndTestBase):
    """The unit misses the start-up settings request, so the room and compressor-status requests are never sent."""

    mock_agent = False

    def install_fakes(self) -> None:
        """Give the agent a unit that leaves its first settings request unanswered and answers everything else."""
        self.frames: list[bytes] = []
        for name, value in (
            ("answer_room", True),
            ("answer_status", True),
            ("ack_code", 0x00),
            ("apply_sets", True),
            ("lose_settings", 1),
        ):
            self.enterContext(patch.object(QuietReadingsSerial, name, value))
        serial_module: SimpleNamespace = SimpleNamespace(
            Serial=functools.partial(QuietReadingsSerial, self.frames),
            EIGHTBITS=8,
            PARITY_EVEN="E",
            STOPBITS_ONE=1,
        )
        self.swap_module("serial", serial_module)

    def test_a_command_then_the_card_never_shows_the_agent_s_placeholders(self) -> None:
        """A command succeeds; the card keeps the stored 19.5 C and running compressor and names both readings."""
        ACUnit.objects.filter(pk=self.unit.pk).update(room_temp=19.5, operating=True)
        state: Any = self.runtime.cn105.state
        self.assertEqual((state.connected, state.unanswered), (False, ["room_temp", "operating"]))
        # Start-up sent CONNECT and the settings request, which went unanswered, and nothing else.
        self.assertEqual([(frame[1], frame[5]) for frame in self.frames], [(0x5A, 0xCA), (0x42, 0x02)])

        updated: Dict[str, Any] = self.post(f"/api/units/{SLUG}/update", {"mode": "HEAT"})
        self.assertTrue(updated["ok"], updated)
        self.assertEqual((state.connected, state.room_temp, state.operating), (True, 24.0, False))
        unit: Dict[str, Any] = updated["unit"]
        self.assertEqual(
            (unit["cn105_connected"], unit["mode"], unit["room_temp"], unit["operating"], unit["last_error"]),
            (True, "HEAT", 19.5, True, ROOM_AND_STATUS_NOTE),
        )
        self.assertTrue(CommandLog.objects.latest("id").success)
        # The card reloaded from the database, without asking the agent, says the same.
        overview: Dict[str, Any] = self.client.get("/api/overview").json()
        unit = next(u for u in overview["units"] if u["slug"] == SLUG)
        self.assertEqual((unit["room_temp"], unit["operating"], unit["last_error"]), (19.5, True, ROOM_AND_STATUS_NOTE))

        unit = self.refresh()
        self.assertEqual((unit["room_temp"], unit["operating"], unit["last_error"]), (20.5, True, ""))
        self.assertEqual(state.unanswered, [])
