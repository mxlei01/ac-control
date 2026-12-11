"""Pacing tests for `MitsubishiCN105`: the agent talks to the indoor unit at the reference implementations' pace.

The rules (`docs/hardware/cn105-wiring.md`, "What the agent says to the unit") come from the two references:

- SwiCago HeatPump `src/HeatPump.h` sets its interval between frames sent (`PACKET_SENT_INTERVAL_MS`) to 1000 ms,
  and `src/HeatPump.cpp` `connect()` waits two seconds after opening the port before it writes CONNECT.
- `docs/references/code/MiniSplitPi/mitsi.py` `loop()` sends only when `time.time() - self.last_send > 1` and
  sleeps 1 s after a SET; both references judge a command by the settings the unit reports afterwards.

So: at least 1.0 s between the starts of any two frames sent, 2.0 s after the port is opened before the
first one, and after an acknowledged SET the settings are read back under the same 1 s rule and, if they do
not show the request or get no reply, read once more before the command is reported as applied but not
confirmed. A wide vane the unit does not report is never read again, and a restart waits for a transaction in
progress.

The same clock pins the rules of version 0.1.6 (the same section of `docs/hardware/cn105-wiring.md`): no command
before a decoded settings reply (the agent asks for one first and sends nothing without it), bit 0x80 in a
wide-vane command for a unit that reports its wide vane with the high nibble 0x8 (frames recorded from SwiCago's
library), a 0x61 with response code 0xFF judged by the read-back, and room-temperature or compressor-status requests
that go unanswered without taking the link down, with the state's list of readings that are not the unit's answer.

The 1.0 s, the 2.0 s, the two read-backs and the restart's 15 s bound are typed here as literals, never
imported from `cn105.py` or `ota.py`, and every request frame is a literal in SwiCago's layout (the same
values as `test_cn105_link.py`). A fake `time` module stands in for the real one inside `cn105.py`: its clock
moves only when the controller sleeps or when the fake port says a reply took time, so no test waits for real.

Run with `python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import contextlib
import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any, Callable, Generator, Optional
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent import cn105 as cn105_module  # noqa: E402
from ac_control.rpi_agent import gpio_controller, ota  # noqa: E402
from ac_control.rpi_agent.cn105 import ACState, CN105UnconfirmedError, MitsubishiCN105  # noqa: E402
from ac_control.rpi_agent.server import create_server  # noqa: E402

# The pacing values, typed as literals so that a changed constant in cn105.py fails these tests.
GAP: float = 1.0
SETTLE: float = 2.0
# What a read that gets no reply costs on the fake clock: pyserial's 1.0 s read timeout.
READ_TIMEOUT: float = 1.0
START: float = 1000.0
# The longest a restart waits for a CN105 transaction in progress (above the longest transaction, about 9.9 s).
RESTART_WAIT: float = 15.0
# The pause before the process exits, so that the HTTP replies are written first.
RESTART_DELAY: float = 0.5

# SwiCago HeatPump.h CONNECT[] and createInfoPacket() output.
CONNECT_FRAME: bytes = bytes.fromhex("fc5a013002ca01a8")
INFO_02: bytes = bytes.fromhex("fc42013010" + "02" + "00" * 15 + "7b")
INFO_03: bytes = bytes.fromhex("fc42013010" + "03" + "00" * 15 + "7a")
INFO_06: bytes = bytes.fromhex("fc42013010" + "06" + "00" * 15 + "77")
# SwiCago createPacket() layout: flags 0x01 power OFF / ON; flags 0x02 mode COOL (0x03); flags2 0x01 wide vane '|'.
SET_POWER_OFF: bytes = bytes.fromhex("fc41013010" + "010100" + "00" + "00" * 12 + "7c")
SET_POWER_ON: bytes = bytes.fromhex("fc41013010" + "010100" + "01" + "00" * 12 + "7b")
SET_MODE_COOL: bytes = bytes.fromhex("fc41013010" + "0102000003" + "00" * 11 + "78")
SET_POWER_OFF_MODE_COOL: bytes = bytes.fromhex("fc41013010" + "0103000003" + "00" * 11 + "77")
SET_WIDE_VANE_CENTRE: bytes = bytes.fromhex("fc41013010" + "010001" + "00" * 10 + "030000" + "79")
# Flags2 0x01, wide vane '<<' (0x01); and flags 0x02 mode COOL with flags2 0x01 wide vane '|'.
SET_WIDE_VANE_FAR_LEFT: bytes = bytes.fromhex("fc41013010" + "010001" + "00" * 10 + "010000" + "7b")
SET_MODE_COOL_WIDE_VANE_CENTRE: bytes = bytes.fromhex("fc41013010" + "0102010003" + "00" * 8 + "030000" + "74")
# MitsubishiCN105ESPHome test_frame_parser.cpp "Real frame: CONNECT response (ACK)";
# test_real_frames.cpp RoomTemp_23C, StatusIdle.
CONNECT_ACK: bytes = bytes.fromhex("fc7a0130010054")
ROOM_TEMP_23: bytes = bytes.fromhex("fc62013010" + "0300000d0000ae000000" + "000000000000" + "9f")
STATUS_IDLE: bytes = bytes.fromhex("fc62013010" + "06" + "00" * 15 + "57")
# Worked out by hand in the same layout: room 19.5 C (data byte 3 = 0x09, data byte 6 = 0x80 + 39), and the
# compressor-status reply with operating 1 (data byte 4).
ROOM_TEMP_19_5: bytes = bytes.fromhex("fc62013010" + "03000009" + "0000a7" + "00" * 9 + "aa")
STATUS_OPERATING: bytes = bytes.fromhex("fc62013010" + "0600000001" + "00" * 11 + "56")
# 22.5 C in the half-degree form only (data byte 14 = 0x80 + 45), as SwiCago's createPacket() lays it out, and in
# the one-byte form only (data byte 5 = 31 - 22 + 0x10), the frame mitsi.py wrote for 22.5 C.
SET_TEMP_22_5_HALF: bytes = bytes.fromhex("fc41013010" + "0104" + "00" * 12 + "ad00" + "cc")
SET_TEMP_22_5_ONE_BYTE: bytes = bytes.fromhex("fc410130100104000000190000000000000000000060")
# Recorded from SwiCago's library (commit dc898d5) on a unit whose settings reply flags the wide vane with 0x80:
# wide vane "<<" and "<" alone (vectors 4154, 4148) and mode COOL with wide vane "|" (vector 4242). The plain "<"
# is its frame for a unit without the flag (vector 2814).
SET_WIDE_VANE_FAR_LEFT_FLAGGED: bytes = bytes.fromhex("fc4101301001000100000000000000000000810000fb")
SET_WIDE_VANE_LEFT_FLAGGED: bytes = bytes.fromhex("fc4101301001000100000000000000000000820000fa")
SET_MODE_COOL_WIDE_VANE_CENTRE_FLAGGED: bytes = bytes.fromhex("fc4101301001020100030000000000000000830000f4")
SET_WIDE_VANE_LEFT: bytes = bytes.fromhex("fc41013010010001000000000000000000000200007a")


def reference_frame(packet_type: int, payload: bytes) -> bytes:
    """Build a reply frame with the CN105 checksum, written out here independently of the code under test.

    The checksum is 0xFC minus the sum of every byte before it, kept to its low byte (SwiCago's `checkSum()`).

    Args:
        packet_type: CN105 packet type byte.
        payload: Payload bytes.

    Returns:
        The complete frame.

    """
    body: bytes = bytes([0xFC, packet_type, 0x01, 0x30, len(payload)]) + payload
    return body + bytes([(0xFC - sum(body)) & 0xFF])


class FakeTime:
    """Stand-in for the `time` module inside `cn105.py`: a monotonic clock that moves only when told to."""

    def __init__(self) -> None:
        """Start the clock at `START` with no sleeps recorded."""
        self.now: float = START
        self.sleeps: list[float] = []
        # When set, sleep() announces itself on `sleeping` and blocks until `gate` is set (concurrency tests).
        self.gate: Optional[threading.Event] = None
        self.sleeping: threading.Event = threading.Event()

    def monotonic(self) -> float:
        """Return the fake monotonic time.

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
        """Record the sleep and advance the clock, after waiting for the gate when one is set.

        Args:
            seconds: Requested sleep.

        """
        self.sleeps.append(seconds)
        if self.gate is not None:
            self.sleeping.set()
            self.gate.wait(10.0)
        self.now += seconds


class FakeUnit:
    """An indoor unit that answers like the real captures and applies a SET when told to."""

    def __init__(self) -> None:
        """Start ON in HEAT at 21.5 C with the wide vane at '|', applying every SET at once."""
        self.power: int = 0x01
        self.mode: int = 0x01
        self.setpoint: int = 0xAB
        self.legacy_setpoint: int = 0x1A
        self.wide_vane: int = 0x03
        # False: data byte 10 of the settings reply is 0x00, as on units that do not report the wide vane.
        self.reports_wide_vane: bool = True
        # True: the unit reports its wide vane with the high nibble 0x8 (0x83 for "|") and, in this test double,
        # applies a wide-vane command only when it carries bit 0x80 too.
        self.wide_adj: bool = False
        # The data of its 0x61 answer: response code 0x00 (OK) by default; 0xFF is the code one document calls an error.
        self.ack: bytes = bytes(16)
        # Its room-temperature and compressor-status replies.
        self.room: bytes = ROOM_TEMP_23
        self.status: bytes = STATUS_IDLE
        # Settings reads after a SET that still show the old settings before it shows; None never applies it.
        self.apply_after_reads: Optional[int] = 0
        self._pending: Optional[bytes] = None
        self._reads_before_apply: int = 0
        # Flags in SET data byte 1 (0x01 power, 0x02 mode, ...) that the unit acknowledges but never applies.
        self.ignored_flags: int = 0x00
        # (packet type, info subtype or 0) of requests to leave unanswered, each once.
        self.unanswered: list[tuple[int, int]] = []

    def settings_frame(self) -> bytes:
        """Return the `0x62`/`0x02` settings reply for the unit's current settings.

        Returns:
            The frame.

        """
        payload: bytearray = bytearray(16)
        payload[0] = 0x02
        payload[3] = self.power
        payload[4] = self.mode
        payload[5] = self.legacy_setpoint
        if self.reports_wide_vane:
            payload[10] = (0x80 if self.wide_adj else 0x00) | self.wide_vane
        payload[11] = self.setpoint
        return reference_frame(0x62, bytes(payload))

    def respond(self, frame: bytes) -> bytes:
        """Return the unit's reply to one request frame.

        Args:
            frame: Request frame.

        Returns:
            Reply bytes; empty for an unanswered request.

        """
        key: tuple[int, int] = (frame[1], frame[5] if frame[1] == 0x42 else 0)
        if key in self.unanswered:
            self.unanswered.remove(key)
            return b""
        if frame[1] == 0x5A:
            return CONNECT_ACK
        if frame[1] == 0x41:
            self._pending = frame[5:-1]
            self._reads_before_apply = self.apply_after_reads if self.apply_after_reads is not None else -1
            if self._reads_before_apply == 0:
                self._apply()
            return reference_frame(0x61, self.ack)
        if key == (0x42, 0x02):
            reply: bytes = self.settings_frame()
            if self._pending is not None and self._reads_before_apply > 0:
                self._reads_before_apply -= 1
                if self._reads_before_apply == 0:
                    self._apply()
            return reply
        return {(0x42, 0x03): self.room, (0x42, 0x06): self.status}.get(key, b"")

    def _apply(self) -> None:
        """Apply the fields flagged in the pending SET payload."""
        payload: Optional[bytes] = self._pending
        self._pending = None
        if payload is None:
            return
        flags: int = payload[1] & ~self.ignored_flags
        if flags & 0x01:
            self.power = payload[3]
        if flags & 0x02:
            self.mode = payload[4]
        if flags & 0x04:
            # A half-degree unit takes data byte 14; a one-byte unit (setpoint byte 0x00) takes data byte 5.
            if self.setpoint:
                self.setpoint = payload[14] or self.setpoint
            else:
                self.legacy_setpoint = payload[5]
        if payload[2] & 0x01 and (payload[13] & 0x80 or not self.wide_adj):
            self.wide_vane = payload[13] & 0x0F


class FakePort:
    """`serial.Serial` stand-in that records when each transmission starts on the fake clock."""

    def __init__(self, unit: FakeUnit, clock: FakeTime) -> None:
        """Wire the port to a fake unit and clock.

        Args:
            unit: The unit that answers.
            clock: The fake clock the controller uses.

        """
        self.unit: FakeUnit = unit
        self.clock: FakeTime = clock
        # (start time, frame) of every transmission, including one whose write failed.
        self.sends: list[tuple[float, bytes]] = []
        self.rx: bytearray = bytearray()
        self.closed: bool = False
        self.fail_next_write: bool = False
        # Position in the send log of a transmission whose write fails, as a serial I/O error does.
        self.fail_at_send: Optional[int] = None
        # Position in the send log of a transmission whose reply is lost on the line (the unit still acts on it).
        self.lose_reply_at_send: Optional[int] = None
        # How long a reply takes to arrive after its request, on the fake clock.
        self.reply_seconds: float = 0.0
        self._delay: float = 0.0

    def reset_input_buffer(self) -> None:
        """Discard unread reply bytes."""
        self.rx.clear()

    def write(self, data: bytes) -> int:
        """Record the transmission and queue the unit's reply.

        Args:
            data: Frame bytes.

        Returns:
            Number of bytes written.

        Raises:
            OSError: Once, when `fail_next_write` is set, or for the transmission at `fail_at_send`.

        """
        self.sends.append((self.clock.now, bytes(data)))
        if self.fail_next_write or len(self.sends) - 1 == self.fail_at_send:
            self.fail_next_write = False
            raise OSError("simulated UART failure")
        reply: bytes = self.unit.respond(bytes(data))
        if len(self.sends) - 1 == self.lose_reply_at_send:
            reply = b""
        self.rx.extend(reply)
        self._delay = self.reply_seconds if reply else READ_TIMEOUT
        return len(data)

    def flush(self) -> None:
        """Do nothing; writes complete at once."""

    def read(self, size: int = 1) -> bytes:
        """Return queued bytes; the first read after a write lets the reply time (or read timeout) pass.

        Args:
            size: Maximum number of bytes.

        Returns:
            The bytes read.

        """
        self.clock.now += self._delay
        self._delay = 0.0
        chunk: bytes = bytes(self.rx[:size])
        del self.rx[:size]
        return chunk

    def close(self) -> None:
        """Mark the port closed."""
        self.closed = True


class SnapshotPort(FakePort):
    """A `FakePort` that serialises the controller's state at the start of every write and read.

    It stands for a reader on another thread (the agent's HTTP server) that serialises the state while a refresh
    talks to the unit: each snapshot is what such a reader could see at that moment.
    """

    def __init__(self, unit: FakeUnit, clock: FakeTime, serialise: Callable[[], dict[str, Any]]) -> None:
        """Wire the port to a fake unit and clock, and to the call that serialises the state.

        Args:
            unit: The unit that answers.
            clock: The fake clock the controller uses.
            serialise: Returns the controller's state as `ACState.to_dict()` gives it.

        """
        super().__init__(unit, clock)
        self.serialise: Callable[[], dict[str, Any]] = serialise
        # ("write" or "read", the frame being sent or last sent, the state serialised then), in order.
        self.snapshots: list[tuple[str, bytes, dict[str, Any]]] = []

    def write(self, data: bytes) -> int:
        """Serialise the state, then write as `FakePort` does.

        Args:
            data: Frame bytes.

        Returns:
            Number of bytes written.

        """
        self.snapshots.append(("write", bytes(data), self.serialise()))
        return super().write(data)

    def read(self, size: int = 1) -> bytes:
        """Serialise the state, then read as `FakePort` does.

        Args:
            size: Maximum number of bytes.

        Returns:
            The bytes read.

        """
        self.snapshots.append(("read", self.sends[-1][1], self.serialise()))
        return super().read(size)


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


class WatchedLock:
    """Stand-in for the controller's `threading.Lock` that records each bounded wait (a restart's) in a shared log."""

    def __init__(self, log: list[str]) -> None:
        """Wrap a real lock.

        Args:
            log: Receives `"wait <timeout>"` when a bounded wait starts and `"held"` when it gets the lock.

        """
        self._lock: threading.Lock = threading.Lock()
        self.log: list[str] = log
        # Set as a bounded wait starts, so a test knows the restart is waiting before it lets a command finish.
        self.waiting: threading.Event = threading.Event()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        """Acquire the lock, recording a bounded wait.

        Args:
            blocking: Whether to wait.
            timeout: Longest wait in seconds; -1 waits for ever.

        Returns:
            Whether the lock was acquired.

        """
        if timeout < 0:
            return self._lock.acquire(blocking)
        self.log.append(f"wait {timeout:g}")
        self.waiting.set()
        acquired: bool = self._lock.acquire(blocking, timeout)
        if acquired:
            self.log.append("held")
        return acquired

    def release(self) -> None:
        """Release the lock."""
        self._lock.release()

    def __enter__(self) -> bool:
        """Acquire without a bound, as `with lock:` does.

        Returns:
            True.

        """
        return self.acquire()

    def __exit__(self, *exc_info: object) -> None:
        """Release the lock.

        Args:
            *exc_info: Exception details (ignored).

        """
        self.release()


class PacingTestCase(unittest.TestCase):
    """Shared fixture: fake clock, fake `serial` module and a hardware-mode controller."""

    def setUp(self) -> None:
        """Install the fake clock and `serial` module and create the controller."""
        self.clock: FakeTime = FakeTime()
        self.enterContext(patch.object(cn105_module, "time", self.clock))
        serial_module: types.SimpleNamespace = types.SimpleNamespace(
            EIGHTBITS=8, PARITY_EVEN="E", STOPBITS_ONE=1, Serial=self._open
        )
        self.enterContext(patch.dict(sys.modules, {"serial": serial_module}))
        self.fresh()

    def fresh(self) -> None:
        """Start over with the clock at `START`, a new unit and port, and a new controller."""
        self.clock.now = START
        self.clock.sleeps.clear()
        self.unit: FakeUnit = FakeUnit()
        self.port: FakePort = FakePort(self.unit, self.clock)
        self.opens: list[float] = []
        # Position in the send log of the first transmission after each opening of the port.
        self.open_positions: list[int] = []
        self.notified: list[str] = []
        self.cn105: MitsubishiCN105 = MitsubishiCN105(
            serial_port="/dev/fake-cn105", mock=False, on_state_change=lambda state: self.notified.append(state.power)
        )

    def _open(self, **kwargs: Any) -> FakePort:
        """Record when the port was opened, and where its first transmission will be in the log, and return it.

        Args:
            **kwargs: The `serial.Serial` keyword arguments.

        Returns:
            The fake port.

        """
        self.opens.append(self.clock.now)
        self.open_positions.append(len(self.port.sends))
        self.port.closed = False
        return self.port

    def sends_from(self, index: int) -> list[tuple[float, bytes]]:
        """Return the transmissions from position `index` on.

        Args:
            index: Position in the send log.

        Returns:
            `(start time, frame)` pairs.

        """
        return self.port.sends[index:]

    def assert_sends(self, index: int, expected: list[tuple[float, bytes]]) -> None:
        """Assert the frames sent from `index` on and the time each one started.

        Args:
            index: Position in the send log.
            expected: `(start time, frame)` pairs.

        """
        actual: list[tuple[float, str]] = [(round(at, 9), frame.hex()) for at, frame in self.sends_from(index)]
        self.assertEqual(actual, [(at, frame.hex()) for at, frame in expected])

    def assert_paced(self) -> None:
        """Assert the pacing over the whole send log: starts 1 s apart, and 2 s after each opening of the port."""
        starts: list[float] = [at for at, _ in self.port.sends]
        gaps: list[float] = [round(later - earlier, 9) for earlier, later in zip(starts, starts[1:])]
        self.assertTrue(gaps, "nothing was sent")
        self.assertGreaterEqual(min(gaps), GAP, gaps)
        for opened, position in zip(self.opens, self.open_positions):
            if position < len(starts):
                self.assertGreaterEqual(round(starts[position] - opened, 9), SETTLE, (opened, starts[position]))

    def connect(self) -> int:
        """Connect (handshake and first poll) and return the send-log position after it.

        Returns:
            Number of transmissions so far.

        """
        self.assertTrue(self.cn105.connect())
        return len(self.port.sends)


class StartUpTests(PacingTestCase):
    """The port settles 2 s before the handshake, and the start-up poll follows 1 s apart."""

    def test_start_up_settles_two_seconds_then_sends_one_frame_a_second(self) -> None:
        """Open at 1000 s; CONNECT at 1002 s; 0x02, 0x03, 0x06 at 1003, 1004 and 1005 s; never sooner, never later."""
        self.connect()
        self.assertEqual(self.opens, [START])
        self.assert_sends(
            0,
            [(START + 2.0, CONNECT_FRAME), (START + 3.0, INFO_02), (START + 4.0, INFO_03), (START + 5.0, INFO_06)],
        )
        self.assertEqual(self.clock.sleeps, [SETTLE, GAP, GAP, GAP])

    def test_gap_counts_from_the_previous_send_not_from_its_reply(self) -> None:
        """With replies taking 0.25 s, each frame still starts 1 s after the previous one: the agent waits 0.75 s."""
        self.port.reply_seconds = 0.25
        self.connect()
        self.assert_sends(
            0,
            [(START + 2.0, CONNECT_FRAME), (START + 3.0, INFO_02), (START + 4.0, INFO_03), (START + 5.0, INFO_06)],
        )
        self.assertEqual(self.clock.sleeps, [SETTLE, 0.75, 0.75, 0.75])

    def test_silent_unit_gets_one_handshake_after_the_settle_time(self) -> None:
        """With CN105 silent, start-up sends one CONNECT, 2 s after opening, and gives up after the read timeout."""
        self.unit.unanswered.append((0x5A, 0))
        self.assertFalse(self.cn105.connect())
        self.assert_sends(0, [(START + 2.0, CONNECT_FRAME)])
        self.assertEqual(self.clock.now, START + 2.0 + READ_TIMEOUT)


class OperationPacingTests(PacingTestCase):
    """Each agent operation keeps 1 s between frames, counted from the previous operation's last frame too."""

    def test_poll_right_after_start_up_keeps_the_gap(self) -> None:
        """A refresh at once after start-up sends 0x02 1 s after start-up's 0x06, then 0x03 and 0x06."""
        done: int = self.connect()
        self.cn105.poll_status()
        self.assert_sends(done, [(START + 6.0, INFO_02), (START + 7.0, INFO_03), (START + 8.0, INFO_06)])
        self.assert_paced()

    def test_poll_after_a_quiet_spell_sends_at_once(self) -> None:
        """Five seconds after the last frame the gap has passed: the first request goes out without a wait."""
        done: int = self.connect()
        self.clock.now += 5.0
        sleeps_before: int = len(self.clock.sleeps)
        self.cn105.poll_status()
        self.assert_sends(done, [(START + 10.0, INFO_02), (START + 11.0, INFO_03), (START + 12.0, INFO_06)])
        self.assertEqual(self.clock.sleeps[sleeps_before:], [GAP, GAP])

    def test_set_and_its_read_back_keep_the_gap(self) -> None:
        """The SET waits 1 s after start-up's last frame, and its 0x02 read-back 1 s after the SET."""
        done: int = self.connect()
        self.assertEqual(self.cn105.apply_settings(power="OFF").power, "OFF")
        self.assert_sends(done, [(START + 6.0, SET_POWER_OFF), (START + 7.0, INFO_02)])

    def test_toggle_keeps_the_gap(self) -> None:
        """A toggle's power read, SET and read-back go out 1 s apart."""
        done: int = self.connect()
        self.assertEqual(self.cn105.toggle_power().power, "OFF")
        self.assert_sends(done, [(START + 6.0, INFO_02), (START + 7.0, SET_POWER_OFF), (START + 8.0, INFO_02)])

    def test_rehandshake_after_a_stale_link_keeps_the_gap(self) -> None:
        """No valid frame for over 10 s: the next refresh's CONNECT still waits 1 s after the previous frame."""
        self.connect()
        self.cn105.poll_status()
        done: int = len(self.port.sends)
        assert self.cn105._last_rx is not None
        self.cn105._last_rx -= 11.0
        self.cn105.poll_status()
        self.assert_sends(
            done,
            [(START + 9.0, CONNECT_FRAME), (START + 10.0, INFO_02), (START + 11.0, INFO_03), (START + 12.0, INFO_06)],
        )

    def test_rehandshake_after_an_unanswered_request_needs_no_extra_wait(self) -> None:
        """The 1 s read timeout of an unanswered request counts towards the gap, so the next CONNECT goes at once."""
        done: int = self.connect()
        self.unit.unanswered.append((0x42, 0x02))
        self.assertFalse(self.cn105.poll_status().connected)
        sleeps_before: int = len(self.clock.sleeps)
        self.assertTrue(self.cn105.poll_status().connected)
        self.assert_sends(
            done,
            [
                (START + 6.0, INFO_02),
                (START + 7.0, CONNECT_FRAME),
                (START + 8.0, INFO_02),
                (START + 9.0, INFO_03),
                (START + 10.0, INFO_06),
            ],
        )
        self.assertEqual(self.clock.sleeps[sleeps_before:], [GAP, GAP, GAP])

    def test_reopen_after_an_io_error_settles_again(self) -> None:
        """A failed write closes the port; the next request reopens it and waits 2 s before CONNECT."""
        done: int = self.connect()
        self.port.fail_next_write = True
        self.assertFalse(self.cn105.poll_status().connected)
        self.assertTrue(self.port.closed)
        self.assertTrue(self.cn105.poll_status().connected)
        self.assertEqual(self.opens, [START, START + 6.0])
        self.assert_sends(
            done,
            [
                (START + 6.0, INFO_02),
                (START + 8.0, CONNECT_FRAME),
                (START + 9.0, INFO_02),
                (START + 10.0, INFO_03),
                (START + 11.0, INFO_06),
            ],
        )

    def test_no_two_frames_are_less_than_one_second_apart_in_a_long_session(self) -> None:
        """Every operation back to back, with slow, fast and missing replies: 1 s apart and 2 s after each opening."""
        for reply_seconds in (0.0, 0.125, 0.5, 0.875):
            with self.subTest(reply_seconds=reply_seconds):
                self.fresh()
                self.port.reply_seconds = reply_seconds
                self.connect()
                self.cn105.poll_status()
                self.cn105.apply_settings(mode="COOL")
                self.unit.apply_after_reads = 1
                self.cn105.apply_settings(power="OFF")
                self.unit.apply_after_reads = None
                with self.assertRaises(CN105UnconfirmedError):
                    self.cn105.apply_settings(power="ON")
                self.unit.apply_after_reads = 0
                self.cn105.toggle_power()
                assert self.cn105._last_rx is not None
                self.cn105._last_rx -= 11.0
                self.cn105.poll_status()
                self.unit.unanswered.append((0x42, 0x02))
                self.cn105.toggle_power()
                self.unit.apply_after_reads = 0
                # One read-back lost and read again, then both read-backs lost.
                self.unit.unanswered.append((0x42, 0x02))
                self.cn105.apply_settings(mode="COOL")
                self.unit.unanswered.extend([(0x42, 0x02), (0x42, 0x02)])
                with self.assertRaises(CN105UnconfirmedError):
                    self.cn105.apply_settings(mode="HEAT")
                self.unit.reports_wide_vane = False
                with self.assertRaises(CN105UnconfirmedError):
                    self.cn105.apply_settings(wide_vane="<<")
                self.port.fail_next_write = True
                self.cn105.poll_status()
                self.cn105.poll_status()
                # Unanswered room-temperature and compressor-status requests, then commands answered with response
                # code 0xFF.
                self.unit.unanswered.extend([(0x42, 0x03), (0x42, 0x06)])
                self.cn105.poll_status()
                self.unit.ack = bytes([0xFF]) + bytes(15)
                self.cn105.apply_settings(mode="HEAT")
                self.unit.apply_after_reads = None
                with self.assertRaises(cn105_module.CN105CommandRejectedError):
                    self.cn105.apply_settings(mode="COOL")
                self.unit.ack = bytes(16)
                self.assertEqual(len(self.opens), 2)
                self.assertGreater(len(self.port.sends), 40)
                self.assert_paced()


class ReadBackTests(PacingTestCase):
    """After a 0x61, the settings are read 1 s later, and once more 1 s after that if they do not show the request."""

    def test_read_back_that_shows_the_request_at_once(self) -> None:
        """One read-back is enough when it shows the request."""
        done: int = self.connect()
        state: ACState = self.cn105.apply_settings(power="OFF")
        self.assert_sends(done, [(START + 6.0, SET_POWER_OFF), (START + 7.0, INFO_02)])
        self.assertEqual((state.power, state.connected), ("OFF", True))
        self.assertEqual(self.notified[-1], "OFF")

    def test_read_back_that_shows_the_request_on_the_second_read(self) -> None:
        """The first read-back still shows ON; the second, 1 s later, shows OFF: success."""
        done: int = self.connect()
        self.unit.apply_after_reads = 1
        state: ACState = self.cn105.apply_settings(power="OFF")
        self.assert_sends(done, [(START + 6.0, SET_POWER_OFF), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])
        self.assertEqual((state.power, state.connected, state.link_error), ("OFF", True, ""))
        self.assertEqual(self.notified[-1], "OFF")

    def test_read_back_that_never_shows_the_request_is_applied_but_not_confirmed(self) -> None:
        """Two read-backs that still show ON: applied but not confirmed; the cache keeps what the unit reports."""
        done: int = self.connect()
        self.unit.apply_after_reads = None
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(power="off")
        self.assert_sends(done, [(START + 6.0, SET_POWER_OFF), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])
        self.assertEqual(ctx.exception.requested, {"power": "OFF"})
        self.assertIn("applied but not confirmed", str(ctx.exception))
        self.assertIn("power ON (requested OFF)", str(ctx.exception))
        state: ACState = self.cn105.state
        self.assertEqual((state.power, state.connected, state.link_error), ("ON", True, ""))
        self.assertEqual(self.unit.power, 0x01)
        self.assertEqual(self.notified[-1], "ON")

    def test_new_literal_frames_carry_swicagos_checksum(self) -> None:
        """The SET literals added for the wide-vane tests end in the CN105 checksum of the bytes before it."""
        for frame in (SET_WIDE_VANE_FAR_LEFT, SET_MODE_COOL_WIDE_VANE_CENTRE):
            with self.subTest(frame=frame.hex()):
                self.assertEqual(frame[-1], (0xFC - sum(frame[:-1])) & 0xFF)
                self.assertEqual(len(frame), 22)

    def test_a_unit_that_does_not_report_its_wide_vane_is_read_once_and_says_so(self) -> None:
        """Wide-vane byte 0x00: shown as not reported, one read-back only, and a 202 that does not advise a refresh."""
        self.unit.reports_wide_vane = False
        done: int = self.connect()
        self.assertEqual(self.cn105.state.wide_vane, "", "the '|' default is not the unit's wide vane")
        self.notified.clear()
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(wide_vane="<<")
        self.assert_sends(done, [(START + 6.0, SET_WIDE_VANE_FAR_LEFT), (START + 7.0, INFO_02)])
        message: str = str(ctx.exception)
        self.assertIn("sent; this unit does not report its wide vane", message)
        self.assertNotIn("refresh", message)
        self.assertNotIn("other settings", message, "nothing else was requested")
        self.assertEqual(
            (ctx.exception.requested, ctx.exception.unconfirmed, ctx.exception.unreported),
            ({"wide_vane": "<<"}, ("wide_vane",), ("wide_vane",)),
        )
        state: ACState = self.cn105.state
        self.assertEqual((state.wide_vane, state.connected, state.link_error), ("", True, ""))
        self.assertEqual(self.unit.wide_vane, 0x01, "the unit applied the command")
        self.assertEqual(self.notified, ["ON"])

        self.unit.reports_wide_vane = True
        done = len(self.port.sends)
        self.assertEqual(self.cn105.apply_settings(wide_vane="|").wide_vane, "|")
        self.assert_sends(done, [(START + 8.0, SET_WIDE_VANE_CENTRE), (START + 9.0, INFO_02)])

    def test_the_rest_of_a_command_is_still_confirmed_on_a_unit_without_a_wide_vane(self) -> None:
        """Mode and wide vane together: a shown mode ends after one read; a mode not shown is read again."""
        self.unit.reports_wide_vane = False
        done: int = self.connect()
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(mode="COOL", wide_vane="|")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL_WIDE_VANE_CENTRE), (START + 7.0, INFO_02)])
        self.assertIn("sent; this unit does not report its wide vane", str(ctx.exception))
        self.assertIn("shows the other settings", str(ctx.exception))
        self.assertEqual((ctx.exception.unconfirmed, ctx.exception.unreported), (("wide_vane",), ("wide_vane",)))
        self.assertEqual(self.cn105.state.mode, "COOL")

        self.unit.ignored_flags = 0x02
        self.unit.mode = 0x01
        done = len(self.port.sends)
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(mode="COOL", wide_vane="|")
        self.assert_sends(
            done,
            [(START + 8.0, SET_MODE_COOL_WIDE_VANE_CENTRE), (START + 9.0, INFO_02), (START + 10.0, INFO_02)],
        )
        self.assertIn(
            "still reports mode HEAT (requested COOL); this unit does not report its wide vane; refresh before "
            "retrying",
            str(ctx.exception),
        )
        self.assertEqual((ctx.exception.unconfirmed, ctx.exception.unreported), (("mode", "wide_vane"), ("wide_vane",)))

    def test_unconfirmed_command_sets_the_led_from_the_power_the_unit_reports(self) -> None:
        """The remote switched the unit off; a mode command it never shows still passes the reported OFF on, once."""
        self.connect()
        self.unit.power = 0x00
        self.unit.ignored_flags = 0x02
        self.notified.clear()
        with self.assertRaises(CN105UnconfirmedError):
            self.cn105.apply_settings(mode="COOL")
        self.assertEqual(self.notified, ["OFF"])
        self.assertEqual((self.cn105.state.power, self.cn105.state.connected), ("OFF", True))

    def test_every_requested_field_must_show(self) -> None:
        """The unit applies the power but not the mode: the read-backs show half the command, so it is not confirmed."""
        done: int = self.connect()
        self.unit.ignored_flags = 0x02
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(power="OFF", mode="COOL")
        self.assert_sends(
            done, [(START + 6.0, SET_POWER_OFF_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)]
        )
        self.assertEqual(ctx.exception.requested, {"power": "OFF", "mode": "COOL"})
        self.assertIn("mode HEAT (requested COOL)", str(ctx.exception))
        self.assertNotIn("power", str(ctx.exception).split("still reports", 1)[1])
        self.assertEqual((self.cn105.state.power, self.cn105.state.mode), ("OFF", "HEAT"))

    def test_an_unanswered_read_back_is_read_once_more(self) -> None:
        """The first read-back gets no reply; the second, 1 s later, shows the request: confirmed, link never down."""
        done: int = self.connect()
        self.unit.unanswered.append((0x42, 0x02))
        with self.assertLogs(cn105_module.logger, level="INFO") as logs:
            state: ACState = self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])
        self.assertEqual((state.mode, state.connected, state.link_error), ("COOL", True, ""))
        messages: list[str] = [record.getMessage() for record in logs.records]
        self.assertTrue(any("read-back 1 of 2" in m and "reading once more" in m for m in messages), messages)
        self.assertFalse([m for m in messages if "link down" in m], "one lost reply is not a lost link")

    def test_two_unanswered_read_backs_are_applied_but_not_confirmed(self) -> None:
        """Neither read-back gets a reply: applied but not confirmed, with the link down."""
        done: int = self.connect()
        self.unit.unanswered.extend([(0x42, 0x02), (0x42, 0x02)])
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])
        self.assertIn("did not answer the settings read-back", str(ctx.exception))
        self.assertEqual((ctx.exception.unconfirmed, ctx.exception.unreported), (("mode",), ()))
        self.assertFalse(self.cn105.state.connected)
        self.assertEqual(self.unit.mode, 0x03)

    def test_a_read_back_that_shows_other_settings_then_none_ends_with_the_link_down(self) -> None:
        """The first read-back still shows HEAT and the second gets no reply: 202 saying so, the cache keeps HEAT.

        The link ends down, as after any unanswered last request; the message names what the answered read-back
        showed instead of saying that the unit never answered one, and the power it did show is not unconfirmed.
        """
        done: int = self.connect()
        # The unit applies the power at once but never the mode, so the first read-back shows OFF and HEAT.
        self.unit.ignored_flags = 0x02
        self.port.lose_reply_at_send = done + 2
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(power="OFF", mode="COOL")
        self.assert_sends(
            done, [(START + 6.0, SET_POWER_OFF_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)]
        )
        message: str = str(ctx.exception)
        self.assertIn(
            "answered a settings read-back (0x02) on /dev/fake-cn105 with mode HEAT (requested COOL), but did not "
            "answer the next one",
            message,
        )
        self.assertNotIn("did not answer the settings read-back", message)
        self.assertEqual((ctx.exception.unconfirmed, ctx.exception.unreported), (("mode",), ()))
        self.assertEqual(
            (self.cn105.state.power, self.cn105.state.mode, self.cn105.state.connected), ("OFF", "HEAT", False)
        )

    def test_an_answered_read_back_then_a_lost_one_names_the_wide_vane_the_unit_does_not_report(self) -> None:
        """Mode and wide vane on a unit without one: HEAT shown, then no reply; the message names both gaps."""
        self.unit.reports_wide_vane = False
        done: int = self.connect()
        self.unit.ignored_flags = 0x02
        self.unit.mode = 0x01
        self.port.lose_reply_at_send = done + 2
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(mode="COOL", wide_vane="|")
        self.assert_sends(
            done,
            [(START + 6.0, SET_MODE_COOL_WIDE_VANE_CENTRE), (START + 7.0, INFO_02), (START + 8.0, INFO_02)],
        )
        self.assertIn(
            "with mode HEAT (requested COOL), but did not answer the next one; this unit does not report its wide "
            "vane; the command was probably applied",
            str(ctx.exception),
        )
        self.assertEqual((ctx.exception.unconfirmed, ctx.exception.unreported), (("mode", "wide_vane"), ("wide_vane",)))
        self.assertFalse(self.cn105.state.connected)

    def test_a_lost_read_back_then_one_with_other_settings_says_only_one_was_answered(self) -> None:
        """No reply to the first read-back, HEAT in the second: the message counts one answered read-back, not two."""
        done: int = self.connect()
        self.unit.ignored_flags = 0x02
        self.unit.unanswered.append((0x42, 0x02))
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])
        message: str = str(ctx.exception)
        self.assertIn(
            "only 1 of 2 settings read-backs (0x02) on /dev/fake-cn105 got a reply, and the last reply reports mode "
            "HEAT (requested COOL); refresh before retrying",
            message,
        )
        self.assertNotIn("after 2 settings read-backs", message)
        self.assertEqual((ctx.exception.unconfirmed, ctx.exception.unreported), (("mode",), ()))
        self.assertEqual((self.cn105.state.mode, self.cn105.state.connected), ("HEAT", True))

    def test_a_mode_command_on_a_unit_without_a_wide_vane_is_confirmed_by_one_read_back(self) -> None:
        """A unit that does not report its wide vane still confirms a command that sends no wide vane: no 202."""
        self.unit.reports_wide_vane = False
        done: int = self.connect()
        state: ACState = self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02)])
        self.assertEqual((state.mode, state.connected, state.link_error, state.wide_vane), ("COOL", True, "", ""))

    def test_a_read_back_cut_by_a_serial_error_is_not_read_again(self) -> None:
        """An I/O error on the read-back closes the port, so there is nothing to read again on: 202 at once."""
        done: int = self.connect()
        self.port.fail_at_send = done + 1
        with self.assertLogs(cn105_module.logger, level="INFO") as logs:
            with self.assertRaises(CN105UnconfirmedError) as ctx:
                self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02)])
        self.assertIn("did not answer the settings read-back", str(ctx.exception))
        self.assertTrue(self.port.closed)
        self.assertFalse(self.cn105.state.connected)
        self.assertFalse([r for r in logs.records if "reading once more" in r.getMessage()])

    def test_unconfirmed_toggle_names_the_power_it_sent(self) -> None:
        """A toggle whose two read-backs still show ON reports the OFF it sent as requested."""
        done: int = self.connect()
        self.unit.apply_after_reads = None
        with self.assertRaises(CN105UnconfirmedError) as ctx:
            self.cn105.toggle_power()
        self.assertEqual(ctx.exception.requested, {"power": "OFF"})
        self.assert_sends(
            done,
            [(START + 6.0, INFO_02), (START + 7.0, SET_POWER_OFF), (START + 8.0, INFO_02), (START + 9.0, INFO_02)],
        )


