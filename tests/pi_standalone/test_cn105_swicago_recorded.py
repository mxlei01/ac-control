"""The Pi agent against the frames and values recorded by running SwiCago/HeatPump's library.

`tests/data/swicago/` holds what SwiCago/HeatPump's library (commit `dc898d5`, unchanged) wrote and decoded when it
was run against a simulated indoor unit on 2026-12-04; its README says how, what each file holds, and why the
harness that recorded them is not in this repository. The data is recorded output, not code.

This test drives the agent as the WebUI drives it, on a fake serial port and a fake clock:

- start-up: `AgentRuntime` calls `MitsubishiCN105.connect()` (the handshake, then a refresh);
- Refresh Status: `GET /api/state?refresh=1` calls `poll_status()`;
- a command: `POST /api/state` with the settings to change calls `apply_settings(...)` with them; a request without
  any setting is answered HTTP 400 and sends nothing.

It drives the agent with the WebUI's calls, not its timing: every command here follows start-up within 10 s, so none
is preceded by the handshake a stale link adds on the Pi (CONNECT, SET, then the read-back); the set frame's bytes do
not depend on it.

It asserts the recorded bytes and values case by case. Where the agent differs from SwiCago on purpose
(`docs/hardware/cn105-wiring.md`, "Where the agent still differs from SwiCago's library"), each class of cases is
asserted by its own rule, and the number of cases in each class is typed here as a literal. Those numbers were worked
out from the recorded data alone (its bytes and SwiCago's values), never with the agent's code, so a change in the
agent's behaviour cannot hide in a class. `HTTPPathTests` sends some of the recorded cases through the agent's real
HTTP server, to show that this path writes the same bytes as the controller calls in the rest of the file.

The unit on the other side of the fake port is this file's test double, and what it assumes is stated here because
some outcomes rest on it. It answers with the recorded frames and applies a set frame to its settings reply: the flags
of data byte 1 take power from data byte 3 (0x01), mode from 4 (0x02), the temperature (0x04) into the setpoint byte
the frame carried (data byte 11 from data byte 14 when that is not zero, otherwise data byte 5 from data byte 5,
leaving the other setpoint byte as it was), fan from 6 (0x08) and vane from 7 (0x10); flag 0x01 of data byte 2 takes
the wide vane's low nibble from data byte 13. So by default it honours bit 0x10 (a half degree) in data byte 5 of a
one-byte unit; whether a real one-byte unit does is open (`docs/hardware/cn105-wiring.md`, "What only a real unit can
settle"), and with `keeps_whole_degrees` set the same double drops that bit, as a unit that keeps whole degrees would.
The recording harness's simulated unit rebuilt both setpoint bytes from one setpoint, so this double is the stricter
of the two.

What this file does not pin, because every case starts a fresh agent with one refresh and no clock is asserted, the
neighbouring tests do: the wide-vane flag and the setpoint form changing between replies, the pacing, and the list of
unanswered readings across refreshes (`test_cn105_pacing.py`); replies of another known kind and the power toggle
(`test_cn105_link.py`); every field of a command over HTTP (`tests/test_webui_agent_e2e.py`).

Run with `python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import collections
import dataclasses
import functools
import json
import logging
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent import cn105 as cn105_module  # noqa: E402
from ac_control.rpi_agent import gpio_controller, ota  # noqa: E402
from ac_control.rpi_agent.cn105 import ACState, MitsubishiCN105, build_info_request_packet  # noqa: E402
from ac_control.rpi_agent.server import create_server  # noqa: E402

DATA_DIR: Path = Path(__file__).resolve().parents[1] / "data" / "swicago"
PORT_NAME: str = "/dev/fake-cn105"
# The recorded fields in the order of the set-frame file, and the name each has in a POST /api/state body.
FIELDS: tuple[str, ...] = ("power", "mode", "temp", "fan", "vane", "wide_vane")
POST_NAMES: dict[str, str] = {
    "power": "power",
    "mode": "mode",
    "temp": "target_temp",
    "fan": "fan_speed",
    "vane": "vane",
    "wide_vane": "wide_vane",
}

# How many recorded cases each file holds, and how many fall in each class. Worked out from the data alone.
CONNECT_CASES: int = 9
INFO_REQUESTS: int = 6
SET_FRAME_CASES: int = 5906
SET_FRAME_CLASSES: dict[str, int] = {
    "the same bytes as SwiCago": 4926,
    "a half degree on a unit that reports the one-byte form": 718,
    "nothing differs": 262,
}
# Of the set frames, those SwiCago wrote with bit 0x80 in the wide-vane byte (data byte 13).
SET_FRAMES_WITH_THE_WIDE_VANE_FLAG: int = 575
# Of the "nothing differs" cases, those of a single-field group: the dashboard's lit chip still sends that field.
SET_FRAMES_WITH_A_VALUE_THE_UNIT_ALREADY_HAS: int = 202
REPLY_CASES: int = 3199
REPLY_CLASSES: dict[str, int] = {
    "a request the agent never sends (0x04, 0x05, 0x09)": 8,
    "both decode the first frame": 2884,
    "several frames, the first one the kind asked for": 3,
    "shorter than the agent accepts": 21,
    "quirk: a frame of another kind taken as the answer": 10,
    "quirk: a bad first frame skipped for a later one": 1,
    "quirk: a length byte one more than the bytes sent": 1,
    "neither decodes it": 271,
}
# Within "both decode the first frame": the cases of each documented difference, and two classes that pin rules both
# sides share (the i-see bit on a mode both know, the wide-vane flag both report).
VALUE_CLASSES: dict[str, int] = {
    "power byte outside the table": 254,
    "mode byte outside the table": 247,
    "fan byte outside the table": 250,
    "vane byte outside the table": 249,
    "wide-vane byte 0x00": 2,
    "wide-vane low nibble outside the table": 143,
    "half-degree setpoint byte without bit 0x80": 127,
    "one-byte setpoint outside SwiCago's table": 240,
    "one-byte room temperature outside SwiCago's table": 224,
    "i-see bit on a mode both know": 5,
    "wide-vane flag reported": 16,
}
ACK_CASES: int = 9

# The bytes each table knows (data bytes 3, 4, 6, 7 and the low nibble of 10 of a settings reply).
POWER_BYTES: frozenset[int] = frozenset({0x00, 0x01})
MODE_BYTES: frozenset[int] = frozenset({0x01, 0x02, 0x03, 0x07, 0x08})
FAN_BYTES: frozenset[int] = frozenset({0x00, 0x01, 0x02, 0x03, 0x05, 0x06})
VANE_BYTES: frozenset[int] = frozenset({0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x07})
WIDE_VANE_NIBBLES: frozenset[int] = frozenset({0x01, 0x02, 0x03, 0x04, 0x05, 0x08, 0x0C})
# The first entry of each of SwiCago's tables, which it reports for a byte its table does not hold.
SWICAGO_FALLBACK: dict[str, str] = {"power": "OFF", "mode": "HEAT", "fan": "AUTO", "vane": "AUTO", "wide_vane": "<<"}
# SwiCago's one-byte setpoint for a byte outside 0x00-0x0F, and its one-byte room temperature beyond 0x1F.
SWICAGO_SETPOINT_FALLBACK: float = 31.0
SWICAGO_ROOM_FALLBACK: float = 10.0

# The settings the agent holds before each recorded reply is read: none of them is one of SwiCago's fallbacks, so a
# kept value shows. Worked out by hand in the settings-reply layout: ON (data byte 3), DRY (4), 30.5 C in both forms
# (5: 31 - 30 + 0x10; 11: 0x80 + 61), fan "3" (6: 0x05), vane "4" (7: 0x04), wide vane ">>" (10: 0x05).
BASELINE: dict[str, Any] = {
    "power": "ON",
    "mode": "DRY",
    "target_temp": 30.5,
    "fan_speed": "3",
    "vane": "4",
    "wide_vane": ">>",
    "room_temp": 30.0,
    "operating": True,
}
BASELINE_SETTINGS_DATA: bytes = bytes.fromhex("02000001021105040000" + "05bd" + "00" * 4)
# Room 30.0 C (data byte 3: 30 - 10; data byte 6: 0x80 + 60) and operating (status data byte 4 = 1).
BASELINE_ROOM_DATA: bytes = bytes.fromhex("03000014" + "0000bc" + "00" * 9)
BASELINE_STATUS_DATA: bytes = bytes.fromhex("0600000001" + "00" * 11)
# What the agent's state says after a request it could not decode.
LINK_ERROR_NO_SETTINGS: str = f"No valid reply to CN105 info request 0x02 on {PORT_NAME}"
# The command that shows which setpoint form and wide-vane flag the agent took from a settings reply: 22.5 C is
# data byte 14 = 0xAD in the half-degree form or data byte 5 = 0x19 in the one-byte form; wide vane "<<" is data
# byte 13 = 0x01, or 0x81 with the flag.
PROBE: dict[str, Any] = {"target_temp": 22.5, "wide_vane": "<<"}

# The agent's outcome for each recorded answer to a set frame (power OFF from ON): when the unit applies the command,
# and when it ignores it, with the read-backs (0x02) the agent sends after the set frame. HTTP: "returned" 200,
# CN105UnconfirmedError 202, CN105CommandRejectedError 502 (response code 0xFF, judged by the read-back since 0.1.6),
# CN105LinkError 503.
ACK_OUTCOMES: dict[str, tuple[tuple[str, int], tuple[str, int]]] = {
    "3199": (("returned", 1), ("CN105UnconfirmedError", 2)),
    "3200": (("returned", 1), ("CN105CommandRejectedError", 2)),
    "3201": (("returned", 1), ("CN105UnconfirmedError", 2)),
    "3202": (("returned", 1), ("CN105UnconfirmedError", 2)),
    "3203": (("CN105LinkError", 0), ("CN105LinkError", 0)),
    "3204": (("CN105LinkError", 0), ("CN105LinkError", 0)),
    "3205": (("CN105LinkError", 0), ("CN105LinkError", 0)),
    "3206": (("CN105LinkError", 0), ("CN105LinkError", 0)),
    "3207": (("returned", 1), ("CN105UnconfirmedError", 2)),
}
# Whether the agent started at a speed has its link up after start-up, for each recorded connect case and each speed
# SwiCago tried in it.
CONNECT_OUTCOMES: dict[tuple[str, int], bool] = {
    ("reply_ok", 2400): True,
    ("no_reply", 2400): False,
    ("no_reply", 9600): False,
    ("reply_only_at_9600", 2400): False,
    ("reply_only_at_9600", 9600): True,
    ("ack_bad_checksum", 2400): False,
    ("ack_bad_checksum", 9600): False,
    ("settings_frame_instead", 2400): False,
    ("settings_frame_instead", 9600): False,
    ("noise_then_ack", 2400): True,
    ("ack_length_0", 2400): True,
    ("ack_other_data", 2400): True,
    ("explicit_2400_no_reply", 2400): False,
}
# Where the agent at its default speed, 2400, ends otherwise than SwiCago's connect(): SwiCago tries 9600 by itself;
# the agent is started at 9600 instead (`--baud 9600`).
CONNECT_DIFFERENCES_AT_2400: frozenset[str] = frozenset({"reply_only_at_9600"})


def data_rows(name: str, width: int) -> list[list[str]]:
    """Read the data lines of one recorded file (lines starting with `#` are comments; cells are tab-separated).

    Args:
        name: File name in `tests/data/swicago/`.
        width: Number of cells on every data line.

    Returns:
        The cells of each data line, in file order.

    """
    found: list[list[str]] = []
    for line in (DATA_DIR / name).read_text("utf-8").splitlines():
        if line.startswith("#"):
            continue
        cells: list[str] = line.split("\t")
        if len(cells) != width:
            raise AssertionError(f"{name}: expected {width} cells, got {len(cells)}: {line!r}")
        found.append(cells)
    return found


@functools.cache
def connect_rows() -> tuple[tuple[str, ...], ...]:
    """Return `connect.txt`: case, call, returned, speed, framing, frame written, reply.

    Returns:
        The rows.

    """
    return tuple(tuple(cells) for cells in data_rows("connect.txt", 7))


@functools.cache
def info_frames() -> tuple[bytes, ...]:
    """Return the six info requests of `info_requests.txt`, by SwiCago's poll position.

    Returns:
        The frames.

    """
    rows: list[list[str]] = data_rows("info_requests.txt", 2)
    if [cells[0] for cells in rows] != [str(position) for position in range(len(rows))]:
        raise AssertionError("info_requests.txt is not in poll order")
    return tuple(bytes.fromhex(cells[1]) for cells in rows)


@functools.cache
def set_frame_rows() -> tuple[tuple[str, ...], ...]:
    """Return `set_frames.txt`.

    Returns:
        The rows.

    """
    return tuple(tuple(cells) for cells in data_rows("set_frames.txt", 18))


@functools.cache
def change_frames() -> dict[tuple[str, str, str, str], bytes]:
    """Return the frame SwiCago wrote for a change of one field to a value, in each single-field group.

    Returns:
        (group, form, flag, wanted value of the group's field) -> the frame, from the cases where that field
        changed to that value from another one; every such case of a key holds the same frame.

    """
    found: dict[tuple[str, str, str, str], set[str]] = collections.defaultdict(set)
    for row in set_frame_rows():
        group, form, flag = row[1:4]
        if group.startswith("single:"):
            index: int = FIELDS.index(group.split(":", 1)[1])
            if row[4 + index] != row[10 + index]:
                found[(group, form, flag, row[10 + index])].add(row[17])
    several: dict[tuple[str, str, str, str], set[str]] = {
        key: frames for key, frames in found.items() if len(frames) > 1
    }
    if several:
        raise AssertionError(f"SwiCago wrote different frames for one change: {several}")
    return {key: bytes.fromhex(frames.pop()) for key, frames in found.items()}


@functools.cache
def reply_rows() -> tuple[tuple[str, ...], ...]:
    """Return `replies.txt`.

    Returns:
        The rows.

    """
    return tuple(tuple(cells) for cells in data_rows("replies.txt", 17))


@functools.cache
def ack_rows() -> tuple[tuple[str, ...], ...]:
    """Return `acks.txt`.

    Returns:
        The rows.

    """
    return tuple(tuple(cells) for cells in data_rows("acks.txt", 13))


def recorded_connect_frame() -> bytes:
    """Return the CONNECT frame SwiCago wrote (the same in every recorded case).

    Returns:
        The frame.

    """
    frames: set[str] = {row[5] for row in connect_rows()}
    if len(frames) != 1:
        raise AssertionError(f"SwiCago wrote different CONNECT frames: {frames}")
    return bytes.fromhex(frames.pop())


def recorded_connect_ack() -> bytes:
    """Return the unit's answer to CONNECT in the recorded case `reply_ok`.

    Returns:
        The frame.

    """
    return bytes.fromhex(next(row[6] for row in connect_rows() if row[0] == "reply_ok"))


def recorded_set_ack() -> bytes:
    """Return the unit's `0x61` answer with response code 0x00 (acknowledgement case 3199).

    Returns:
        The frame.

    """
    return bytes.fromhex(next(row[2] for row in ack_rows() if row[0] == "3199"))


def number(text: str) -> int | float:
    """Read a recorded number: an int unless it has a point.

    Args:
        text: The cell.

    Returns:
        The number.

    """
    return float(text) if "." in text else int(text)


def checksum(frame_without_checksum: bytes) -> int:
    """Return CN105's checksum (0xFC minus the sum of the bytes, kept to its low byte), independently of the agent.

    Args:
        frame_without_checksum: Every byte before the checksum.

    Returns:
        The checksum byte.

    """
    return (0xFC - sum(frame_without_checksum)) & 0xFF


def reply_frame(data: bytes) -> bytes:
    """Wrap reply data in a `0x62` frame with its checksum.

    Args:
        data: The data bytes.

    Returns:
        The frame.

    """
    body: bytes = bytes([0xFC, 0x62, 0x01, 0x30, len(data)]) + data
    return body + bytes([checksum(body)])


def first_frame(stream: bytes) -> tuple[bytes, bool]:
    """Return the first frame of a stream as CN105's framing defines it, and whether it is complete and valid.

    The frame starts at the first `0xFC`; its fifth byte gives the number of data bytes; a valid frame has `0x01 0x30`
    as its third and fourth bytes, all its bytes, and a correct checksum.

    Args:
        stream: The bytes the unit sent.

    Returns:
        The frame (possibly cut short) and whether it is valid.

    """
    start: int = stream.find(0xFC)
    if start < 0:
        return b"", False
    if len(stream) - start < 5:
        return stream[start:], False
    frame: bytes = stream[start : start + 6 + stream[start + 4]]
    valid: bool = len(frame) == 6 + frame[4] and frame[2:4] == b"\x01\x30" and frame[-1] == checksum(frame[:-1])
    return frame, valid


def with_half_degree_bit(frame: bytes) -> bytes:
    """Return a set frame with bit 0x10 added to data byte 5 (frame byte 10) and its checksum worked out again.

    Args:
        frame: A set frame.

    Returns:
        The frame the agent writes for a half degree on a unit that reports the one-byte form, from SwiCago's.

    """
    body: bytearray = bytearray(frame[:-1])
    body[10] |= 0x10
    return bytes(body) + bytes([checksum(bytes(body))])


def one_byte_setpoint(byte: int) -> float:
    """Return the setpoint of the one-byte form as the mUART notes give it: 31 - low nibble, + 0.5 with bit 0x10.

    Args:
        byte: Data byte 5 of a settings reply.

    Returns:
        Degrees C.

    """
    return 31 - (byte & 0x0F) + (0.5 if byte & 0x10 else 0.0)


class FakeTime:
    """Stand-in for the `time` module inside `cn105.py`: a monotonic clock that moves only when told to."""

    def __init__(self) -> None:
        """Start the clock at 1000 s."""
        self.now: float = 1000.0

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
        """Advance the clock instead of sleeping.

        Args:
            seconds: Requested sleep.

        """
        self.now += seconds


class RecordedUnit:
    """The indoor unit on the fake port: it answers with recorded frames and applies set frames to its settings."""

    def __init__(self, settings: bytes, room: bytes, status: bytes) -> None:
        """Start with the given replies, answering CONNECT with the recorded acknowledgement at 2400 baud.

        Args:
            settings: Its `0x62`/`0x02` settings reply.
            room: Its `0x62`/`0x03` room-temperature reply.
            status: Its `0x62`/`0x06` compressor-status reply.

        """
        self.settings: bytearray = bytearray(settings)
        self.room: bytes = room
        self.status: bytes = status
        # Its answer to CONNECT at each speed; at a speed not listed it answers nothing at all.
        self.connect_answers: dict[int, bytes] = {2400: recorded_connect_ack()}
        # Answers to the next info request of a subtype, each used once, instead of the replies above.
        self.answer_once: dict[int, bytes] = {}
        # Its answer to a set frame (empty: none), and whether it applies the frame.
        self.set_answer: bytes = recorded_set_ack()
        self.applies_sets: bool = True
        # Whether it drops bit 0x10 (a half degree) of data byte 5 when it takes the one-byte setpoint.
        self.keeps_whole_degrees: bool = False

    def respond(self, frame: bytes, speed: int) -> bytes:
        """Return the unit's answer to one frame written at one speed.

        Args:
            frame: The frame.
            speed: The port's speed.

        Returns:
            The answer's bytes; empty for none.

        """
        if speed not in self.connect_answers:
            return b""
        if frame[1] == 0x5A:
            return self.connect_answers[speed]
        if frame[1] == 0x42:
            subtype: int = frame[5]
            if subtype in self.answer_once:
                return self.answer_once.pop(subtype)
            return {0x02: bytes(self.settings), 0x03: self.room, 0x06: self.status}.get(subtype, b"")
        if frame[1] == 0x41:
            if self.applies_sets:
                self._apply(frame[5:-1])
            return self.set_answer
        return b""

    def _apply(self, data: bytes) -> None:
        """Apply a set frame's data to the settings reply (the module docstring says what this assumes).

        Args:
            data: The set frame's data bytes.

        """
        settings: bytearray = self.settings
        if data[1] & 0x01:
            settings[5 + 3] = data[3]
        if data[1] & 0x02:
            settings[5 + 4] = data[4]
        if data[1] & 0x04:
            if data[14]:
                settings[5 + 11] = data[14]
            else:
                settings[5 + 5] = data[5] & ~0x10 if self.keeps_whole_degrees else data[5]
        if data[1] & 0x08:
            settings[5 + 6] = data[6]
        if data[1] & 0x10:
            settings[5 + 7] = data[7]
        if data[2] & 0x01:
            settings[5 + 10] = (settings[5 + 10] & 0xF0) | (data[13] & 0x0F)
        settings[-1] = checksum(bytes(settings[:-1]))


class FakePort:
    """`serial.Serial` stand-in: records each frame written and serves the unit's answer to it."""

    def __init__(self, unit: RecordedUnit, clock: FakeTime, baudrate: int) -> None:
        """Wire the port to the unit and the clock.

        Args:
            unit: The unit that answers.
            clock: The fake clock.
            baudrate: The speed the agent opened the port at.

        """
        self.unit: RecordedUnit = unit
        self.clock: FakeTime = clock
        self.baudrate: int = baudrate
        self.writes: list[bytes] = []
        self.rx: bytearray = bytearray()

    def reset_input_buffer(self) -> None:
        """Discard unread bytes, as pyserial does."""
        self.rx.clear()

    def write(self, data: bytes) -> int:
        """Record the frame and queue the unit's answer.

        Args:
            data: The frame.

        Returns:
            Number of bytes written.

        """
        self.writes.append(bytes(data))
        self.rx.extend(self.unit.respond(bytes(data), self.baudrate))
        return len(data)

    def flush(self) -> None:
        """Do nothing; writes complete at once."""

    def read(self, size: int = 1) -> bytes:
        """Return up to `size` queued bytes; with none queued, let the 1 s read timeout pass and return nothing.

        Args:
            size: Maximum number of bytes.

        Returns:
            The bytes read.

        """
        if not self.rx:
            self.clock.now += 1.0
            return b""
        chunk: bytes = bytes(self.rx[:size])
        del self.rx[:size]
        return chunk

    def close(self) -> None:
        """Do nothing."""


class RecordedDataTestCase(unittest.TestCase):
    """Shared fixture: the fake clock and `serial` module, and agents on recorded units."""

    def setUp(self) -> None:
        """Install the fake clock and `serial` module and quieten the agent's log (thousands of link-down lines)."""
        self.clock: FakeTime = FakeTime()
        self.enterContext(patch.object(cn105_module, "time", self.clock))
        self.unit: Optional[RecordedUnit] = None
        self.port: Optional[FakePort] = None
        self.opened: list[dict[str, Any]] = []
        serial_module: types.SimpleNamespace = types.SimpleNamespace(
            EIGHTBITS=8, PARITY_EVEN="E", STOPBITS_ONE=1, Serial=self._open
        )
        self.enterContext(patch.dict(sys.modules, {"serial": serial_module}))
        self.enterContext(patch.object(cn105_module.logger, "disabled", True))

    def _open(self, **kwargs: Any) -> FakePort:
        """Open a fake port on the current unit, recording the settings the agent asked for.

        Args:
            **kwargs: The `serial.Serial` keyword arguments.

        Returns:
            The port.

        """
        if self.unit is None:
            raise AssertionError("no unit is set up")
        self.opened.append(dict(kwargs))
        self.port = FakePort(self.unit, self.clock, kwargs["baudrate"])
        return self.port

    def agent(self, unit: RecordedUnit, baudrate: int = 2400) -> MitsubishiCN105:
        """Return a hardware-mode controller on a new fake port to the unit (opened by its start-up).

        Args:
            unit: The unit.
            baudrate: The speed the agent is started with.

        Returns:
            The controller, not yet started.

        """
        self.unit = unit
        self.port = None
        self.opened = []
        return MitsubishiCN105(serial_port=PORT_NAME, baudrate=baudrate, mock=False)

    def writes(self) -> list[bytes]:
        """Return the frames written on the current port so far.

        Returns:
            The frames.

        """
        return [] if self.port is None else list(self.port.writes)

    @staticmethod
    def post_state(controller: MitsubishiCN105, changes: dict[str, Any]) -> str:
        """Send a command as `POST /api/state` does, and name its outcome.

        Args:
            controller: The agent's controller.
            changes: The settings to change, by their names in the request body.

        Returns:
            `returned`, or the name of the exception the agent raised.

        """
        try:
            controller.apply_settings(**changes)
        except Exception as exc:
            return type(exc).__name__
        return "returned"

    def baseline_unit(self) -> RecordedUnit:
        """Return a unit that reports the baseline settings, room temperature and status.

        Returns:
            The unit.

        """
        return RecordedUnit(
            reply_frame(BASELINE_SETTINGS_DATA), reply_frame(BASELINE_ROOM_DATA), reply_frame(BASELINE_STATUS_DATA)
        )


class ConnectAndInfoTests(RecordedDataTestCase):
    """The connect frame, the serial settings, the handshake's outcome and the six info requests."""

    def test_the_connect_frame_serial_settings_and_handshake_outcome(self) -> None:
        """For each speed SwiCago tried, the agent started at it writes SwiCago's CONNECT at SwiCago's framing."""
        rows: tuple[tuple[str, ...], ...] = connect_rows()
        cases: dict[str, list[tuple[str, ...]]] = collections.defaultdict(list)
        for row in rows:
            cases[row[0]].append(row)
        self.assertEqual(len(cases), CONNECT_CASES)
        self.assertEqual(recorded_connect_frame(), bytes.fromhex("fc5a013002ca01a8"))
        outcomes: dict[tuple[str, int], bool] = {}
        for case, steps in cases.items():
            for _, _, _, speed_text, framing, written, reply in steps:
                speed: int = int(speed_text)
                unit: RecordedUnit = self.baseline_unit()
                # The unit answers CONNECT at this speed as recorded, and then the info requests; where the recorded
                # unit did not answer, it answers nothing at all.
                unit.connect_answers = {} if reply == "-" else {speed: bytes.fromhex(reply)}
                controller: MitsubishiCN105 = self.agent(unit, baudrate=speed)
                controller.connect()
                with self.subTest(case=case, speed=speed):
                    self.assertEqual(len(self.opened), 1, "the agent opens the port once and never changes speed")
                    opened: dict[str, Any] = self.opened[0]
                    self.assertEqual(
                        (opened["baudrate"], f"{opened['bytesize']}{opened['parity']}{opened['stopbits']}"),
                        (speed, framing),
                    )
                    self.assertEqual(self.writes()[0], bytes.fromhex(written))
                outcomes[(case, speed)] = controller.state.connected
        self.assertEqual(outcomes, CONNECT_OUTCOMES)
        swicago: dict[str, bool] = {case: steps[0][2] == "1" for case, steps in cases.items()}
        # SwiCago's connect() succeeds exactly where the agent started at one of the speeds it tried does.
        self.assertEqual(
            swicago, {case: any(outcomes[(case, int(step[3]))] for step in steps) for case, steps in cases.items()}
        )
        self.assertEqual(
            {case for case, connected in swicago.items() if outcomes[(case, 2400)] != connected},
            CONNECT_DIFFERENCES_AT_2400,
        )

    def test_the_six_info_requests(self) -> None:
        """Start-up asks 0x02, 0x03 and 0x06 with SwiCago's first three frames; its builder makes all six alike."""
        frames: tuple[bytes, ...] = info_frames()
        self.assertEqual(len(frames), INFO_REQUESTS)
        self.assertEqual([frame[5] for frame in frames], [0x02, 0x03, 0x06, 0x04, 0x05, 0x09])
        for frame in frames:
            self.assertEqual(build_info_request_packet(frame[5]), frame)
        controller: MitsubishiCN105 = self.agent(self.baseline_unit())
        self.assertTrue(controller.connect())
        self.assertEqual(self.writes(), [recorded_connect_frame(), *frames[:3]])
        controller.poll_status()
        self.assertEqual(self.writes()[4:], list(frames[:3]))


class SetFrameTests(RecordedDataTestCase):
    """Every recorded set frame: after the unit has reported its settings, a command with the fields that differ.

    Where nothing differs in a single-field case, the command sends that field anyway, as the dashboard's lit chip
    does.
    """

    def test_every_recorded_set_frame(self) -> None:
        """The agent writes SwiCago's bytes, apart from the documented classes, each checked by its rule and counted."""
        self.check_every_set_frame(settings_lost_at_start_up=False)

    def test_every_recorded_set_frame_when_start_up_missed_the_settings_reply(self) -> None:
        """Start-up's settings request goes unanswered: the command first asks for the settings, then writes the same.

        SwiCago, asked before it has read a settings reply, writes the one-byte form at once (recorded in one of the
        conversations `tests/data/swicago/` leaves out); the agent asks for the settings first (since 0.1.6), so its
        frame is the one SwiCago writes once it knows the unit's form.
        """
        self.check_every_set_frame(settings_lost_at_start_up=True)

    def check_every_set_frame(self, settings_lost_at_start_up: bool) -> None:
        """Run every recorded set-frame case through start-up and a command, and check the frames written.

        Args:
            settings_lost_at_start_up: Whether the unit leaves the start-up settings request unanswered (the link is
                then down and the command first sends CONNECT and a settings request).

        """
        info_02: bytes = info_frames()[0]
        before: list[bytes] = [recorded_connect_frame(), info_02] if settings_lost_at_start_up else []
        empty_frame: bytes = bytes.fromhex("fc41013010" + "01" + "00" * 15 + "7d")
        classes: collections.Counter[str] = collections.Counter()
        flagged: int = 0
        already_has: int = 0
        problems: list[str] = []
        for row in set_frame_rows():
            case, group, form, flag = row[:4]
            reported: dict[str, str] = dict(zip(FIELDS, row[4:10]))
            wanted: dict[str, str] = dict(zip(FIELDS, row[10:16]))
            reply: bytes = bytes.fromhex(row[16])
            swicago: bytes = bytes.fromhex(row[17])
            flagged += bool(swicago[5 + 13] & 0x80)
            changes: dict[str, Any] = {
                POST_NAMES[name]: number(wanted[name]) if name == "temp" else wanted[name]
                for name in FIELDS
                if wanted[name] != reported[name]
            }
            already_set: bool = not changes
            if already_set:
                # SwiCago's update() wrote a frame with no flag and no value. A POST /api/state without a setting is
                # answered 400 and sends nothing (HTTPPathTests), but the dashboard's lit chip sends its field with
                # the value the unit already has; that is checked below for every single-field case.
                classes["nothing differs"] += 1
                if swicago != empty_frame:
                    problems.append(f"case {case}: SwiCago wrote {swicago.hex()} with nothing to change")
                if not group.startswith("single:"):
                    continue
                already_has += 1
                field: str = group.split(":", 1)[1]
                changes = {POST_NAMES[field]: number(wanted[field]) if field == "temp" else wanted[field]}
                # SwiCago wrote no frame for it; the agent writes the one SwiCago wrote for a change to that value.
                swicago = change_frames()[(group, form, flag, wanted[field])]
            unit: RecordedUnit = RecordedUnit(reply, reply_frame(BASELINE_ROOM_DATA), reply_frame(BASELINE_STATUS_DATA))
            if settings_lost_at_start_up:
                unit.answer_once[0x02] = b""
            controller: MitsubishiCN105 = self.agent(unit)
            controller.connect()
            started: int = len(self.writes())
            outcome: str = self.post_state(controller, changes)
            frames: list[bytes] = self.writes()[started:]
            if frames[: len(before)] != before:
                problems.append(f"case {case}: before the set frame {[f.hex() for f in frames[: len(before)]]}")
            frames = frames[len(before) :]
            agent: bytes = frames[0] if frames else b""
            if already_set:
                # "A value the unit already has": the agent sends the field's flag and value, SwiCago's frame for a
                # change to that value (same group, form and flag), and reads the settings back once.
                if agent != swicago:
                    problems.append(f"case {case}: agent {agent.hex()}, SwiCago for that change {swicago.hex()}")
            elif form == "one_byte" and "target_temp" in changes and changes["target_temp"] % 1 == 0.5:
                # The agent keeps the half degree with bit 0x10 in data byte 5 (frame byte 10), as mitsi.py and the
                # mUART notes do; SwiCago drops it. Everything else is SwiCago's, and the checksum follows. The
                # outcome below ("returned") rests on this file's unit honouring that bit; a unit that keeps whole
                # degrees answers otherwise (test_the_half_degree_cases_on_a_unit_that_keeps_whole_degrees).
                classes["a half degree on a unit that reports the one-byte form"] += 1
                differ: list[int] = [
                    index
                    for index in range(max(len(agent), len(swicago)))
                    if agent[index : index + 1] != swicago[index : index + 1]
                ]
                if differ != [10, 21] or swicago[10] & 0x10 or agent != with_half_degree_bit(swicago):
                    problems.append(f"case {case}: agent {agent.hex()}, SwiCago {swicago.hex()}")
            else:
                classes["the same bytes as SwiCago"] += 1
                if agent != swicago:
                    problems.append(f"case {case}: agent {agent.hex()}, SwiCago {swicago.hex()}")
            if frames[1:] != [info_02] or outcome != "returned":
                problems.append(f"case {case}: after the set frame {[f.hex() for f in frames[1:]]}, {outcome}")
        self.assertEqual(problems[:10], [], f"{len(problems)} cases break their rule; the first ten are shown")
        self.assertEqual(sum(classes.values()), SET_FRAME_CASES)
        self.assertEqual(dict(classes), SET_FRAME_CLASSES)
        self.assertEqual(flagged, SET_FRAMES_WITH_THE_WIDE_VANE_FLAG)
        self.assertEqual(already_has, SET_FRAMES_WITH_A_VALUE_THE_UNIT_ALREADY_HAS)

    def test_the_half_degree_cases_on_a_unit_that_keeps_whole_degrees(self) -> None:
        """A one-byte unit that drops the half degree: each case is applied but not confirmed, after two read-backs.

        The frame is the agent's (SwiCago's with bit 0x10, checked above); the unit takes the whole degree, so both
        settings read-backs show another setpoint than the one asked for. The agent then answers as for any command
        the unit acknowledged but does not show (HTTP 202), with the link up.
        """
        info_02: bytes = info_frames()[0]
        outcomes: collections.Counter[tuple[str, int, bool]] = collections.Counter()
        problems: list[str] = []
        for row in set_frame_rows():
            reported: dict[str, str] = dict(zip(FIELDS, row[4:10]))
            wanted: dict[str, str] = dict(zip(FIELDS, row[10:16]))
            if row[2] != "one_byte" or wanted["temp"] == reported["temp"] or not wanted["temp"].endswith(".5"):
                continue
            changes: dict[str, Any] = {
                POST_NAMES[name]: number(wanted[name]) if name == "temp" else wanted[name]
                for name in FIELDS
                if wanted[name] != reported[name]
            }
            unit: RecordedUnit = RecordedUnit(
                bytes.fromhex(row[16]), reply_frame(BASELINE_ROOM_DATA), reply_frame(BASELINE_STATUS_DATA)
            )
            unit.keeps_whole_degrees = True
            controller: MitsubishiCN105 = self.agent(unit)
            controller.connect()
            started: int = len(self.writes())
            outcome: str = self.post_state(controller, changes)
            frames: list[bytes] = self.writes()[started:]
            if frames[0] != with_half_degree_bit(bytes.fromhex(row[17])):
                problems.append(f"case {row[0]}: agent {frames[0].hex()}, SwiCago {row[17]}")
            read_backs: int = len(frames[1:]) if frames[1:] == [info_02] * len(frames[1:]) else -1
            outcomes[(outcome, read_backs, controller.state.connected)] += 1
        self.assertEqual(problems[:10], [], f"{len(problems)} cases break their rule; the first ten are shown")
        self.assertEqual(
            dict(outcomes),
            {
                ("CN105UnconfirmedError", 2, True): SET_FRAME_CLASSES[
                    "a half degree on a unit that reports the one-byte form"
                ]
            },
        )


class ReplyTests(RecordedDataTestCase):
    """Every recorded reply stream to a request the agent sends, read by a refresh as Refresh Status does."""

    def refresh_with(self, request: int, stream: bytes) -> tuple[ACState, Optional[bytes]]:
        """Start an agent on the baseline unit, then refresh with the unit answering one request with the stream.

        Args:
            request: The info subtype the stream answers.
            stream: The recorded bytes.

        Returns:
            The agent's state after the refresh, and, after a settings stream the agent accepted, the set frame of
            the probe command that shows the setpoint form and wide-vane flag it took from the stream.

        """
        unit: RecordedUnit = self.baseline_unit()
        controller: MitsubishiCN105 = self.agent(unit)
        controller.connect()
        unit.answer_once[request] = stream
        controller.poll_status()
        # A copy: the probe command below changes the controller's state.
        state: ACState = dataclasses.replace(controller.state, unanswered=list(controller.state.unanswered))
        if request != 0x02 or not state.connected:
            return state, None
        started: int = len(self.writes())
        unit.set_answer = b""
        self.post_state(controller, dict(PROBE))
        sets: list[bytes] = [frame for frame in self.writes()[started:] if frame[1] == 0x41]
        return state, sets[0] if len(sets) == 1 else b""

    def test_every_recorded_reply(self) -> None:
        """Each value both decode is equal, apart from the documented classes, each checked by its rule and counted."""
        rows: tuple[tuple[str, ...], ...] = reply_rows()
        by_stream: dict[str, tuple[str, ...]] = {}
        for row in rows:
            by_stream.setdefault(row[3], row)
        classes: collections.Counter[str] = collections.Counter()
        values: collections.Counter[str] = collections.Counter()
        problems: list[str] = []
        for row in rows:
            case, _, request_text, stream_text, reads_text = row[:5]
            request: int = int(request_text, 16)
            if request not in (0x02, 0x03, 0x06):
                classes["a request the agent never sends (0x04, 0x05, 0x09)"] += 1
                continue
            stream: bytes = b"" if stream_text == "-" else bytes.fromhex(stream_text)
            reads: list[str] = [] if reads_text == "-" else reads_text.split(",")
            kind: str = {0x02: "settings", 0x03: "room", 0x06: "status"}[request]
            frame, valid = first_frame(stream)
            asked: bool = valid and frame[1] == 0x62 and frame[4] >= 1 and frame[5] == request
            state, probe = self.refresh_with(request, stream)
            accepted: bool = state.connected and not state.unanswered
            where: str = f"case {case}"
            if asked and frame[4] >= {0x02: 12, 0x03: 7, 0x06: 5}[request]:
                if not accepted or reads[0] != kind:
                    problems.append(f"{where}: accepted {accepted}, SwiCago read {reads}")
                    continue
                if len(reads) > 1:
                    # SwiCago reads every frame in the stream (the last one wins); the agent reads only the first,
                    # so it holds what SwiCago decodes from that frame alone (recorded as a case of its own).
                    classes["several frames, the first one the kind asked for"] += 1
                    alone: Optional[tuple[str, ...]] = by_stream.get(frame.hex())
                    if alone is None:
                        problems.append(f"{where}: no recorded case holds its first frame alone")
                        continue
                    problems += self.compare_values(request, frame, state, probe, alone, collections.Counter(), where)
                    continue
                classes["both decode the first frame"] += 1
                problems += self.compare_values(request, frame, state, probe, row, values, where)
                continue
            if asked:
                classes["shorter than the agent accepts"] += 1
                swicago_ok: bool = reads == [kind]
            elif any(read != "fail" for read in reads):
                if reads[0] in ("functions", "set_ack", "connect"):
                    classes["quirk: a frame of another kind taken as the answer"] += 1
                elif reads[0] == "fail":
                    classes["quirk: a bad first frame skipped for a later one"] += 1
                elif len(frame) == 5 + frame[4]:
                    classes["quirk: a length byte one more than the bytes sent"] += 1
                else:
                    problems.append(f"{where}: unclassified, SwiCago read {reads}")
                swicago_ok = True
            else:
                classes["neither decodes it"] += 1
                swicago_ok = True
            # The agent does not decode it: a settings request without a valid reply takes the link down; a
            # room-temperature or compressor-status request without one is named as unanswered with the link up.
            # Every reading keeps its value.
            expected_link: tuple[bool, str, list[str]] = {
                0x02: (False, LINK_ERROR_NO_SETTINGS, []),
                0x03: (True, "", ["room_temp"]),
                0x06: (True, "", ["operating"]),
            }[request]
            kept: dict[str, Any] = {name: getattr(state, name) for name in BASELINE}
            if not swicago_ok or (state.connected, state.link_error, state.unanswered) != expected_link:
                problems.append(f"{where}: SwiCago read {reads}; agent {state.connected} {state.unanswered}")
            if kept != BASELINE:
                problems.append(f"{where}: the agent changed {kept} from a reply it did not decode")
        self.assertEqual(problems[:10], [], f"{len(problems)} cases break their rule; the first ten are shown")
        self.assertEqual(sum(classes.values()), REPLY_CASES)
        self.assertEqual(dict(classes), REPLY_CLASSES)
        self.assertEqual(dict(values), VALUE_CLASSES)

    def compare_values(
        self,
        request: int,
        frame: bytes,
        state: ACState,
        probe: Optional[bytes],
        recorded: tuple[str, ...],
        classes: collections.Counter[str],
        where: str,
    ) -> list[str]:
        """Compare what the agent decoded from a frame with SwiCago's recorded values, counting the classes.

        Args:
            request: The info subtype.
            frame: The frame the agent read.
            state: The agent's state after reading it.
            probe: The probe command's set frame (settings only).
            recorded: The recorded row whose SwiCago values apply.
            classes: Counts of the documented classes, updated here.
            where: The case, for messages.

        Returns:
            A description of each value that breaks its rule.

        """
        data: bytes = frame[5:-1]
        problems: list[str] = []
        (power, mode, temperature, fan, vane, wide, i_see, half_form, wide_flag, room, operating) = recorded[5:16]
        if request == 0x03:
            if data[6] == 0x00 and data[3] > 0x1F:
                classes["one-byte room temperature outside SwiCago's table"] += 1
                expected_room: tuple[float, float] = (SWICAGO_ROOM_FALLBACK, float(data[3] + 10))
            else:
                expected_room = (float(number(room)), float(number(room)))
            if (float(number(room)), state.room_temp) != expected_room:
                problems.append(f"{where}: room SwiCago {room}, agent {state.room_temp}")
            return problems
        if request == 0x06:
            if state.operating != (operating == "1"):
                problems.append(f"{where}: operating SwiCago {operating}, agent {state.operating}")
            return problems
        mode_byte: int = data[4] - 0x08 if data[4] > 0x08 else data[4]
        for name, agent_name, byte, known, swicago_value in (
            ("power", "power", data[3], POWER_BYTES, power),
            ("mode", "mode", mode_byte, MODE_BYTES, mode),
            ("fan", "fan_speed", data[6], FAN_BYTES, fan),
            ("vane", "vane", data[7], VANE_BYTES, vane),
        ):
            agent_value: Any = getattr(state, agent_name)
            if byte in known:
                if agent_value != swicago_value:
                    problems.append(f"{where}: {name} SwiCago {swicago_value}, agent {agent_value}")
                continue
            # SwiCago reports its table's first entry; the agent keeps the value it had.
            classes[f"{name} byte outside the table"] += 1
            if (swicago_value, agent_value) != (SWICAGO_FALLBACK[name], BASELINE[agent_name]):
                problems.append(f"{where}: {name} SwiCago {swicago_value}, agent {agent_value}")
        if data[4] > 0x08 and mode_byte in MODE_BYTES:
            classes["i-see bit on a mode both know"] += 1
            if i_see != "1":
                problems.append(f"{where}: SwiCago does not report i-see for mode byte {data[4]:#04x}")
        if data[10] == 0x00:
            # The unit does not report its wide vane: the agent says so; SwiCago reports its first entry.
            classes["wide-vane byte 0x00"] += 1
            expected_wide: tuple[str, str] = (SWICAGO_FALLBACK["wide_vane"], "")
        elif data[10] & 0x0F not in WIDE_VANE_NIBBLES:
            classes["wide-vane low nibble outside the table"] += 1
            expected_wide = (SWICAGO_FALLBACK["wide_vane"], BASELINE["wide_vane"])
        else:
            expected_wide = (wide, wide)
        if (wide, state.wide_vane) != expected_wide:
            problems.append(f"{where}: wide vane SwiCago {wide}, agent {state.wide_vane}")
        if 0x01 <= data[11] <= 0x7F:
            # SwiCago takes any non-zero data byte 11 as the half-degree form; the agent needs bit 0x80 and reads
            # the one-byte form from data byte 5 instead.
            classes["half-degree setpoint byte without bit 0x80"] += 1
            expected_temp: tuple[float, bool, float, bool] = (
                (data[11] - 128) / 2,
                True,
                one_byte_setpoint(data[5]),
                False,
            )
        elif data[11] == 0x00 and data[5] > 0x0F:
            # SwiCago's one-byte table holds 0x00-0x0F only; the agent reads bit 0x10 as a half degree.
            classes["one-byte setpoint outside SwiCago's table"] += 1
            expected_temp = (SWICAGO_SETPOINT_FALLBACK, False, one_byte_setpoint(data[5]), False)
        else:
            expected_temp = (float(number(temperature)), half_form == "1", float(number(temperature)), half_form == "1")
        if (data[10] & 0xF0) == 0x80:
            # Both take the high nibble 0x8 as the flag to send back (checked below for every reply).
            classes["wide-vane flag reported"] += 1
        probe_form: Optional[bool] = None
        probe_flag: Optional[bool] = None
        if probe is not None and len(probe) == 22:
            probe_form = {(0x00, 0xAD): True, (0x19, 0x00): False}.get((probe[5 + 5], probe[5 + 14]))
            probe_flag = {0x01: False, 0x81: True}.get(probe[5 + 13])
        actual_temp: tuple[float, bool, float, Optional[bool]] = (
            float(number(temperature)),
            half_form == "1",
            state.target_temp,
            probe_form,
        )
        if actual_temp != expected_temp:
            problems.append(f"{where}: setpoint and form (SwiCago, agent) {actual_temp}, expected {expected_temp}")
        if probe_flag != (wide_flag == "1"):
            problems.append(f"{where}: wide-vane flag SwiCago {wide_flag}, agent {probe_flag}")
        return problems


class AcknowledgementTests(RecordedDataTestCase):
    """Each recorded answer to a set frame, with the agent's outcome when the unit applies the command and when not."""

    def test_every_recorded_answer_to_a_set_frame(self) -> None:
        """SwiCago's frame; the literal outcome; a read-back exactly where SwiCago's update() returns true."""
        before: bytes = next(
            bytes.fromhex(row[16])
            for row in set_frame_rows()
            if row[2:10] == ("half", "0", "ON", "COOL", "22", "AUTO", "AUTO", "|")
        )
        info_02: bytes = info_frames()[0]
        rows: tuple[tuple[str, ...], ...] = ack_rows()
        self.assertEqual(len(rows), ACK_CASES)
        # Before the command SwiCago held what the unit had reported (its getters show it in the 0x00 case).
        self.assertEqual(rows[0][5:12], ("ON", "COOL", "22", "AUTO", "AUTO", "|", "0"))
        outcomes: dict[str, tuple[tuple[str, int], tuple[str, int]]] = {}
        for case, swicago, answer, returned, _, *_ in rows:
            pair: list[tuple[str, int]] = []
            for applies in (True, False):
                unit: RecordedUnit = RecordedUnit(
                    before, reply_frame(BASELINE_ROOM_DATA), reply_frame(BASELINE_STATUS_DATA)
                )
                unit.applies_sets = applies
                unit.set_answer = b"" if answer == "-" else bytes.fromhex(answer)
                controller: MitsubishiCN105 = self.agent(unit)
                controller.connect()
                started: int = len(self.writes())
                outcome: str = self.post_state(controller, {"power": "OFF"})
                frames: list[bytes] = self.writes()[started:]
                with self.subTest(case=case, applies=applies):
                    self.assertEqual(frames[0], bytes.fromhex(swicago))
                    self.assertEqual(frames[1:], [info_02] * (len(frames) - 1))
                pair.append((outcome, len(frames) - 1))
            outcomes[case] = (pair[0], pair[1])
            with self.subTest(case=case):
                # SwiCago's update() returns true exactly for the answers the agent takes as an acknowledgement.
                self.assertEqual(returned == "1", pair[0][1] > 0)
        self.assertEqual(outcomes, ACK_OUTCOMES)


class HTTPPathTests(RecordedDataTestCase):
    """Some recorded cases through the agent's real HTTP server: the same bytes as the controller calls above."""

    def setUp(self) -> None:
        """Add a stand-in gpiozero LED and instant LED pulses."""
        super().setUp()
        gpiozero: types.ModuleType = types.ModuleType("gpiozero")
        gpiozero.__dict__["LED"] = lambda pin: types.SimpleNamespace(
            on=lambda: None, off=lambda: None, toggle=lambda: None
        )
        self.enterContext(patch.dict(sys.modules, {"gpiozero": gpiozero}))
        self.enterContext(patch.object(gpio_controller, "ACTIVITY_PULSE_SECONDS", 0.0))
        self.enterContext(patch.object(ota, "_restart_process", lambda: None, create=True))
        for name in ("ac_control.rpi_agent.server", "ac_control.rpi_agent.gpio_controller"):
            self.enterContext(patch.object(logging.getLogger(name), "disabled", True))

    def start_agent(self, unit: RecordedUnit) -> str:
        """Start a hardware-mode agent on the unit and a free local port.

        Args:
            unit: The unit.

        Returns:
            The agent's base URL.

        """
        self.unit = unit
        tmp_dir: str = self.enterContext(tempfile.TemporaryDirectory())
        server, _ = create_server(
            host="127.0.0.1", port=0, serial_port=PORT_NAME, mock=False, ota_target_dir=Path(tmp_dir)
        )
        thread: threading.Thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    @staticmethod
    def request(url: str, body: Optional[dict[str, Any]] = None) -> tuple[int, dict[str, Any]]:
        """Send a GET (no body) or a JSON POST and return the status and decoded body.

        Args:
            url: Full URL.
            body: JSON object for a POST, or None for a GET.

        Returns:
            Tuple of HTTP status and parsed JSON.

        """
        data: Optional[bytes] = None if body is None else json.dumps(body).encode("utf-8")
        headers: dict[str, str] = {} if body is None else {"Content-Type": "application/json"}
        req: Request = Request(url, data=data, headers=headers, method="GET" if body is None else "POST")
        try:
            with urlopen(req, timeout=5.0) as resp:  # nosec B310
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_recorded_commands_over_http(self) -> None:
        """Three fields at once, a flagged wide vane, a half degree on a one-byte unit, and nothing to send."""
        rows: dict[str, tuple[str, ...]] = {row[0]: row for row in set_frame_rows()}
        for case, expected_status in (("5905", 200), ("4154", 200), ("30", 200), ("0", 400)):
            row: tuple[str, ...] = rows[case]
            reported: dict[str, str] = dict(zip(FIELDS, row[4:10]))
            wanted: dict[str, str] = dict(zip(FIELDS, row[10:16]))
            body: dict[str, Any] = {
                POST_NAMES[name]: number(wanted[name]) if name == "temp" else wanted[name]
                for name in FIELDS
                if wanted[name] != reported[name]
            }
            base: str = self.start_agent(RecordedUnit(bytes.fromhex(row[16]), reply_frame(BASELINE_ROOM_DATA), b""))
            started: int = len(self.writes())
            status, _ = self.request(base + "/api/state", body)
            with self.subTest(case=case):
                self.assertEqual(status, expected_status)
                sets: list[bytes] = [frame for frame in self.writes()[started:] if frame[1] == 0x41]
                swicago: bytes = bytes.fromhex(row[17])
                expected: list[bytes] = [with_half_degree_bit(swicago) if case == "30" else swicago]
                self.assertEqual(sets, expected if expected_status == 200 else [])
