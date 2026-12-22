"""Link-state tests for `MitsubishiCN105` against an in-memory fake UART and indoor unit.

No pyserial, GPIO or real device is needed: a fake `serial` module is placed in `sys.modules`
for each test, and its port object answers like an indoor unit. The unit's replies are real
captured frames (MitsubishiCN105ESPHome/MitsubishiCN105ESPHome at commit `b24e428`,
`tests/unit/test_real_frames.cpp` and `test_frame_parser.cpp`) or frames built with the test module's
own SwiCago checksum. The fake unit ignores any frame whose checksum is wrong, as a real unit is
expected to.

Run with `python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any, Callable, Optional
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent import cn105 as cn105_module  # noqa: E402
from ac_control.rpi_agent import gpio_controller, ota  # noqa: E402
from ac_control.rpi_agent.cn105 import (  # noqa: E402
    ACState,
    CN105CommandRejectedError,
    CN105LinkError,
    CN105UnconfirmedError,
    MitsubishiCN105,
    parse_info_response,
)
from ac_control.rpi_agent.server import AgentRuntime, create_server  # noqa: E402


def reference_checksum(frame_without_checksum: bytes) -> int:
    """Return the CN105 checksum as SwiCago `checkSum()` computes it (independent of the code under test).

    Args:
        frame_without_checksum: Every frame byte before the checksum, including the `0xFC` start byte.

    Returns:
        The checksum byte.

    """
    return (0xFC - sum(frame_without_checksum)) & 0xFF


def reference_frame(packet_type: int, payload: bytes) -> bytes:
    """Build a frame with the reference checksum (used only for the fake unit's replies).

    Args:
        packet_type: CN105 packet type byte.
        payload: Payload bytes.

    Returns:
        The complete frame.

    """
    body: bytes = bytes([0xFC, packet_type, 0x01, 0x30, len(payload)]) + payload
    return body + bytes([reference_checksum(body)])


# SwiCago HeatPump.h CONNECT[] and SwiCago createInfoPacket() output (see test_cn105_reference_frames.py).
CONNECT_FRAME: bytes = bytes.fromhex("fc5a013002ca01a8")
INFO_02: bytes = bytes.fromhex("fc42013010" + "02" + "00" * 15 + "7b")
INFO_03: bytes = bytes.fromhex("fc42013010" + "03" + "00" * 15 + "7a")
INFO_06: bytes = bytes.fromhex("fc42013010" + "06" + "00" * 15 + "77")
# MitsubishiCN105ESPHome test_frame_parser.cpp "Real frame: CONNECT response (ACK)".
CONNECT_ACK: bytes = bytes.fromhex("fc7a0130010054")
# MitsubishiCN105ESPHome test_real_frames.cpp RoomTemp_23C and StatusIdle.
ROOM_TEMP_23: bytes = bytes.fromhex("fc62013010" + "0300000d0000ae000000" + "000000000000" + "9f")
STATUS_IDLE: bytes = bytes.fromhex("fc62013010" + "06" + "00" * 15 + "57")
# SET frames as SwiCago createPacket() lays them out: flags 0x01, power OFF / ON.
SET_POWER_OFF: bytes = bytes.fromhex("fc41013010" + "010100" + "00" + "00" * 12 + "7c")
SET_POWER_ON: bytes = bytes.fromhex("fc41013010" + "010100" + "01" + "00" * 12 + "7b")
# Flags 0x03 (power + mode), power OFF, mode COOL (0x03).
SET_POWER_OFF_MODE_COOL: bytes = bytes.fromhex("fc41013010" + "0103000003" + "00" * 11 + "77")
# Flags 0x02 (mode), mode COOL (0x03).
SET_MODE_COOL: bytes = bytes.fromhex("fc41013010" + "0102000003" + "00" * 11 + "78")


class FakeIndoorUnit:
    """Answers CN105 requests like an indoor unit, keeping its own settings."""

    def __init__(self) -> None:
        """Start powered ON in HEAT at 21.5 C, answering every request correctly."""
        self.power: int = 0x01
        self.mode: int = 0x01
        # Enhanced setpoint byte (byte 11) and legacy byte (byte 5) for 21.5 C, as in the real capture.
        self.setpoint: int = 0xAB
        self.legacy_setpoint: int = 0x1A
        self.silent: bool = False
        self.ack_sets: bool = True
        self.apply_sets: bool = True
        self.corrupt_checksum: bool = False
        self.garbage_prefix: bytes = b""
        self.drop_info_requests: int = 0
        self.rejected_frames: int = 0
        # Request packet type -> frames sent instead of the proper reply (one per request), e.g. a late
        # reply to an earlier request. The request itself is then not processed.
        self.replace_reply: dict[int, list[bytes]] = {}
        # Drop both 0x02 read-backs that follow an applied SET (one lost read-back is read again).
        self.drop_read_back: bool = False
        # muart 0x61 response code: 0x00 OK, 0xFF error (the SET is then not applied).
        self.set_response_code: int = 0x00

    def settings_frame(self) -> bytes:
        """Return the unit's `0x62`/`0x02` settings reply, laid out like the real capture.

        Returns:
            The frame.

        """
        payload: bytearray = bytearray(16)
        payload[0] = 0x02
        payload[3] = self.power
        payload[4] = self.mode
        payload[5] = self.legacy_setpoint
        payload[10] = 0x03
        payload[11] = self.setpoint
        return reference_frame(0x62, bytes(payload))

    def respond(self, frame: bytes) -> bytes:
        """Return the bytes the unit sends back after receiving `frame`.

        Args:
            frame: The frame written by the controller.

        Returns:
            Reply bytes (possibly empty).

        """
        if self.silent:
            return b""
        if len(frame) < 6 or frame[-1] != reference_checksum(frame[:-1]):
            self.rejected_frames += 1
            return b""
        reply: bytes = b""
        if self.replace_reply.get(frame[1]):
            reply = self.replace_reply[frame[1]].pop(0)
        elif frame[1] == 0x5A:
            reply = CONNECT_ACK
        elif frame[1] == 0x42:
            if self.drop_info_requests > 0:
                self.drop_info_requests -= 1
                return b""
            reply = {0x02: self.settings_frame(), 0x03: ROOM_TEMP_23, 0x06: STATUS_IDLE}.get(frame[5], b"")
        elif frame[1] == 0x41:
            if not self.ack_sets:
                return b""
            if self.set_response_code == 0x00:
                self._apply(frame[5:-1])
                if self.drop_read_back:
                    self.drop_info_requests += 2
            # muart 0x61 Set Response: payload byte 0 is 0x00 for OK and 0xFF for an error.
            reply = reference_frame(0x61, bytes([self.set_response_code]) + bytes(15))
        if reply and self.corrupt_checksum:
            reply = reply[:-1] + bytes([reply[-1] ^ 0xFF])
        return self.garbage_prefix + reply

    def _apply(self, payload: bytes) -> None:
        """Apply the fields flagged in a SET payload.

        Args:
            payload: The 16-byte SET payload.

        """
        if not self.apply_sets:
            return
        if payload[1] & 0x01:
            self.power = payload[3]
        if payload[1] & 0x02:
            self.mode = payload[4]
        if payload[1] & 0x04 and payload[14]:
            self.setpoint = payload[14]


class FakeClock:
    """Stand-in for the `time` module inside `cn105.py`: a monotonic clock that advances only when told to.

    `sleep()` advances the clock instead of waiting, so the controller's pacing (frames at least 1 s apart,
    2 s after opening the port) costs no real time in these tests.
    """

    def __init__(self, start: float) -> None:
        """Start the clock at a given time.

        Args:
            start: Initial time in seconds.

        """
        self.now: float = start

    def monotonic(self) -> float:
        """Return the current fake time.

        Returns:
            Seconds.

        """
        return self.now

    def time(self) -> float:
        """Return the real wall-clock time (used only for `last_updated`).

        Returns:
            Seconds since the epoch.

        """
        return time.time()

    def sleep(self, seconds: float) -> None:
        """Advance the clock instead of sleeping.

        Args:
            seconds: Requested sleep.

        """
        self.now += seconds


class FakeSerialPort:
    """In-memory stand-in for `serial.Serial` wired to a `FakeIndoorUnit`."""

    def __init__(self, unit: FakeIndoorUnit) -> None:
        """Wire the port to a fake indoor unit.

        Args:
            unit: The unit that answers the frames written to this port.

        """
        self.unit: FakeIndoorUnit = unit
        self.written: list[bytes] = []
        self.rx: bytearray = bytearray()
        self.closed: bool = False
        self.fail_writes: bool = False
        # When set, every read returns one noise byte after `trickle_interval` seconds on this clock,
        # like a floating line that never stays quiet for a whole read timeout.
        self.trickle_clock: Optional[FakeClock] = None
        self.trickle_interval: float = 0.9
        self.reads: int = 0

    def reset_input_buffer(self) -> None:
        """Discard unread reply bytes."""
        self.rx.clear()

    def write(self, data: bytes) -> int:
        """Record a written frame and queue the unit's reply.

        Args:
            data: Frame bytes.

        Returns:
            Number of bytes written.

        Raises:
            OSError: If `fail_writes` is set.

        """
        if self.fail_writes:
            raise OSError("simulated UART failure")
        self.written.append(bytes(data))
        self.rx.extend(self.unit.respond(bytes(data)))
        return len(data)

    def flush(self) -> None:
        """Do nothing; writes complete immediately."""

    def read(self, size: int = 1) -> bytes:
        """Return up to `size` queued bytes; an empty buffer behaves like a read timeout.

        Args:
            size: Maximum number of bytes.

        Returns:
            The bytes read.

        """
        self.reads += 1
        if self.trickle_clock is not None:
            self.trickle_clock.now += self.trickle_interval
            return b"\x00"
        chunk: bytes = bytes(self.rx[:size])
        del self.rx[:size]
        return chunk

    def close(self) -> None:
        """Mark the port closed."""
        self.closed = True


def fake_serial_module(opener: Callable[..., Any]) -> types.SimpleNamespace:
    """Build a stand-in `serial` module whose `Serial` calls `opener`.

    Args:
        opener: Callable receiving the `serial.Serial` keyword arguments.

    Returns:
        An object exposing the pyserial names the controller uses.

    """
    return types.SimpleNamespace(EIGHTBITS=8, PARITY_EVEN="E", STOPBITS_ONE=1, Serial=opener)


class CN105LinkTestCase(unittest.TestCase):
    """Shared fixture: a fake unit, its port, and a hardware-mode controller."""

    def setUp(self) -> None:
        """Install the fake `serial` module and create the controller; real self-restarts are recorded instead."""
        self.restarts: int = 0
        # A hardware-mode agent started here must never exit or re-execute the test runner.
        self.enterContext(patch.object(ota, "_restart_process", self._record_restart, create=True))
        # The controller's pacing waits advance this clock instead of sleeping.
        self.clock: FakeClock = FakeClock(1000.0)
        self.enterContext(patch.object(cn105_module, "time", self.clock))
        self.unit: FakeIndoorUnit = FakeIndoorUnit()
        self.port: FakeSerialPort = FakeSerialPort(self.unit)
        self.open_kwargs: list[dict[str, Any]] = []
        self.open_error: Optional[Exception] = None
        self.enterContext(patch.dict(sys.modules, {"serial": fake_serial_module(self._open)}))
        self.pulses: int = 0
        self.notified: list[str] = []
        self.cn105: MitsubishiCN105 = MitsubishiCN105(
            serial_port="/dev/fake-cn105",
            mock=False,
            on_state_change=self._on_state,
            on_serial_activity=self._on_activity,
        )

    def _open(self, **kwargs: Any) -> FakeSerialPort:
        """Open the fake port, or raise `open_error` if set.

        Args:
            **kwargs: The `serial.Serial` keyword arguments.

        Returns:
            The fake port.

        Raises:
            Exception: `open_error`, when set.

        """
        self.open_kwargs.append(kwargs)
        if self.open_error is not None:
            raise self.open_error
        return self.port

    def _on_state(self, state: ACState) -> None:
        """Record each state notification.

        Args:
            state: The notified state.

        """
        self.notified.append(state.power)

    def _on_activity(self) -> None:
        """Count LED activity pulses."""
        self.pulses += 1

    def _record_restart(self) -> None:
        """Count an agent self-restart instead of performing it."""
        self.restarts += 1

    def take_written(self) -> list[bytes]:
        """Return and clear the frames written so far.

        Returns:
            The written frames.

        """
        frames: list[bytes] = list(self.port.written)
        self.port.written.clear()
        return frames


class HandshakeTests(CN105LinkTestCase):
    """`connected` is true only after a valid `0x7A` reply."""

    def test_handshake_and_initial_poll(self) -> None:
        """A valid 0x7A connects; the unit's real settings replace the OFF default at once."""
        self.assertTrue(self.cn105.connect())
        self.assertEqual(self.open_kwargs[0]["baudrate"], 2400)
        self.assertEqual(self.open_kwargs[0]["parity"], "E")
        self.assertEqual(self.open_kwargs[0]["timeout"], 1.0)
        self.assertEqual(self.take_written(), [CONNECT_FRAME, INFO_02, INFO_03, INFO_06])
        state: ACState = self.cn105.state
        self.assertTrue(state.connected)
        self.assertFalse(state.mock_mode)
        self.assertEqual(state.link_error, "")
        self.assertEqual((state.power, state.mode, state.target_temp, state.room_temp), ("ON", "HEAT", 21.5, 23.0))
        self.assertFalse(state.operating)
        self.assertEqual(self.unit.rejected_frames, 0)
        self.assertEqual(self.notified[-1], "ON")

    def test_no_reply_leaves_link_down(self) -> None:
        """A silent unit is never reported as connected, and no further requests are sent."""
        self.unit.silent = True
        self.assertFalse(self.cn105.connect())
        self.assertEqual(self.take_written(), [CONNECT_FRAME])
        self.assertFalse(self.cn105.state.connected)
        self.assertFalse(self.cn105.mock)
        self.assertIn("0x7A", self.cn105.state.link_error)

    def test_bad_checksum_reply_is_rejected(self) -> None:
        """A 0x7A reply with a corrupted checksum does not count as a handshake."""
        self.unit.corrupt_checksum = True
        self.assertFalse(self.cn105.connect())
        self.assertFalse(self.cn105.state.connected)

    def test_garbage_before_start_byte_is_skipped(self) -> None:
        """Noise bytes before 0xFC are discarded and the reply is still read."""
        self.unit.garbage_prefix = b"\x00\xff\x42"
        self.assertTrue(self.cn105.connect())
        self.assertEqual(self.cn105.state.target_temp, 21.5)
        self.assertEqual(self.cn105.state.room_temp, 23.0)

    def test_led_pulses_on_every_uart_transaction(self) -> None:
        """Handshake, poll and command frames each pulse the activity LED once."""
        self.cn105.connect()
        self.cn105.poll_status()
        self.cn105.apply_settings(power="OFF")
        self.assertEqual(self.pulses, len(self.port.written))
        self.assertEqual(self.pulses, 4 + 3 + 2)