class NewLiteralTests(unittest.TestCase):
    """The frames this file works out by hand or takes from recorded data are well-formed."""

    def test_round_four_literals_carry_swicagos_checksum(self) -> None:
        """Each new literal is 22 bytes (or 22 for replies) and ends in the CN105 checksum of the bytes before it."""
        for frame in (
            ROOM_TEMP_19_5,
            STATUS_OPERATING,
            SET_TEMP_22_5_HALF,
            SET_TEMP_22_5_ONE_BYTE,
            SET_WIDE_VANE_FAR_LEFT_FLAGGED,
            SET_WIDE_VANE_LEFT_FLAGGED,
            SET_MODE_COOL_WIDE_VANE_CENTRE_FLAGGED,
            SET_WIDE_VANE_LEFT,
        ):
            with self.subTest(frame=frame.hex()):
                self.assertEqual((len(frame), frame[-1]), (22, (0xFC - sum(frame[:-1])) & 0xFF))


class SettingsFirstTests(PacingTestCase):
    """No command goes out before the agent has decoded a settings reply: it asks for one first, under the same lock."""

    def start_without_settings(self) -> int:
        """Start up while the unit leaves the first settings request unanswered.

        Returns:
            Number of transmissions so far (CONNECT and the lost 0x02).

        """
        self.unit.unanswered.append((0x42, 0x02))
        self.assertFalse(self.cn105.connect())
        self.assert_sends(0, [(START + 2.0, CONNECT_FRAME), (START + 3.0, INFO_02)])
        return len(self.port.sends)

    def test_a_command_before_any_settings_reply_asks_for_them_first(self) -> None:
        """Handshake (the link is down), 0x02, 22.5 C in the half-degree form that reply showed, the read-back."""
        done: int = self.start_without_settings()
        state: ACState = self.cn105.apply_settings(target_temp=22.5)
        self.assert_sends(
            done,
            [
                (START + 4.0, CONNECT_FRAME),
                (START + 5.0, INFO_02),
                (START + 6.0, SET_TEMP_22_5_HALF),
                (START + 7.0, INFO_02),
            ],
        )
        self.assertEqual((state.target_temp, state.connected, state.link_error), (22.5, True, ""))
        self.assert_paced()

    def test_a_one_byte_unit_gets_the_one_byte_form(self) -> None:
        """A unit whose settings reply leaves data byte 11 at 0x00 gets data byte 5 only, never both bytes."""
        self.unit.setpoint = 0x00
        self.unit.legacy_setpoint = 0x09
        done: int = self.start_without_settings()
        self.assertEqual(self.cn105.apply_settings(target_temp=22.5).target_temp, 22.5)
        self.assert_sends(
            done,
            [
                (START + 4.0, CONNECT_FRAME),
                (START + 5.0, INFO_02),
                (START + 6.0, SET_TEMP_22_5_ONE_BYTE),
                (START + 7.0, INFO_02),
            ],
        )
        self.assertEqual(self.unit.legacy_setpoint, 0x19)

    def test_no_settings_reply_means_nothing_is_sent(self) -> None:
        """The settings request goes unanswered again: no SET frame, a "command not sent" link error, the link down."""
        done: int = self.start_without_settings()
        self.unit.unanswered.append((0x42, 0x02))
        with self.assertRaises(cn105_module.CN105LinkError) as ctx:
            self.cn105.apply_settings(target_temp=25.0)
        self.assertNotIsInstance(ctx.exception, CN105UnconfirmedError)
        self.assertEqual(
            str(ctx.exception), "CN105 command not sent: No valid reply to CN105 info request 0x02 on /dev/fake-cn105"
        )
        self.assert_sends(done, [(START + 4.0, CONNECT_FRAME), (START + 5.0, INFO_02)])
        self.assertEqual((self.cn105.state.connected, self.cn105.state.target_temp), (False, 22.0))
        self.assertEqual(self.unit.setpoint, 0xAB)
        self.assertNotIn(0x41, [frame[1] for _, frame in self.port.sends])

    def test_a_toggle_whose_read_is_lost_before_any_settings_reply_sends_nothing(self) -> None:
        """The toggle's own 0x02 is the settings request: lost, and nothing decoded before, so no SET goes out."""
        done: int = self.start_without_settings()
        self.unit.unanswered.append((0x42, 0x02))
        with self.assertRaises(cn105_module.CN105LinkError) as ctx:
            self.cn105.toggle_power()
        self.assertTrue(str(ctx.exception).startswith("CN105 command not sent: No valid reply to CN105 info request"))
        self.assert_sends(done, [(START + 4.0, CONNECT_FRAME), (START + 5.0, INFO_02)])
        self.assertEqual(self.unit.power, 0x01)

    def test_a_toggle_s_answered_read_is_enough(self) -> None:
        """Before any settings reply, a toggle reads once (its own 0x02), then sends the opposite of what it read."""
        done: int = self.start_without_settings()
        self.assertEqual(self.cn105.toggle_power().power, "OFF")
        self.assert_sends(
            done,
            [
                (START + 4.0, CONNECT_FRAME),
                (START + 5.0, INFO_02),
                (START + 6.0, SET_POWER_OFF),
                (START + 7.0, INFO_02),
            ],
        )

    def test_a_silent_handshake_sends_nothing_else(self) -> None:
        """No 0x7A: neither the settings request nor the command is sent."""
        done: int = self.start_without_settings()
        self.unit.unanswered.append((0x5A, 0))
        with self.assertRaises(cn105_module.CN105LinkError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assertIn("0x7A", str(ctx.exception))
        self.assert_sends(done, [(START + 4.0, CONNECT_FRAME)])

    def test_once_the_form_is_known_a_command_does_not_read_first(self) -> None:
        """After a decoded settings reply: SET then its read-back, also after the link went down and came back."""
        done: int = self.connect()
        self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02)])
        self.unit.unanswered.append((0x42, 0x02))
        self.assertFalse(self.cn105.poll_status().connected)
        done = len(self.port.sends)
        self.cn105.apply_settings(power="OFF")
        self.assert_sends(done, [(START + 9.0, CONNECT_FRAME), (START + 10.0, SET_POWER_OFF), (START + 11.0, INFO_02)])

    def test_the_form_stays_known_after_a_serial_error_reopens_the_port(self) -> None:
        """An I/O error closes the port; the next command reopens it and sends CONNECT and SET, with no 0x02 first."""
        done: int = self.connect()
        self.port.fail_at_send = done
        self.assertFalse(self.cn105.poll_status().connected)
        self.assertTrue(self.port.closed)
        done = len(self.port.sends)
        self.assertEqual(self.cn105.apply_settings(target_temp=22.5).target_temp, 22.5)
        self.assertEqual(self.opens, [START, START + 6.0])
        self.assert_sends(
            done, [(START + 8.0, CONNECT_FRAME), (START + 9.0, SET_TEMP_22_5_HALF), (START + 10.0, INFO_02)]
        )

    def test_values_are_validated_before_the_settings_request(self) -> None:
        """A bad value raises ValueError before any frame, the settings request included."""
        done: int = self.start_without_settings()
        cases: list[dict[str, Any]] = [
            {"mode": "WARM"},
            {"power": 1},
            {"target_temp": float("nan")},
            {"wide_vane": "NA"},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=repr(kwargs)), self.assertRaises(ValueError):
                self.cn105.apply_settings(**kwargs)
        self.assertEqual(len(self.port.sends), done)