class SerialSpeedTests(CN105LinkTestCase):
    """The serial speed is 2400 or 9600 baud, chosen at start; anything else is refused before a port is opened."""

    def test_the_port_is_opened_at_the_speed_asked_for(self) -> None:
        """9600: the same 8E1 framing, read timeout and frames; only the speed differs, and nothing ever changes it."""
        fast: MitsubishiCN105 = MitsubishiCN105(serial_port="/dev/fake-cn105", baudrate=9600)
        self.assertTrue(fast.connect())
        fast.poll_status()
        fast.apply_settings(mode="COOL")
        self.assertEqual(
            self.open_kwargs,
            [
                {
                    "port": "/dev/fake-cn105",
                    "baudrate": 9600,
                    "bytesize": 8,
                    "parity": "E",
                    "stopbits": 1,
                    "timeout": 1.0,
                }
            ],
        )
        self.assertEqual(
            self.take_written(),
            [CONNECT_FRAME, INFO_02, INFO_03, INFO_06, INFO_02, INFO_03, INFO_06, SET_MODE_COOL, INFO_02],
        )
        self.assertEqual(fast.baudrate, 9600)

    def test_the_default_is_2400(self) -> None:
        """A controller created without a speed opens the port at 2400 baud."""
        self.assertTrue(self.cn105.connect())
        self.assertEqual([kwargs["baudrate"] for kwargs in self.open_kwargs], [2400])

    def test_other_speeds_are_refused(self) -> None:
        """4800, 115200, 0, True, 2400.0 and the text '9600' raise ValueError naming both speeds; no port is opened."""
        for bad in (4800, 115200, 0, True, "9600", 2400.0, 9600.0, 2400.5):
            with self.subTest(baudrate=repr(bad)):
                speed: Any = bad
                with self.assertRaises(ValueError) as ctx:
                    MitsubishiCN105(serial_port="/dev/fake-cn105", baudrate=speed)
                self.assertIn("use one of 2400, 9600 baud", str(ctx.exception))
        self.assertEqual(self.open_kwargs, [])

    def test_the_runtime_passes_the_speed_on_and_health_reports_it(self) -> None:
        """`AgentRuntime(baudrate=9600)` opens the port at 9600; the health reply's `baudrate` says so."""
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(sys.modules, {"gpiozero": None}):
            server, runtime = create_server(
                host="127.0.0.1",
                port=0,
                serial_port="/dev/fake-cn105",
                mock=False,
                ota_target_dir=Path(tmp_dir),
                baudrate=9600,
            )
            thread: threading.Thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/api/health", timeout=5) as resp:  # nosec B310
                    health: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            finally:
                server.shutdown()
                server.server_close()
        self.assertEqual((health["baudrate"], health["connected"]), (9600, True))
        self.assertEqual([kwargs["baudrate"] for kwargs in self.open_kwargs], [9600])
        self.assertEqual(runtime.cn105.baudrate, 9600)
        with self.assertRaises(ValueError):
            AgentRuntime(serial_port="/dev/fake-cn105", mock=True, baudrate=4800)


class PollTests(CN105LinkTestCase):
    """Polls stop at the first unanswered request and re-handshake when needed."""

    def test_unit_goes_silent_after_connect(self) -> None:
        """A silent unit stops the poll after one request; the next poll re-handshakes first."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.unit.silent = True
        state: ACState = self.cn105.poll_status()
        self.assertEqual(self.take_written(), [INFO_02])
        self.assertFalse(state.connected)
        self.assertIn("0x02", state.link_error)

        self.unit.silent = False
        state = self.cn105.poll_status()
        self.assertEqual(self.take_written(), [CONNECT_FRAME, INFO_02, INFO_03, INFO_06])
        self.assertTrue(state.connected)

    def test_stale_link_rehandshakes_after_ten_seconds(self) -> None:
        """No valid frame for more than 10 s makes the next poll send 0x5A first."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.cn105.poll_status()
        self.assertEqual(self.take_written(), [INFO_02, INFO_03, INFO_06])
        assert self.cn105._last_rx is not None
        self.cn105._last_rx -= 11.0
        self.cn105.poll_status()
        self.assertEqual(self.take_written(), [CONNECT_FRAME, INFO_02, INFO_03, INFO_06])

    def test_temp_mode_detected_from_settings_reply(self) -> None:
        """Byte 11 with 0x80 selects the enhanced byte; without it the next SET uses the legacy byte."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.cn105.apply_settings(target_temp=22.5)
        set_frame: bytes = self.take_written()[0]
        self.assertEqual((set_frame[5 + 5], set_frame[5 + 14]), (0x00, 0xAD))

        self.unit.setpoint = 0x00
        self.unit.legacy_setpoint = 0x19
        self.unit.apply_sets = False
        self.cn105.poll_status()
        self.assertEqual(self.cn105.state.target_temp, 22.5)
        self.take_written()
        # This unit ignores the SET, so the two read-backs never show 21.0 C: applied but not confirmed.
        with self.assertRaises(CN105UnconfirmedError):
            self.cn105.apply_settings(target_temp=21.0)
        set_frame = self.take_written()[0]
        self.assertEqual((set_frame[5 + 5], set_frame[5 + 14]), (0x0A, 0x00))
        self.assertEqual(set_frame[-1], reference_checksum(set_frame[:-1]))

    def test_setpoint_step_follows_the_last_settings_reply(self) -> None:
        """1.0 only while the unit answers in the one-byte form without the half-degree bit; 0.5 before any reply."""
        self.assertEqual(self.cn105.state.to_dict()["target_temp_step"], 0.5)
        self.assertTrue(self.cn105.connect())
        # (data byte 11, data byte 5) -> (setpoint, step); the fake unit starts with 0xAB and 0x1A.
        for setpoint, legacy, shown in (
            (0xAB, 0x1A, (21.5, 0.5)),
            (0x00, 0x09, (22.0, 1.0)),
            (0x00, 0x19, (22.5, 0.5)),
            (0x00, 0x00, (31.0, 1.0)),
            (0xAC, 0x09, (22.0, 0.5)),
        ):
            with self.subTest(setpoint=setpoint, legacy=legacy):
                self.unit.setpoint, self.unit.legacy_setpoint = setpoint, legacy
                state: dict[str, Any] = self.cn105.poll_status().to_dict()
                self.assertEqual((state["target_temp"], state["target_temp_step"]), shown)

        simulator: MitsubishiCN105 = MitsubishiCN105(mock=True)
        simulator.connect()
        simulator.apply_settings(target_temp=22.0)
        self.assertEqual(simulator.poll_status().to_dict()["target_temp_step"], 0.5)

    def test_serial_io_error_marks_link_down_and_reopens(self) -> None:
        """A failing write drops the port; the next request re-opens it and re-handshakes."""
        self.assertTrue(self.cn105.connect())
        self.port.fail_writes = True
        self.assertFalse(self.cn105.poll_status().connected)
        self.assertTrue(self.port.closed)
        self.port.fail_writes = False
        self.port.closed = False
        self.take_written()
        self.assertTrue(self.cn105.poll_status().connected)
        self.assertEqual(len(self.open_kwargs), 2)
        self.assertEqual(self.take_written()[0], CONNECT_FRAME)


class CommandTests(CN105LinkTestCase):
    """Commands change the cache only after a `0x61` acknowledgement and a read-back."""

    def test_acknowledged_command_is_read_back(self) -> None:
        """SET is followed by a 0x02 read; the cache holds what the unit reports."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        state: ACState = self.cn105.apply_settings(power="OFF")
        self.assertEqual(self.take_written(), [SET_POWER_OFF, INFO_02])
        self.assertEqual(state.power, "OFF")
        self.assertTrue(state.connected)
        self.assertEqual(self.notified[-1], "OFF")

    def test_cache_comes_from_read_back_not_from_request(self) -> None:
        """A unit that acknowledges but keeps its old settings is reported as it is, and the command as unconfirmed.

        Until the pacing change this call returned the old settings as a success after one read-back. Now the
        settings are read twice and, as they never show the request, the command is applied but not confirmed.
        """
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.unit.apply_sets = False
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(power="OFF", target_temp=25.0)
        self.assertEqual(ctx.exception.requested, {"power": "OFF", "target_temp": 25.0})
        self.assertEqual(self.take_written()[1:], [INFO_02, INFO_02])
        state: ACState = self.cn105.state
        self.assertEqual((state.power, state.target_temp), ("ON", 21.5))
        self.assertTrue(state.connected)

    def test_unacknowledged_command_raises_and_keeps_cache(self) -> None:
        """No 0x61 reply: error raised, cache untouched, link down, next request re-handshakes."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.unit.ack_sets = False
        with self.assertRaises(CN105LinkError):
            self.cn105.apply_settings(power="OFF", mode="COOL")
        self.assertEqual(self.take_written(), [SET_POWER_OFF_MODE_COOL])
        state: ACState = self.cn105.state
        self.assertEqual((state.power, state.mode), ("ON", "HEAT"))
        self.assertFalse(state.connected)
        self.assertIn("0x61", state.link_error)

        self.unit.ack_sets = True
        self.cn105.poll_status()
        self.assertEqual(self.take_written()[0], CONNECT_FRAME)

    def test_invalid_value_sends_nothing(self) -> None:
        """Validation happens before any UART traffic."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        not_a_string: Any = 1
        with self.assertRaises(ValueError):
            self.cn105.apply_settings(power=not_a_string)
        self.assertEqual(self.take_written(), [])