class WideVaneFlagTests(PacingTestCase):
    """A unit that reports its wide vane with the high nibble 0x8 gets bit 0x80 in a wide-vane command, as recorded."""

    def setUp(self) -> None:
        """Make the unit one that flags its wide vane (it reports 0x83 for '|')."""
        super().setUp()
        self.unit.wide_adj = True

    def test_a_flagged_unit_gets_the_flag_and_the_command_is_confirmed(self) -> None:
        """Wide vane '<<' goes out as 0x81; the unit applies it, reports 0x81, and the read-back confirms '<<'."""
        done: int = self.connect()
        self.assertEqual(self.cn105.state.wide_vane, "|")
        state: ACState = self.cn105.apply_settings(wide_vane="<<")
        self.assert_sends(done, [(START + 6.0, SET_WIDE_VANE_FAR_LEFT_FLAGGED), (START + 7.0, INFO_02)])
        self.assertEqual((state.wide_vane, state.connected, state.link_error), ("<<", True, ""))
        self.assertEqual(self.unit.wide_vane, 0x01)

    def test_the_flag_appears_and_disappears_with_the_settings_replies(self) -> None:
        """A refresh that shows 0x03 drops the flag for the next command; one that shows 0x83 again brings it back."""
        self.connect()
        self.unit.wide_adj = False
        self.cn105.poll_status()
        done: int = len(self.port.sends)
        self.cn105.apply_settings(wide_vane="<")
        self.assertEqual([frame for _, frame in self.sends_from(done)], [SET_WIDE_VANE_LEFT, INFO_02])
        self.unit.wide_adj = True
        self.unit.wide_vane = 0x03
        self.cn105.poll_status()
        done = len(self.port.sends)
        self.cn105.apply_settings(wide_vane="<")
        self.assertEqual([frame for _, frame in self.sends_from(done)], [SET_WIDE_VANE_LEFT_FLAGGED, INFO_02])

    def test_only_the_high_nibble_0x8_is_the_flag(self) -> None:
        """Replies with 0x93, 0xC3, 0x03 or 0x73 show '|' without the flag: the next wide-vane command is plain."""
        for reported in (0x93, 0xC3, 0x03, 0x73):
            with self.subTest(reported=hex(reported)):
                self.fresh()
                self.unit.wide_vane = reported
                self.connect()
                self.assertEqual(self.cn105.state.wide_vane, "|")
                done: int = len(self.port.sends)
                self.assertEqual(self.cn105.apply_settings(wide_vane="<").wide_vane, "<")
                self.assertEqual([frame for _, frame in self.sends_from(done)], [SET_WIDE_VANE_LEFT, INFO_02])

    def test_the_settings_request_before_the_first_command_decides_the_flag(self) -> None:
        """Start-up's 0x02 is lost; the request sent before the command shows 0x83, so the command carries 0x81."""
        self.unit.unanswered.append((0x42, 0x02))
        self.assertFalse(self.cn105.connect())
        done: int = len(self.port.sends)
        self.assertEqual(self.cn105.apply_settings(wide_vane="<<").wide_vane, "<<")
        self.assertEqual(
            [frame for _, frame in self.sends_from(done)],
            [CONNECT_FRAME, INFO_02, SET_WIDE_VANE_FAR_LEFT_FLAGGED, INFO_02],
        )

    def test_the_flag_together_with_other_fields(self) -> None:
        """Mode COOL and wide vane '|' in one command: the recorded flagged frame, and both fields confirmed."""
        done: int = self.connect()
        self.unit.wide_vane = 0x01
        state: ACState = self.cn105.apply_settings(mode="COOL", wide_vane="|")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL_WIDE_VANE_CENTRE_FLAGGED), (START + 7.0, INFO_02)])
        self.assertEqual((state.mode, state.wide_vane), ("COOL", "|"))

    def test_a_toggle_s_read_decides_the_flag_and_its_frame_has_none(self) -> None:
        """The unit stops flagging; the toggle's power frame is the plain one, and its reads drop the flag at once."""
        self.connect()
        self.unit.wide_adj = False
        done: int = len(self.port.sends)
        self.cn105.toggle_power()
        self.assertEqual([frame for _, frame in self.sends_from(done)], [INFO_02, SET_POWER_OFF, INFO_02])
        done = len(self.port.sends)
        self.cn105.apply_settings(wide_vane="<")
        self.assertEqual([frame for _, frame in self.sends_from(done)], [SET_WIDE_VANE_LEFT, INFO_02])

    def test_a_read_back_decides_the_flag_too(self) -> None:
        """The unit starts flagging after a mode command: that command's read-back shows 0x83, so '<<' carries 0x81."""
        self.unit.wide_adj = False
        self.connect()
        self.unit.wide_adj = True
        done: int = len(self.port.sends)
        self.cn105.apply_settings(mode="COOL")
        self.cn105.apply_settings(wide_vane="<<")
        self.assertEqual(
            [frame for _, frame in self.sends_from(done)],
            [SET_MODE_COOL, INFO_02, SET_WIDE_VANE_FAR_LEFT_FLAGGED, INFO_02],
        )