class SerialUnavailableTests(CN105LinkTestCase):
    """A UART that cannot be opened never turns the agent into the simulator."""

    def test_unopenable_port_stays_in_hardware_mode_and_retries(self) -> None:
        """Commands are refused, the cache is untouched, and the port is retried lazily."""
        self.open_error = OSError("[Errno 2] No such file or directory: '/dev/fake-cn105'")
        self.assertFalse(self.cn105.connect())
        state: ACState = self.cn105.state
        self.assertFalse(self.cn105.mock)
        self.assertFalse(state.mock_mode)
        self.assertFalse(state.connected)
        self.assertIn("/dev/fake-cn105", state.link_error)

        before: tuple[str, float, float] = (state.power, state.target_temp, state.room_temp)
        with self.assertRaises(CN105LinkError):
            self.cn105.apply_settings(power="ON", target_temp=30.0)
        with self.assertRaises(CN105LinkError):
            self.cn105.toggle_power()
        polled: ACState = self.cn105.poll_status()
        self.assertEqual((polled.power, polled.target_temp, polled.room_temp), before)
        self.assertFalse(polled.connected)
        self.assertEqual(len(self.open_kwargs), 4)

        self.open_error = None
        self.assertTrue(self.cn105.poll_status().connected)
        self.assertEqual(self.take_written(), [CONNECT_FRAME, INFO_02, INFO_03, INFO_06])
        self.assertEqual(self.cn105.state.link_error, "")

    def test_missing_pyserial_is_reported(self) -> None:
        """Without pyserial the controller reports the import error instead of simulating."""
        with patch.dict(sys.modules, {"serial": None}):
            self.assertFalse(self.cn105.connect())
        self.assertFalse(self.cn105.mock)
        self.assertIn("Cannot open CN105 UART", self.cn105.state.link_error)