class UnansweredReadingTests(PacingTestCase):
    """Only the settings request decides the link.

    An unanswered room-temperature or compressor-status request is named and skipped.
    """

    def test_an_unanswered_room_request(self) -> None:
        """0x03 unanswered: the poll goes on to 0x06 after the read timeout, the link stays up, 23.0 C is kept."""
        done: int = self.connect()
        self.unit.room = ROOM_TEMP_19_5
        self.unit.status = STATUS_OPERATING
        self.unit.unanswered.append((0x42, 0x03))
        state: ACState = self.cn105.poll_status()
        self.assert_sends(done, [(START + 6.0, INFO_02), (START + 7.0, INFO_03), (START + 8.0, INFO_06)])
        self.assertEqual((state.connected, state.link_error, state.unanswered), (True, "", ["room_temp"]))
        self.assertEqual((state.room_temp, state.operating), (23.0, True))

    def test_an_unanswered_status_request(self) -> None:
        """0x06 unanswered: 'operating' is named and keeps its last value, while the room temperature is updated."""
        self.unit.status = STATUS_OPERATING
        done: int = self.connect()
        self.assertTrue(self.cn105.state.operating)
        self.unit.status = STATUS_IDLE
        self.unit.room = ROOM_TEMP_19_5
        self.unit.unanswered.append((0x42, 0x06))
        state: ACState = self.cn105.poll_status()
        self.assert_sends(done, [(START + 6.0, INFO_02), (START + 7.0, INFO_03), (START + 8.0, INFO_06)])
        self.assertEqual((state.connected, state.unanswered), (True, ["operating"]))
        self.assertEqual((state.room_temp, state.operating), (19.5, True))

    def test_both_unanswered(self) -> None:
        """Both named in the order asked; each costs the 1 s read timeout; the link stays up."""
        done: int = self.connect()
        self.unit.unanswered.extend([(0x42, 0x03), (0x42, 0x06)])
        state: ACState = self.cn105.poll_status()
        self.assert_sends(done, [(START + 6.0, INFO_02), (START + 7.0, INFO_03), (START + 8.0, INFO_06)])
        self.assertEqual(self.clock.now, START + 9.0)
        self.assertEqual((state.connected, state.link_error, state.unanswered), (True, "", ["room_temp", "operating"]))

    def test_an_unanswered_settings_request_stops_the_poll_and_leaves_the_list(self) -> None:
        """0x02 unanswered: the link goes down, 0x03 and 0x06 are not asked, and the list stays as it was."""
        self.connect()
        self.unit.unanswered.append((0x42, 0x03))
        self.assertEqual(self.cn105.poll_status().unanswered, ["room_temp"])
        done: int = len(self.port.sends)
        self.unit.unanswered.append((0x42, 0x02))
        state: ACState = self.cn105.poll_status()
        self.assertEqual([frame for _, frame in self.sends_from(done)], [INFO_02])
        self.assertEqual((state.connected, state.unanswered), (False, ["room_temp"]))
        self.assertIn("0x02", state.link_error)

    def test_an_answered_request_takes_its_name_off(self) -> None:
        """A poll with every request answered leaves the list empty again."""
        self.connect()
        self.unit.unanswered.append((0x42, 0x06))
        self.assertEqual(self.cn105.poll_status().unanswered, ["operating"])
        self.assertEqual(self.cn105.poll_status().unanswered, [])

    def test_both_readings_are_listed_from_start_up(self) -> None:
        """Before any refresh both names are listed; start-up's answered requests take them off, one by one."""
        self.assertEqual((self.cn105.state.unanswered, self.cn105.state.room_temp), (["room_temp", "operating"], 24.0))
        self.unit.unanswered.append((0x42, 0x06))
        self.connect()
        self.assertEqual((self.cn105.state.unanswered, self.cn105.state.room_temp), (["operating"], 23.0))

    def test_a_command_after_a_start_up_without_settings_keeps_both_listed(self) -> None:
        """Start-up's 0x02 is lost, so 0x03 and 0x06 are never asked; a command then succeeds with both still listed.

        The values beside them are the agent's placeholders (24.0 C, idle), which no reply carried; the next refresh
        asks for both and takes them off.
        """
        self.unit.room = ROOM_TEMP_19_5
        self.unit.status = STATUS_OPERATING
        self.unit.unanswered.append((0x42, 0x02))
        self.assertFalse(self.cn105.connect())
        self.assertEqual(self.cn105.state.unanswered, ["room_temp", "operating"])
        state: ACState = self.cn105.apply_settings(mode="COOL")
        self.assertEqual(
            (state.connected, state.mode, state.room_temp, state.operating, state.unanswered),
            (True, "COOL", 24.0, False, ["room_temp", "operating"]),
        )
        self.assertNotIn(INFO_03, [frame for _, frame in self.port.sends])
        state = self.cn105.poll_status()
        self.assertEqual((state.room_temp, state.operating, state.unanswered), (19.5, True, []))

    def test_a_command_after_a_refresh_lost_at_the_settings_request_keeps_the_list(self) -> None:
        """0x03 goes unanswered, the next refresh loses 0x02, and a command then succeeds: room_temp is still listed."""
        self.unit.unanswered.append((0x42, 0x03))
        self.connect()
        self.unit.unanswered.append((0x42, 0x02))
        self.assertEqual(self.cn105.poll_status().unanswered, ["room_temp"])
        state: ACState = self.cn105.apply_settings(mode="COOL")
        self.assertEqual((state.connected, state.room_temp, state.unanswered), (True, 24.0, ["room_temp"]))

    def test_a_refresh_whose_handshake_fails_leaves_the_list(self) -> None:
        """A stale link whose CONNECT goes unanswered, or a port that cannot be opened: nothing asked, list kept."""
        self.connect()
        self.unit.unanswered.append((0x42, 0x06))
        self.assertEqual(self.cn105.poll_status().unanswered, ["operating"])
        self.clock.now += 11.0
        done: int = len(self.port.sends)
        self.unit.unanswered.append((0x5A, 0))
        state: ACState = self.cn105.poll_status()
        self.assertEqual([frame for _, frame in self.sends_from(done)], [CONNECT_FRAME])
        self.assertEqual((state.connected, state.unanswered), (False, ["operating"]))
        self.assertIn("0x7A", state.link_error)
        # The port is closed by an I/O error, and the next refresh cannot open it again.
        self.port.fail_next_write = True
        self.assertFalse(self.cn105.poll_status().connected)
        with patch.dict(sys.modules, {"serial": types.SimpleNamespace(Serial=self._refuse_to_open)}):
            state = self.cn105.poll_status()
        self.assertEqual((state.connected, state.unanswered), (False, ["operating"]))
        self.assertIn("Cannot open CN105 UART", state.link_error)

    @staticmethod
    def _refuse_to_open(**kwargs: Any) -> FakePort:
        """Fail as `serial.Serial` does for a missing device.

        Args:
            **kwargs: The `serial.Serial` keyword arguments.

        Raises:
            OSError: Always.

        """
        raise OSError("no such device")

    def test_the_list_is_read_before_the_readings(self) -> None:
        """A state serialised while a refresh stores an answer never pairs the 24.0 placeholder with an empty list.

        The stand-in state below lets the refresh store the room temperature and take its name off the list just
        after the serialiser has read `room_temp`, the worst moment for a reader on another thread.
        """
        answer: dict[str, Any] = {}

        class AnsweredWhileRead(ACState):
            """An `ACState` whose first read of `room_temp` lets the refresh store an answer straight after."""

            def __getattribute__(self, name: str) -> Any:
                """Return the field, storing the answer right after the first read of `room_temp`.

                Args:
                    name: Attribute name.

                Returns:
                    The attribute's value as it was when read.

                """
                value: Any = object.__getattribute__(self, name)
                if name == "room_temp" and not answer:
                    answer["done"] = True
                    object.__setattr__(self, "room_temp", 19.5)
                    object.__setattr__(self, "unanswered", [])
                return value

        state: AnsweredWhileRead = AnsweredWhileRead(unanswered=["room_temp", "operating"])
        data: dict[str, Any] = state.to_dict()
        self.assertTrue(answer)
        # 24.0 C is 75.2 F: the Fahrenheit value is the one of the room temperature that was copied.
        self.assertEqual(
            (data["room_temp"], data["room_temp_f"], data["unanswered"]), (24.0, 75.2, ["room_temp", "operating"])
        )
        self.assertEqual(
            (state.to_dict()["room_temp"], state.to_dict()["room_temp_f"], state.to_dict()["unanswered"]),
            (19.5, 67.1, []),
        )

    def test_a_state_serialised_during_a_refresh_lists_every_placeholder(self) -> None:
        """No state serialised at a write or read of a start-up refresh shows a placeholder off the list.

        The refresh stores an answer before it takes the reading's name off the list, so a reader can see a name still
        listed beside a fresh answer, but never the 24.0 C or idle placeholder without its name. The unit answers
        23.0 C and running, so no answer equals a placeholder.
        """
        self.unit.status = STATUS_OPERATING
        port: SnapshotPort = SnapshotPort(self.unit, self.clock, self.cn105.state.to_dict)
        self.port = port
        self.connect()
        placeholders: list[str] = [
            f"{kind} {frame.hex()}: {state['room_temp']} {state['operating']} {state['unanswered']}"
            for kind, frame, state in port.snapshots
            if (state["room_temp"] == 24.0 and "room_temp" not in state["unanswered"])
            or (state["operating"] is False and "operating" not in state["unanswered"])
        ]
        self.assertEqual(placeholders, [])
        # Each request's write sees the state as the requests before it left it, and every request was read.
        self.assertEqual(
            [
                (frame, state["room_temp"], state["operating"], state["unanswered"])
                for kind, frame, state in port.snapshots
                if kind == "write"
            ],
            [
                (CONNECT_FRAME, 24.0, False, ["room_temp", "operating"]),
                (INFO_02, 24.0, False, ["room_temp", "operating"]),
                (INFO_03, 24.0, False, ["room_temp", "operating"]),
                (INFO_06, 23.0, False, ["operating"]),
            ],
        )
        self.assertEqual(
            sorted({frame for kind, frame, _ in port.snapshots if kind == "read"}),
            sorted({CONNECT_FRAME, INFO_02, INFO_03, INFO_06}),
        )
        self.assertEqual(
            (self.cn105.state.room_temp, self.cn105.state.operating, self.cn105.state.unanswered), (23.0, True, [])
        )

    def test_mock_mode_lists_nothing(self) -> None:
        """The simulator supplies both readings: its list is empty from the start and through every call."""
        simulator: MitsubishiCN105 = MitsubishiCN105(mock=True)
        self.assertEqual(simulator.state.unanswered, [])
        self.assertTrue(simulator.connect())
        simulator.apply_settings(power="ON", target_temp=25.0)
        self.assertEqual(simulator.poll_status().to_dict()["unanswered"], [])
        self.assertEqual(simulator.toggle_power().unanswered, [])

    def test_the_log_names_the_reading_by_its_card_name(self) -> None:
        """An unanswered status request is logged as "compressor status (0x06)", the name the card uses."""
        self.connect()
        self.unit.unanswered.append((0x42, 0x06))
        with self.assertLogs(cn105_module.logger, level="INFO") as logs:
            self.cn105.poll_status()
        self.assertIn(
            "CN105 compressor status (0x06) request on /dev/fake-cn105 got no valid reply; that reading keeps its last "
            "value and is listed as unanswered",
            [record.getMessage() for record in logs.records],
        )

    def test_the_next_request_follows_the_usual_handshake_rule(self) -> None:
        """No handshake right after (the 0x02 reply is 3 s old); one after more than 10 s without a valid frame."""
        done: int = self.connect()
        self.unit.unanswered.extend([(0x42, 0x03), (0x42, 0x06)])
        self.cn105.poll_status()
        self.cn105.apply_settings(mode="COOL")
        self.cn105.poll_status()
        self.assert_sends(
            done,
            [
                (START + 6.0, INFO_02),
                (START + 7.0, INFO_03),
                (START + 8.0, INFO_06),
                (START + 9.0, SET_MODE_COOL),
                (START + 10.0, INFO_02),
                (START + 11.0, INFO_02),
                (START + 12.0, INFO_03),
                (START + 13.0, INFO_06),
            ],
        )
        self.clock.now += 11.0
        done = len(self.port.sends)
        self.cn105.poll_status()
        self.assertEqual([frame for _, frame in self.sends_from(done)], [CONNECT_FRAME, INFO_02, INFO_03, INFO_06])

    def test_a_wrong_reply_to_the_room_request_counts_as_unanswered(self) -> None:
        """A status frame in answer to 0x03 is not a room temperature: named, link up, nothing decoded from it."""
        self.unit.status = STATUS_OPERATING
        self.connect()
        self.unit.room = STATUS_IDLE
        self.unit.status = STATUS_OPERATING
        state: ACState = self.cn105.poll_status()
        self.assertEqual(
            (state.connected, state.unanswered, state.room_temp, state.operating), (True, ["room_temp"], 23.0, True)
        )

    def test_a_serial_error_still_marks_the_link_down(self) -> None:
        """An I/O error on 0x03 closes the port: link down, 0x03 listed, 0x06 not asked; the next poll reopens."""
        done: int = self.connect()
        self.port.fail_at_send = done + 1
        state: ACState = self.cn105.poll_status()
        self.assert_sends(done, [(START + 6.0, INFO_02), (START + 7.0, INFO_03)])
        self.assertTrue(self.port.closed)
        self.assertEqual((state.connected, state.unanswered), (False, ["room_temp"]))
        self.assertEqual(state.link_error, "No valid reply to CN105 info request 0x03 on /dev/fake-cn105")
        done = len(self.port.sends)
        self.assertTrue(self.cn105.poll_status().connected)
        self.assertEqual(self.opens, [START, START + 7.0])
        self.assert_sends(
            done,
            [(START + 9.0, CONNECT_FRAME), (START + 10.0, INFO_02), (START + 11.0, INFO_03), (START + 12.0, INFO_06)],
        )
        self.assertEqual(self.cn105.state.unanswered, [])

    def test_start_up_with_an_unanswered_room_request(self) -> None:
        """Connected at start-up although 0x03 went unanswered; the room temperature is still the 24.0 default."""
        self.unit.unanswered.append((0x42, 0x03))
        self.assertTrue(self.cn105.connect())
        self.assertEqual((self.cn105.state.unanswered, self.cn105.state.room_temp), (["room_temp"], 24.0))

    def test_commands_leave_the_list_alone(self) -> None:
        """The list describes the most recent poll: a command and a toggle neither add to it nor empty it."""
        self.connect()
        self.unit.unanswered.append((0x42, 0x03))
        self.cn105.poll_status()
        self.cn105.apply_settings(mode="COOL")
        self.cn105.toggle_power()
        self.assertEqual(self.cn105.state.unanswered, ["room_temp"])

    def test_the_new_field_is_in_the_state_dictionary(self) -> None:
        """`to_dict()` carries `unanswered` (a copy), empty by default."""
        self.assertEqual(ACState().to_dict()["unanswered"], [])
        self.connect()
        self.unit.unanswered.append((0x42, 0x06))
        data: dict[str, Any] = self.cn105.poll_status().to_dict()
        self.assertEqual(data["unanswered"], ["operating"])
        data["unanswered"].append("room_temp")
        self.assertEqual(self.cn105.state.unanswered, ["operating"])


class ErrorAnswerTests(PacingTestCase):
    """A 0x61 with response code 0xFF is read back like any other answer and judged by what the unit then reports."""

    def setUp(self) -> None:
        """Make the unit answer every command with response code 0xFF."""
        super().setUp()
        self.unit.ack = bytes([0xFF]) + bytes(15)

    def test_shown_by_the_read_back_counts_as_applied(self) -> None:
        """The read-back shows COOL: the call succeeds, with a warning that names the response code."""
        done: int = self.connect()
        with self.assertLogs(cn105_module.logger, level="WARNING") as logs:
            state: ACState = self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02)])
        self.assertEqual((state.mode, state.connected, state.link_error), ("COOL", True, ""))
        messages: list[str] = [record.getMessage() for record in logs.records]
        self.assertTrue(any("response code 0xFF" in m and "counts as applied" in m for m in messages), messages)

    def test_an_answer_whose_only_data_byte_is_0xff_is_the_error_code(self) -> None:
        """`fc 61 01 30 01 ff 6e` (one data byte): judged by the read-back like the 16-byte answer, not taken as OK."""
        frame: bytes = reference_frame(0x61, bytes([0xFF]))
        self.assertEqual(frame.hex(), "fc61013001ff6e")
        self.unit.ack = bytes([0xFF])
        done: int = self.connect()
        self.unit.apply_after_reads = None
        with self.assertRaises(cn105_module.CN105CommandRejectedError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])
        self.assertIn("response code 0xFF (error)", str(ctx.exception))
        self.unit.apply_after_reads = 0
        with self.assertLogs(cn105_module.logger, level="WARNING") as logs:
            self.assertEqual(self.cn105.apply_settings(mode="COOL").mode, "COOL")
        messages: list[str] = [record.getMessage() for record in logs.records]
        self.assertTrue(any("response code 0xFF" in m and "counts as applied" in m for m in messages), messages)

    def test_shown_by_the_second_read_back_counts_as_applied(self) -> None:
        """The first read-back still shows HEAT, the second COOL: success after two reads."""
        done: int = self.connect()
        self.unit.apply_after_reads = 1
        self.assertEqual(self.cn105.apply_settings(mode="COOL").mode, "COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])

    def test_other_settings_after_two_read_backs_are_a_rejection(self) -> None:
        """HEAT after both reads: CN105CommandRejectedError naming the code and the read-back; the link stays up."""
        done: int = self.connect()
        self.unit.apply_after_reads = None
        self.notified.clear()
        with self.assertRaises(cn105_module.CN105CommandRejectedError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])
        self.assertEqual(
            str(ctx.exception),
            "CN105 command answered with an error: the indoor unit answered it with response code 0xFF (error), and "
            "after 2 settings read-backs (0x02) on /dev/fake-cn105 it still reports mode HEAT (requested COOL)",
        )
        state: ACState = self.cn105.state
        self.assertEqual((state.mode, state.connected, state.link_error), ("HEAT", True, ""))
        self.assertEqual(self.notified, ["ON"])

    def test_no_read_back_is_a_rejection_with_the_link_down(self) -> None:
        """Neither read answered: rejected, saying so; the link goes down and the next request handshakes."""
        done: int = self.connect()
        self.unit.unanswered.extend([(0x42, 0x02), (0x42, 0x02)])
        with self.assertRaises(cn105_module.CN105CommandRejectedError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assert_sends(done, [(START + 6.0, SET_MODE_COOL), (START + 7.0, INFO_02), (START + 8.0, INFO_02)])
        expected_reason: str = (
            "The indoor unit answered the last command with response code 0xFF (error) on /dev/fake-cn105 and did "
            "not answer the settings read-back (0x02); whether it applied the command is unknown, so refresh before "
            "retrying"
        )
        self.assertEqual(str(ctx.exception), f"CN105 command answered with an error: {expected_reason}")
        self.assertEqual((self.cn105.state.connected, self.cn105.state.link_error), (False, expected_reason))
        self.assertEqual(self.cn105.state.mode, "HEAT")
        done = len(self.port.sends)
        self.cn105.poll_status()
        self.assertEqual(self.sends_from(done)[0][1], CONNECT_FRAME)

    def test_other_settings_then_no_reply(self) -> None:
        """HEAT in the first read, nothing in the second: the message names what the answered read showed."""
        done: int = self.connect()
        self.unit.ignored_flags = 0x02
        self.port.lose_reply_at_send = done + 2
        with self.assertRaises(cn105_module.CN105CommandRejectedError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assertIn(
            "response code 0xFF (error) on /dev/fake-cn105, answered a settings read-back (0x02) with mode HEAT "
            "(requested COOL) but not the next one; whether it applied the command is unknown",
            str(ctx.exception),
        )
        self.assertFalse(self.cn105.state.connected)

    def test_no_reply_then_other_settings(self) -> None:
        """Nothing in the first read, HEAT in the second: one answered read-back is counted, the link stays up."""
        self.connect()
        self.unit.ignored_flags = 0x02
        self.unit.unanswered.append((0x42, 0x02))
        with self.assertRaises(cn105_module.CN105CommandRejectedError) as ctx:
            self.cn105.apply_settings(mode="COOL")
        self.assertIn(
            "and only 1 of 2 settings read-backs (0x02) on /dev/fake-cn105 got a reply, and the last reply reports "
            "mode HEAT (requested COOL)",
            str(ctx.exception),
        )
        self.assertTrue(self.cn105.state.connected)

    def test_a_wide_vane_the_unit_does_not_report_is_a_rejection(self) -> None:
        """Only an unreported wide vane is left: rejected after one read, saying the read-back cannot show it."""
        self.unit.reports_wide_vane = False
        done: int = self.connect()
        with self.assertRaises(cn105_module.CN105CommandRejectedError) as ctx:
            self.cn105.apply_settings(wide_vane="<<")
        self.assert_sends(done, [(START + 6.0, SET_WIDE_VANE_FAR_LEFT), (START + 7.0, INFO_02)])
        self.assertEqual(
            str(ctx.exception),
            "CN105 command answered with an error: the indoor unit answered it with response code 0xFF (error) on "
            "/dev/fake-cn105; this unit does not report its wide vane, so the read-back cannot show whether it was "
            "applied",
        )
        done = len(self.port.sends)
        with self.assertRaises(cn105_module.CN105CommandRejectedError) as ctx:
            self.cn105.apply_settings(mode="COOL", wide_vane="|")
        self.assertIn(
            "(error) on /dev/fake-cn105, and its settings read-back (0x02) shows the other settings; this unit does "
            "not report its wide vane",
            str(ctx.exception),
        )
        self.assertEqual(self.cn105.state.mode, "COOL")
        self.assertEqual(len(self.port.sends) - done, 2)

    def test_other_response_codes_are_acknowledgements(self) -> None:
        """Code 0x01, and a 0x61 without data, are ordinary acknowledgements (no warning about an error code)."""
        for ack in (bytes([0x01]) + bytes(15), b""):
            with self.subTest(ack=ack.hex()):
                self.fresh()
                self.unit.ack = ack
                self.connect()
                with self.assertNoLogs(cn105_module.logger, level="WARNING"):
                    self.assertEqual(self.cn105.apply_settings(mode="COOL").mode, "COOL")

    def test_a_toggle_answered_with_the_error_code(self) -> None:
        """A toggle the unit does not apply is rejected the same way; one it applies counts as applied."""
        self.connect()
        self.unit.apply_after_reads = None
        with self.assertRaises(cn105_module.CN105CommandRejectedError) as ctx:
            self.cn105.toggle_power()
        self.assertIn("still reports power ON (requested OFF)", str(ctx.exception))
        self.unit.apply_after_reads = 0
        self.assertEqual(self.cn105.toggle_power().power, "OFF")


class MockModeTests(PacingTestCase):
    """The simulator never waits: it has no UART to pace."""

    def test_simulator_never_waits(self) -> None:
        """Connect, polls, commands and toggles in mock mode: no sleep, no time passes, no port is opened."""
        sim: MitsubishiCN105 = MitsubishiCN105(mock=True)
        self.assertTrue(sim.connect())
        for _ in range(3):
            sim.poll_status()
            sim.apply_settings(power="ON", mode="COOL", target_temp=23.5)
        sim.toggle_power()
        sim.toggle_power()
        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual(self.clock.now, START)
        self.assertEqual(self.opens, [])


class AgentTestCase(PacingTestCase):
    """Shared fixture for the HTTP tests: a hardware-mode agent on the fake unit, with a recording LED."""

    def setUp(self) -> None:
        """Add a recording gpiozero LED with instant blinks, and record restarts instead of performing them."""
        super().setUp()
        self.led_calls: list[str] = []
        gpiozero: types.ModuleType = types.ModuleType("gpiozero")
        gpiozero.__dict__["LED"] = lambda pin: RecordingLED(pin, self.led_calls)
        self.enterContext(patch.dict(sys.modules, {"gpiozero": gpiozero}))
        for name in ("LED_TEST_ON_SECONDS", "LED_TEST_OFF_SECONDS", "ACTIVITY_PULSE_SECONDS"):
            self.enterContext(patch.object(gpio_controller, name, 0.0))
        self.enterContext(patch.object(ota, "_restart_process", lambda: None, create=True))

    def start_agent(self) -> str:
        """Start a hardware-mode agent on a free local port.

        Returns:
            The agent's base URL.

        """
        tmp_dir: str = self.enterContext(tempfile.TemporaryDirectory())
        server, runtime = create_server(
            host="127.0.0.1", port=0, serial_port="/dev/fake-cn105", mock=False, ota_target_dir=Path(tmp_dir)
        )
        self.runtime = runtime
        thread: threading.Thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    @staticmethod
    def request(url: str, body: Optional[dict[str, Any]] = None, timeout: float = 3.0) -> tuple[int, dict[str, Any]]:
        """Send a GET (no body) or a JSON POST and return the status and decoded body.

        Args:
            url: Full URL.
            body: JSON object for a POST, or None for a GET.
            timeout: Socket timeout in seconds.

        Returns:
            Tuple of HTTP status and parsed JSON.

        """
        data: Optional[bytes] = None if body is None else json.dumps(body).encode("utf-8")
        headers: dict[str, str] = {} if body is None else {"Content-Type": "application/json"}
        req: Request = Request(url, data=data, headers=headers, method="GET" if body is None else "POST")
        try:
            with urlopen(req, timeout=timeout) as resp:  # nosec B310
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))