class ToggleTests(CN105LinkTestCase):
    """`/api/toggle` toggles from the unit's current power, not from a stale cache."""

    def test_toggle_reads_unit_power_first(self) -> None:
        """After an IR-remote OFF the cache still says ON; the toggle must send ON."""
        self.assertTrue(self.cn105.connect())
        self.assertEqual(self.cn105.state.power, "ON")
        self.unit.power = 0x00
        self.take_written()
        state: ACState = self.cn105.toggle_power()
        self.assertEqual(self.take_written(), [INFO_02, SET_POWER_ON, INFO_02])
        self.assertEqual(state.power, "ON")
        self.assertEqual(self.unit.power, 0x01)

    def test_toggle_falls_back_to_cache_when_read_is_unanswered(self) -> None:
        """If the 0x02 read gets no reply, the cached power decides and the link is re-established."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.unit.drop_info_requests = 1
        state: ACState = self.cn105.toggle_power()
        self.assertEqual(self.take_written(), [INFO_02, CONNECT_FRAME, SET_POWER_OFF, INFO_02])
        self.assertEqual(state.power, "OFF")
        self.assertTrue(state.connected)

    def test_mock_toggle_uses_cache(self) -> None:
        """Mock mode keeps the simulator behaviour and never touches the UART."""
        sim: MitsubishiCN105 = MitsubishiCN105(mock=True, on_serial_activity=self._on_activity)
        sim.connect()
        self.assertEqual(sim.toggle_power().power, "ON")
        self.assertEqual(sim.toggle_power().power, "OFF")
        self.assertEqual(self.open_kwargs, [])
        self.assertEqual(self.pulses, 0)


class ReplyMatchingTests(CN105LinkTestCase):
    """A valid frame of the wrong type or subtype (e.g. a late reply) never counts as the answer."""

    # A valid 0x61 frame whose first payload byte happens to equal the 0x02 info subtype.
    SET_RESP_LOOKING_LIKE_02: bytes = reference_frame(0x61, bytes([0x02]) + bytes(15))

    def test_wrong_frame_does_not_complete_the_handshake(self) -> None:
        """A 0x62 frame in reply to 0x5A leaves the link down."""
        self.unit.replace_reply[0x5A] = [ROOM_TEMP_23]
        self.assertFalse(self.cn105.connect())
        self.assertEqual(self.take_written(), [CONNECT_FRAME])
        self.assertFalse(self.cn105.state.connected)
        self.assertIn("0x7A", self.cn105.state.link_error)

    def test_wrong_frame_does_not_acknowledge_a_command(self) -> None:
        """A 0x62 or 0x7A frame in reply to SET is not an acknowledgement: error, cache kept, link down."""
        for wrong in (ROOM_TEMP_23, CONNECT_ACK):
            with self.subTest(reply=wrong.hex()):
                self.assertTrue(self.cn105.connect())
                self.take_written()
                self.unit.replace_reply[0x41] = [wrong]
                with self.assertRaises(CN105LinkError) as ctx:
                    self.cn105.apply_settings(power="OFF")
                self.assertNotIsInstance(ctx.exception, CN105UnconfirmedError)
                self.assertEqual(self.take_written(), [SET_POWER_OFF])
                self.assertEqual(self.cn105.state.power, "ON")
                self.assertFalse(self.cn105.state.connected)
                self.assertIn("0x61", self.cn105.state.link_error)

    def test_info_reply_must_match_type_and_subtype(self) -> None:
        """A 0x62/0x03 frame, or a 0x61 frame, in reply to the 0x02 request stops the poll and drops the link."""
        self.assertFalse(parse_info_response(self.SET_RESP_LOOKING_LIKE_02, ACState()))
        for wrong in (ROOM_TEMP_23, self.SET_RESP_LOOKING_LIKE_02):
            with self.subTest(reply=wrong.hex()):
                self.assertTrue(self.cn105.connect())
                self.take_written()
                self.unit.replace_reply[0x42] = [wrong]
                state: ACState = self.cn105.poll_status()
                self.assertEqual(self.take_written(), [INFO_02])
                self.assertFalse(state.connected)
                self.assertIn("0x02", state.link_error)

    def test_toggle_falls_back_to_cache_when_the_read_gets_a_wrong_frame(self) -> None:
        """A wrong-subtype reply to the toggle's 0x02 read is not the unit's power: the cache decides."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.unit.replace_reply[0x42] = [ROOM_TEMP_23]
        state: ACState = self.cn105.toggle_power()
        self.assertEqual(self.take_written(), [INFO_02, CONNECT_FRAME, SET_POWER_OFF, INFO_02])
        self.assertEqual(state.power, "OFF")
        self.assertTrue(state.connected)