class AgentPacingTests(AgentTestCase):
    """Over HTTP: cached replies and the LED test are served while a command waits out its gap."""

    def test_cached_replies_and_the_led_test_are_served_during_a_pacing_wait(self) -> None:
        """While a command holds the CN105 lock in its 1 s wait, health, cached state and the LED test answer."""
        base: str = self.start_agent()
        self.assertTrue(self.runtime.cn105.state.connected)
        sent_before: int = len(self.port.sends)
        gate: threading.Event = threading.Event()
        self.addCleanup(gate.set)
        self.clock.gate = gate
        result: dict[str, Any] = {}

        def command() -> None:
            """Send a mode change, which must first wait out the gap after start-up's last frame."""
            result["reply"] = self.request(base + "/api/state", {"mode": "COOL"}, timeout=10.0)

        worker: threading.Thread = threading.Thread(target=command, daemon=True)
        worker.start()
        self.assertTrue(self.clock.sleeping.wait(5.0), "the command never reached its pacing wait")

        status, health = self.request(base + "/api/health")
        self.assertEqual((status, health["connected"]), (200, True))
        status, cached = self.request(base + "/api/state")
        self.assertEqual((status, cached["state"]["mode"]), (200, "HEAT"))
        status, led = self.request(base + "/api/led/test", {})
        self.assertEqual((status, led["driven"], led["blinks"]), (200, True, 3))
        self.assertTrue(worker.is_alive(), "the command should still be waiting")
        self.assertEqual(len(self.port.sends), sent_before, "nothing may be sent during the wait")

        gate.set()
        worker.join(5.0)
        self.assertFalse(worker.is_alive())
        status, payload = result["reply"]
        self.assertEqual((status, payload["state"]["mode"]), (200, "COOL"))
        self.assertEqual(self.sends_from(sent_before)[0][1], SET_MODE_COOL)
        self.assert_paced()

    def test_command_the_unit_never_shows_is_202_with_the_link_up(self) -> None:
        """Two read-backs that still show ON: HTTP 202, applied and not confirmed, the unit's own settings shown."""
        base: str = self.start_agent()
        self.unit.apply_after_reads = None
        status, payload = self.request(base + "/api/state", {"power": "OFF"})
        self.assertEqual(status, 202)
        self.assertEqual(
            (payload["applied"], payload["confirmed"], payload["requested"]), (True, False, {"power": "OFF"})
        )
        self.assertEqual((payload["unconfirmed"], payload["unreported"]), (["power"], []))
        self.assertIn("power ON (requested OFF)", payload["error"])
        self.assertEqual((payload["state"]["power"], payload["state"]["connected"]), ("ON", True))
        self.assertEqual([frame for _, frame in self.port.sends[-3:]], [SET_POWER_OFF, INFO_02, INFO_02])
        self.assert_paced()

    def test_wide_vane_the_unit_does_not_report_is_202_saying_so(self) -> None:
        """HTTP 202 naming the wide vane as unreported, after one read-back; the state shows it as not reported."""
        self.unit.reports_wide_vane = False
        base: str = self.start_agent()
        status, payload = self.request(base + "/api/state", {"wide_vane": "<<"})
        self.assertEqual(status, 202)
        self.assertEqual(
            (payload["applied"], payload["confirmed"], payload["unconfirmed"], payload["unreported"]),
            (True, False, ["wide_vane"], ["wide_vane"]),
        )
        self.assertIn("sent; this unit does not report its wide vane", payload["error"])
        self.assertNotIn("refresh", payload["error"])
        self.assertEqual((payload["state"]["wide_vane"], payload["state"]["connected"]), ("", True))
        self.assertEqual([frame for _, frame in self.port.sends[-2:]], [SET_WIDE_VANE_FAR_LEFT, INFO_02])


class AgentRoundFourHTTPTests(AgentTestCase):
    """Over HTTP: the unanswered readings in the state, the 0xFF answer's outcomes, and the settings asked for first."""

    def test_the_state_names_unanswered_readings(self) -> None:
        """A refresh whose 0x03 and 0x06 go unanswered: 200, link up, both named; the cached state says the same."""
        base: str = self.start_agent()
        status, payload = self.request(base + "/api/state")
        self.assertEqual((status, payload["state"]["unanswered"]), (200, []))
        self.unit.unanswered.extend([(0x42, 0x03), (0x42, 0x06)])
        status, payload = self.request(base + "/api/state?refresh=1")
        self.assertEqual(status, 200)
        self.assertEqual(
            (payload["state"]["connected"], payload["state"]["link_error"], payload["state"]["unanswered"]),
            (True, "", ["room_temp", "operating"]),
        )
        self.assertEqual(self.request(base + "/api/state")[1]["state"]["unanswered"], ["room_temp", "operating"])
        status, health = self.request(base + "/api/health")
        self.assertEqual((status, health["connected"]), (200, True))
        self.assertEqual(self.request(base + "/api/state?refresh=1")[1]["state"]["unanswered"], [])

    def test_the_error_code_outcomes(self) -> None:
        """0xFF and the read-back shows the change: 200. Shows other settings: 502 with the code and what it showed."""
        base: str = self.start_agent()
        self.unit.ack = bytes([0xFF]) + bytes(15)
        status, payload = self.request(base + "/api/state", {"mode": "COOL"})
        self.assertEqual((status, payload["state"]["mode"]), (200, "COOL"))
        self.unit.apply_after_reads = None
        status, payload = self.request(base + "/api/state", {"mode": "DRY"})
        self.assertEqual(status, 502)
        self.assertEqual(
            payload["error"],
            "CN105 command answered with an error: the indoor unit answered it with response code 0xFF (error), and "
            "after 2 settings read-backs (0x02) on /dev/fake-cn105 it still reports mode COOL (requested DRY)",
        )
        self.assertEqual((payload["state"]["mode"], payload["state"]["connected"]), ("COOL", True))
        status, payload = self.request(base + "/api/toggle", {})
        self.assertEqual(status, 502)
        self.assertIn("still reports power ON (requested OFF)", payload["error"])

    def test_a_command_before_any_settings_reply(self) -> None:
        """Start-up's 0x02 lost: a command asks for the settings first (200); asked again without a reply, 503."""
        self.unit.unanswered.append((0x42, 0x02))
        base: str = self.start_agent()
        self.assertFalse(self.request(base + "/api/health")[1]["connected"])
        done: int = len(self.port.sends)
        status, payload = self.request(base + "/api/state", {"target_temp": 22.5})
        self.assertEqual((status, payload["state"]["target_temp"]), (200, 22.5))
        self.assertEqual(
            [frame for _, frame in self.sends_from(done)], [CONNECT_FRAME, INFO_02, SET_TEMP_22_5_HALF, INFO_02]
        )
        # 0x03 and 0x06 were never asked: the 200's state lists both beside the agent's placeholders.
        self.assertEqual(
            (payload["state"]["connected"], payload["state"]["room_temp"], payload["state"]["unanswered"]),
            (True, 24.0, ["room_temp", "operating"]),
        )