class UnconfirmedAndRejectedCommandTests(CN105LinkTestCase):
    """An acknowledged command without a read-back is applied but unconfirmed; a 0xFF code is a rejection."""

    def test_acknowledged_command_without_read_back_is_unconfirmed(self) -> None:
        """Neither read-back is answered: the cache keeps the last settings, the link goes down, a refresh shows it."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.unit.drop_read_back = True
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(power="off", target_temp=25)
        self.assertEqual(ctx.exception.requested, {"power": "OFF", "target_temp": 25.0})
        self.assertEqual((ctx.exception.unconfirmed, ctx.exception.unreported), (("power", "target_temp"), ()))
        self.assertIn("refresh", str(ctx.exception))
        self.assertEqual(self.take_written()[1:], [INFO_02, INFO_02])
        self.assertEqual(self.unit.power, 0x00)
        state: ACState = self.cn105.state
        self.assertEqual((state.power, state.target_temp), ("ON", 21.5))
        self.assertFalse(state.connected)
        self.assertIn("acknowledged", state.link_error)

        self.unit.drop_read_back = False
        state = self.cn105.poll_status()
        self.assertEqual(self.take_written(), [CONNECT_FRAME, INFO_02, INFO_03, INFO_06])
        self.assertEqual((state.power, state.target_temp, state.connected), ("OFF", 25.0, True))

    def test_unconfirmed_toggle_reports_the_power_it_sent(self) -> None:
        """A toggle whose read-backs are lost names the power it sent, so the caller can refresh instead of retrying."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.unit.drop_read_back = True
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.toggle_power()
        self.assertEqual(self.take_written(), [INFO_02, SET_POWER_OFF, INFO_02, INFO_02])
        self.assertEqual(ctx.exception.requested, {"power": "OFF"})
        self.assertEqual(self.unit.power, 0x00)
        self.assertEqual(self.cn105.state.power, "ON")
        self.assertFalse(self.cn105.state.connected)

    def test_error_response_code_is_judged_by_the_read_back(self) -> None:
        """A 0x61 with response code 0xFF from a unit that ignores the SET: read back twice, then a rejection.

        Until version 0.1.6 the code alone made the command a rejection, with no read-back. Now the settings are
        read back as after any answer, and the read-backs, which still show HEAT, decide; the cache keeps what
        the unit reports and the link stays up.
        """
        self.assertTrue(self.cn105.connect())
        self.take_written()
        self.unit.set_response_code = 0xFF
        with self.assertRaises(CN105CommandRejectedError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assertEqual(self.take_written(), [SET_MODE_COOL, INFO_02, INFO_02])
        self.assertIn("response code 0xFF", str(ctx.exception))
        self.assertIn("still reports mode HEAT (requested COOL)", str(ctx.exception))
        self.assertEqual(self.cn105.state.mode, "HEAT")
        self.assertTrue(self.cn105.state.connected)
        self.assertEqual(self.cn105.state.link_error, "")


class NoisyLineTests(CN105LinkTestCase):
    """A line that trickles noise cannot hold the controller lock for longer than about one read timeout."""

    def test_start_byte_search_is_bounded_by_time(self) -> None:
        """One noise byte every 0.9 s: the request gives up after the 1 s timeout, not after 33 bytes."""
        self.assertTrue(self.cn105.connect())
        self.take_written()
        # Let the pacing gap pass first, so the time measured below is the reply search alone.
        self.clock.now += cn105_module.MIN_SEND_INTERVAL_SECONDS
        started: float = self.clock.now
        self.port.trickle_clock = self.clock
        self.port.reads = 0
        state: ACState = self.cn105.poll_status()
        self.assertEqual(self.take_written(), [INFO_02])
        self.assertFalse(state.connected)
        self.assertLessEqual(self.port.reads, 2)
        self.assertLess(self.clock.now - started, 2 * cn105_module.SERIAL_TIMEOUT_SECONDS)


class RecordingLED:
    """Stand-in for gpiozero's `LED` that records each call."""

    def __init__(self, pin: int, calls: list[str]) -> None:
        """Remember the pin and the shared call list.

        Args:
            pin: BCM pin number.
            calls: Receives `"on"`, `"off"` and `"toggle"`.

        """
        self.pin: int = pin
        self.calls: list[str] = calls

    def on(self) -> None:
        """Record that the LED was switched on."""
        self.calls.append("on")

    def off(self) -> None:
        """Record that the LED was switched off."""
        self.calls.append("off")

    def toggle(self) -> None:
        """Record that the LED was inverted."""
        self.calls.append("toggle")


class AgentActivityPulseTests(CN105LinkTestCase):
    """A hardware-mode agent pulses its real LED pin on every UART transaction."""

    def test_each_uart_transaction_pulses_the_status_led(self) -> None:
        """Handshake, polls and a command each invert the LED once, and the LED ends lit for a unit that is ON."""
        led_calls: list[str] = []
        pulses: list[threading.Thread] = []

        def make_thread(**kwargs: Any) -> threading.Thread:
            """Create a real pulse thread and keep it so the test can join it.

            Args:
                **kwargs: `threading.Thread` keyword arguments.

            Returns:
                The thread.

            """
            thread: threading.Thread = threading.Thread(**kwargs)
            pulses.append(thread)
            return thread

        gpiozero: types.ModuleType = types.ModuleType("gpiozero")
        gpiozero.__dict__["LED"] = lambda pin: RecordingLED(pin, led_calls)
        self.enterContext(patch.dict(sys.modules, {"gpiozero": gpiozero}))
        self.enterContext(
            patch.object(gpio_controller, "threading", types.SimpleNamespace(Thread=make_thread, Lock=threading.Lock))
        )
        self.enterContext(patch.object(gpio_controller, "ACTIVITY_PULSE_SECONDS", 0.0))
        tmp_dir: str = self.enterContext(tempfile.TemporaryDirectory())

        runtime: AgentRuntime = AgentRuntime(serial_port="/dev/fake-cn105", mock=False, ota_target_dir=Path(tmp_dir))
        self.assertFalse(runtime.gpio.mock)
        self.assertTrue(runtime.cn105.state.connected)
        runtime.get_payload(refresh=True)
        runtime.cn105.apply_settings(mode="COOL")
        for thread in pulses:
            thread.join(5.0)
            self.assertFalse(thread.is_alive(), "an activity pulse did not end")

        # Connect: handshake and three info requests; refresh: three more; command: the SET and its read-back.
        self.assertEqual(len(self.port.written), 4 + 3 + 2)
        self.assertEqual(led_calls.count("toggle"), len(self.port.written), led_calls)
        self.assertEqual(led_calls[-1], "on", led_calls)
        self.assertTrue(runtime.gpio.led_state)


class AgentHTTPLinkTests(CN105LinkTestCase):
    """The agent's HTTP API reports the link truthfully: 503 when not taken, 502 when rejected, 202 when unconfirmed."""

    def _request(self, base: str, path: str, body: Optional[dict[str, Any]] = None) -> tuple[int, dict[str, Any]]:
        """Send a GET (no body) or JSON POST and return the status and decoded JSON body.

        Args:
            base: Server base URL.
            path: Request path.
            body: Optional JSON object; any value (even empty) makes the request a POST.

        Returns:
            Tuple of HTTP status and parsed JSON.

        """
        data: Optional[bytes] = None if body is None else json.dumps(body).encode("utf-8")
        headers: dict[str, str] = {} if body is None else {"Content-Type": "application/json"}
        method: str = "GET" if body is None else "POST"
        req: Request = Request(base + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:  # nosec B310
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_unopenable_uart_over_http(self) -> None:
        """Health and state say mock_mode false and connected false; commands get JSON 503."""
        self.open_error = OSError("[Errno 2] No such file or directory: '/dev/fake-cn105'")
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(sys.modules, {"gpiozero": None}):
            server, runtime = create_server(
                host="127.0.0.1",
                port=0,
                serial_port="/dev/fake-cn105",
                mock=False,
                ota_target_dir=Path(tmp_dir),
            )
            thread: threading.Thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            thread.start()
            base: str = f"http://127.0.0.1:{server.server_port}"
            try:
                status, health = self._request(base, "/api/health")
                self.assertEqual((status, health["mock_mode"], health["baudrate"]), (200, False, 2400))

                status, payload = self._request(base, "/api/state?refresh=1")
                self.assertEqual(status, 200)
                self.assertFalse(payload["state"]["connected"])
                self.assertFalse(payload["state"]["mock_mode"])
                self.assertIn("/dev/fake-cn105", payload["state"]["link_error"])

                status, payload = self._request(base, "/api/state", {"power": "ON"})
                self.assertEqual(status, 503)
                self.assertIn("Cannot open CN105 UART", payload["error"])
                self.assertEqual(payload["state"]["power"], "OFF")

                status, payload = self._request(base, "/api/toggle", {})
                self.assertEqual(status, 503)
                self.assertIn("error", payload)

                status, payload = self._request(base, "/api/state", {"power": 1})
                self.assertEqual(status, 400)
                self.assertFalse(runtime.cn105.mock)
            finally:
                server.shutdown()
                server.server_close()

    def test_unconfirmed_and_rejected_commands_over_http(self) -> None:
        """Both read-backs lost: 202 applied/unconfirmed with the sent power. 0xFF, not read back as sent: JSON 502."""
        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(sys.modules, {"gpiozero": None}):
            server, runtime = create_server(
                host="127.0.0.1",
                port=0,
                serial_port="/dev/fake-cn105",
                mock=False,
                ota_target_dir=Path(tmp_dir),
            )
            thread: threading.Thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            thread.start()
            base: str = f"http://127.0.0.1:{server.server_port}"
            try:
                self.assertTrue(runtime.cn105.state.connected)
                self.unit.drop_read_back = True
                status, payload = self._request(base, "/api/toggle", {})
                self.assertEqual(status, 202)
                self.assertEqual((payload["applied"], payload["confirmed"]), (True, False))
                self.assertEqual(payload["requested"], {"power": "OFF"})
                self.assertEqual((payload["unconfirmed"], payload["unreported"]), (["power"], []))
                self.assertIn("not confirmed", payload["error"])
                self.assertEqual(payload["state"]["power"], "ON")
                self.assertFalse(payload["state"]["connected"])
                self.assertEqual(payload["running_version"], runtime.running_version)
                self.assertEqual(self.unit.power, 0x00)

                self.unit.drop_read_back = False
                self.unit.set_response_code = 0xFF
                status, payload = self._request(base, "/api/state", {"mode": "COOL"})
                self.assertEqual(status, 502)
                self.assertIn("response code 0xFF", payload["error"])
                self.assertIn("still reports mode HEAT (requested COOL)", payload["error"])
                self.assertEqual(payload["state"]["mode"], "HEAT")
                self.assertTrue(payload["state"]["connected"])
                self.assertEqual(self.restarts, 0)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