class RestartWaitTests(AgentTestCase):
    """A restart (restart_agent or an OTA push) waits for a CN105 transaction in progress before the process ends."""

    def setUp(self) -> None:
        """Start the agent, watch its CN105 lock, and record the restart's pause and the restart itself."""
        super().setUp()
        self.base: str = self.start_agent()
        self.events: list[str] = []
        self.lock: WatchedLock = WatchedLock(self.events)
        # Swapped while no transaction runs: start-up has finished.
        self.enterContext(patch.object(self.runtime.cn105, "_lock", self.lock))
        self.restarted: threading.Event = threading.Event()

        def record_restart() -> None:
            """Record the restart and how many frames had been sent by then."""
            self.events.append(f"restart after {len(self.port.sends)} frames")
            self.restarted.set()

        def record_pause(seconds: float) -> None:
            """Record the pause before the restart instead of waiting.

            Args:
                seconds: Requested pause.

            """
            self.events.append(f"pause {seconds:g}")

        self.enterContext(patch.object(ota, "_restart_process", record_restart))
        self.enterContext(patch.object(ota, "time", types.SimpleNamespace(sleep=record_pause)))

    def restart_during_a_command(self, trigger: tuple[str, dict[str, Any]]) -> None:
        """Hold a command in its pacing wait, ask for a restart, and check it happens only after the read-back.

        Args:
            trigger: Path and JSON body of the request that restarts the agent.

        """
        sent_before: int = len(self.port.sends)
        gate: threading.Event = threading.Event()
        self.addCleanup(gate.set)
        self.clock.gate = gate
        result: dict[str, Any] = {}
        worker: threading.Thread = threading.Thread(
            target=lambda: result.update(reply=self.request(self.base + "/api/state", {"mode": "COOL"}, timeout=10.0)),
            daemon=True,
        )
        worker.start()
        self.assertTrue(self.clock.sleeping.wait(5.0), "the command never reached its pacing wait")

        status, body = self.request(self.base + trigger[0], trigger[1])
        self.assertEqual((status, body["restarting"]), (200, True))
        self.assertTrue(self.lock.waiting.wait(5.0), "the restart never waited for the CN105 lock")
        self.assertFalse(self.restarted.is_set(), "the restart did not wait for the command")
        self.assertEqual(self.events, [f"wait {RESTART_WAIT:g}"])

        gate.set()
        worker.join(5.0)
        self.assertTrue(self.restarted.wait(5.0), "the restart never happened")
        status, payload = result["reply"]
        self.assertEqual((status, payload["state"]["mode"]), (200, "COOL"))
        frames: list[bytes] = [frame for _, frame in self.sends_from(sent_before)]
        self.assertEqual(frames, [SET_MODE_COOL, INFO_02])
        self.assertEqual(
            self.events,
            [f"wait {RESTART_WAIT:g}", "held", f"pause {RESTART_DELAY:g}", f"restart after {sent_before + 2} frames"],
        )

    def test_restart_agent_waits_for_a_command_in_progress(self) -> None:
        """`restart_agent` during a command: the process ends only after the command's read-back."""
        self.restart_during_a_command(("/api/system/action", {"action": "restart_agent"}))

    def test_ota_restart_waits_for_a_command_in_progress(self) -> None:
        """An OTA push with restart during a command: the process ends only after the command's read-back."""
        self.restart_during_a_command(("/api/ota/update", {"files": {"__init__.py": '"""x."""\n'}, "restart": True}))

    def test_restart_goes_ahead_when_the_wait_runs_out(self) -> None:
        """A transaction still running after the 15 s bound does not stop the restart; the journal says so."""

        @contextlib.contextmanager
        def still_busy(timeout: float) -> Generator[bool, None, None]:
            """Stand in for `hold_idle` when the wait has run out.

            Args:
                timeout: The bound the restart asked for.

            Yields:
                False, as `hold_idle` does when a transaction is still running.

            """
            self.events.append(f"wait {timeout:g}")
            yield False

        with self.assertLogs(ota.logger, level="WARNING") as logs:
            ota.schedule_self_restart(hold_cn105=still_busy)
            self.assertTrue(self.restarted.wait(5.0), "the restart never happened")
        self.assertEqual(self.events[0], f"wait {RESTART_WAIT:g}")
        self.assertTrue(self.events[-1].startswith("restart"))
        self.assertIn("still running after 15 s", logs.output[0])


class HoldIdleTests(PacingTestCase):
    """`MitsubishiCN105.hold_idle` itself, on a real lock and a real (short) wait."""

    def test_a_wait_that_runs_out_leaves_the_running_transactions_lock_alone(self) -> None:
        """A held lock: False after the bound, and still held by its owner afterwards; a free lock: True, then free."""
        lock: Any = self.cn105._lock
        owner_has_it: threading.Event = threading.Event()
        let_go: threading.Event = threading.Event()

        def owner() -> None:
            """Hold the CN105 lock, as a running transaction does, until told to let go."""
            with lock:
                owner_has_it.set()
                let_go.wait(5.0)

        holder: threading.Thread = threading.Thread(target=owner, daemon=True)
        holder.start()
        self.assertTrue(owner_has_it.wait(5.0))
        try:
            with self.cn105.hold_idle(0.05) as idle:
                self.assertFalse(idle)
            self.assertTrue(lock.locked(), "hold_idle released a lock it never acquired")
        finally:
            let_go.set()
            holder.join(5.0)
        self.assertFalse(lock.locked())
        with self.cn105.hold_idle(0.05) as idle:
            self.assertTrue(idle)
            self.assertTrue(lock.locked(), "no transaction may start inside the block")
        self.assertFalse(lock.locked(), "the block's end lets transactions start again")


if __name__ == "__main__":
    unittest.main()
