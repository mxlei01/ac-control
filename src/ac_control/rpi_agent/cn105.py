"""Mitsubishi Electric CN105 serial protocol implementation.

Communicates over UART with 8 data bits, Even parity and 1 stop bit, at 2400 baud unless the
agent is started with 9600 (`SUPPORTED_BAUD_RATES`; some indoor-unit families answer only at
9600). The controller never changes the speed by itself. Supports both real hardware UART (e.g.,
`/dev/serial0` on Raspberry Pi Zero 2 W) and an in-memory simulation mode for local testing and
WebUI development.

Link state is reported truthfully: `connected` becomes true only after the indoor unit
answers the `0x5A` handshake with `0x7A`, and the cached settings change only after the
unit acknowledges a command with `0x61` and is read back with a `0x02` info request. A
command that was acknowledged but whose read-back does not show it (no answer to either of two
reads, or other settings after the second) is reported as applied but not confirmed
(`CN105UnconfirmedError`), not as a command the unit refused. A `0x61` whose response code is
`0xFF` is read back the same way: the command counts as applied when the read-back shows every
requested value, and as rejected (`CN105CommandRejectedError`) otherwise. A unit whose settings
reply leaves the wide-vane byte at `0x00` does not report its wide vane at all: the agent shows it
as not reported (`WIDE_VANE_NOT_REPORTED`) and never reads again to confirm a wide-vane command.

What the unit's settings replies show decides how commands are written: a unit that reports the
half-degree setpoint byte gets the half-degree form, any other unit the one-byte form, and a unit
that reports its wide vane with the high nibble `0x8` gets bit `0x80` in a wide-vane command. No
command is sent before the agent has decoded one settings reply: it asks for one first, under
the same lock, and sends nothing when the unit does not answer.

A refresh asks for the settings (`0x02`), the room temperature (`0x03`) and the compressor status
(`0x06`). Only the settings request decides the link; a room-temperature or compressor-status request
that gets no valid reply leaves the link up and that reading at its last value. `ACState.unanswered`
names every reading whose value is not the unit's answer to the agent's most recent request for it:
both from start-up until their requests are answered, and again whenever a request goes unanswered.

Transmissions are paced like the two reference implementations (SwiCago HeatPump and the
mitsi.py library MiniSplitPi uses): the start of each frame sent is at least
`MIN_SEND_INTERVAL_SECONDS` after the start of the previous one, and the first frame after the
port is opened waits `PORT_SETTLE_SECONDS`. The waits hold only the controller's own lock, which
only CN105 transactions take (and a restart of the agent, which waits for one in progress).
"""

from __future__ import annotations

import contextlib
import logging
import math
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

logger: logging.Logger = logging.getLogger(__name__)

# The serial speeds the agent can be started with (`--baud`, `RPI_AGENT_BAUD`). Public reports put the MSZ-GL
# family at 2400; other families answer only at 9600, which SwiCago's library tries when 2400 gets no answer.
SUPPORTED_BAUD_RATES: Tuple[int, ...] = (2400, 9600)
DEFAULT_BAUD_RATE: int = 2400
# SwiCago HeatPump re-runs connect() when no valid packet arrived for 10 send intervals (10 s).
LINK_STALE_SECONDS: float = 10.0
# pyserial read timeout; it applies to each read() call, not to a whole reply.
SERIAL_TIMEOUT_SECONDS: float = 1.0
# Noise bytes discarded while looking for the 0xFC start byte before a reply is given up. The search
# also gives up once SERIAL_TIMEOUT_SECONDS have passed, so a slow trickle of noise cannot hold the lock.
RESYNC_BYTE_BUDGET: int = 32
# muart 0x61 Set Response, payload byte 0: 0x00 OK, 0xFF error.
SET_RESP_ERROR: int = 0xFF
# Both references keep at least 1 s between two frames sent to the unit (SwiCago PACKET_SENT_INTERVAL_MS;
# mitsi.py sends only once more than 1 s has passed since its last send). Measured between the starts of
# two transmissions on the monotonic clock, so the time spent waiting for a reply counts towards it.
MIN_SEND_INTERVAL_SECONDS: float = 1.0
# SwiCago connect() lets the port settle for 2 s after opening it before it sends CONNECT.
PORT_SETTLE_SECONDS: float = 2.0
# Settings reads (0x02) after an acknowledged command before it is reported as applied but not confirmed. Both
# references judge a command by what the unit then reports, and their write-ups say a change can take a few
# seconds to show, so a read-back that still shows the old settings is read once more. So is one that gets no
# valid reply: neither reference treats one lost reply as a lost link.
SET_READ_BACK_ATTEMPTS: int = 2
# What the agent reports for the wide vane of a unit whose settings reply leaves data byte 10 at 0x00 (mitsi.py
# calls it "NA"): the unit does not report its wide vane, so no value can be shown or confirmed.
WIDE_VANE_NOT_REPORTED: str = ""
# Some units report their wide vane (settings reply, data byte 10) with the high nibble 0x8, e.g. 0x83 for "|", and
# expect this bit in the wide-vane byte of a set command (data byte 13) too, as SwiCago's library sends it.
WIDE_VANE_FLAG: int = 0x80
# The readings a refresh asks for after the settings, by info subtype, under the names ACState.unanswered uses.
READING_NAMES: Dict[int, str] = {0x03: "room_temp", 0x06: "operating"}
# How the log and the WebUI's card name those readings: one name each, everywhere.
READING_WORDS: Dict[str, str] = {"room_temp": "room temperature (0x03)", "operating": "compressor status (0x06)"}

HEADER_START: int = 0xFC
HEADER_SUB: list[int] = [0x01, 0x30]

PKT_CONNECT_REQ: int = 0x5A
PKT_CONNECT_RESP: int = 0x7A
PKT_SET_REQ: int = 0x41
PKT_SET_RESP: int = 0x61
PKT_INFO_REQ: int = 0x42
PKT_INFO_RESP: int = 0x62

CTRL_POWER: int = 0x01
CTRL_MODE: int = 0x02
CTRL_TEMP: int = 0x04
CTRL_FAN: int = 0x08
CTRL_VANE: int = 0x10

POWER_MAP: Dict[str, int] = {
    "OFF": 0x00,
    "ON": 0x01,
}
POWER_REV_MAP: Dict[int, str] = {v: k for k, v in POWER_MAP.items()}

MODE_MAP: Dict[str, int] = {
    "HEAT": 0x01,
    "DRY": 0x02,
    "COOL": 0x03,
    "FAN": 0x07,
    "AUTO": 0x08,
}
MODE_REV_MAP: Dict[int, str] = {v: k for k, v in MODE_MAP.items()}

FAN_MAP: Dict[str, int] = {
    "AUTO": 0x00,
    "QUIET": 0x01,
    "1": 0x02,
    "2": 0x03,
    "3": 0x05,
    "4": 0x06,
}
FAN_REV_MAP: Dict[int, str] = {v: k for k, v in FAN_MAP.items()}

VANE_MAP: Dict[str, int] = {
    "AUTO": 0x00,
    "1": 0x01,
    "2": 0x02,
    "3": 0x03,
    "4": 0x04,
    "5": 0x05,
    "SWING": 0x07,
}
VANE_REV_MAP: Dict[int, str] = {v: k for k, v in VANE_MAP.items()}

WIDE_VANE_MAP: Dict[str, int] = {
    "<<": 0x01,
    "<": 0x02,
    "|": 0x03,
    ">": 0x04,
    ">>": 0x05,
    "<>": 0x08,
    "SWING": 0x0C,
}
WIDE_VANE_REV_MAP: Dict[int, str] = {v: k for k, v in WIDE_VANE_MAP.items()}


class CN105LinkError(RuntimeError):
    """Raised when a command cannot be sent to, or confirmed by, the indoor unit."""


class CN105UnconfirmedError(CN105LinkError):
    """Raised when the unit acknowledged a command (`0x61`) but its `0x02` settings read-back did not confirm it.

    Either the last of the `SET_READ_BACK_ATTEMPTS` read-backs got no valid reply (the link is then
    marked down), or the read-backs showed other settings than those requested (the link stays up),
    or the only fields left unconfirmed are ones the unit's settings reply does not carry (the wide
    vane of a unit that does not report it). The command was most likely applied. The cached state
    holds the last settings the unit reported, never the requested ones, so a refresh (not a retry)
    shows the result.
    """

    def __init__(
        self,
        message: str,
        requested: Dict[str, Any],
        unconfirmed: Tuple[str, ...] = (),
        unreported: Tuple[str, ...] = (),
    ) -> None:
        """Store the message, the settings that were sent, and which of them stay unconfirmed and why.

        Args:
            message: Human-readable description.
            requested: The settings sent in the acknowledged command (e.g. `{"power": "OFF"}`).
            unconfirmed: Requested fields the read-backs did not show (all of them when no read-back was
                answered); defaults to every requested field.
            unreported: Requested fields the unit's settings reply does not carry, so that no read-back can
                show them (a subset of `unconfirmed`).

        """
        super().__init__(message)
        self.requested: Dict[str, Any] = requested
        self.unconfirmed: Tuple[str, ...] = unconfirmed or tuple(requested)
        self.unreported: Tuple[str, ...] = unreported


class CN105CommandRejectedError(RuntimeError):
    """Raised when the unit answers a command with a `0x61` whose response code is `0xFF` (error) and does not show it.

    The settings are read back as after any acknowledged command; this is raised when that read-back
    shows other values, gets no valid reply, or cannot show the fields left (a wide vane the unit
    does not report). When it shows every requested value the command counts as applied instead.
    """


def compute_checksum(packet_without_checksum: bytes | list[int]) -> int:
    """Compute the Mitsubishi CN105 frame checksum: 0xFC minus the sum of the bytes, kept to its low byte.

    The sum covers every byte before the checksum, including the `0xFC` start byte, as in
    SwiCago HeatPump `checkSum()` and the muart IT protocol reference.

    Args:
        packet_without_checksum: Frame bytes excluding the trailing checksum byte.

    Returns:
        Single-byte checksum integer (`0x00` to `0xFF`).

    """
    return (0xFC - sum(packet_without_checksum)) & 0xFF


def build_packet(packet_type: int, payload: bytes | list[int]) -> bytes:
    """Wrap a CN105 payload with the 5-byte header and trailing checksum.

    Args:
        packet_type: CN105 command/response type byte (e.g., `0x5A`, `0x41`, `0x42`).
        payload: Inner payload byte sequence.

    Returns:
        Complete framed CN105 packet as `bytes`.

    """
    frame: list[int] = [HEADER_START, packet_type, *HEADER_SUB, len(payload), *payload]
    frame.append(compute_checksum(frame))
    return bytes(frame)


def verify_packet(raw: bytes) -> bool:
    """Validate header, length, and checksum of a full CN105 packet.

    Args:
        raw: Raw byte frame read from the CN105 UART.

    Returns:
        True if the frame header, length, and checksum are valid.

    """
    if len(raw) < 6 or raw[0] != HEADER_START:
        return False
    if raw[2] != HEADER_SUB[0] or raw[3] != HEADER_SUB[1]:
        return False
    data_len: int = raw[4]
    if len(raw) != 5 + data_len + 1:
        return False
    expected: int = compute_checksum(raw[:-1])
    return raw[-1] == expected


@dataclass
class ACState:
    """Current state of the Mitsubishi AC unit.

    `wide_vane` is `WIDE_VANE_NOT_REPORTED` (empty) once the unit's settings reply shows that it does not
    report its wide vane; the `|` default is the simulator's starting value.

    `unanswered` names the readings (`"room_temp"`, `"operating"`, in the order a refresh asks for them) whose
    value here is not the unit's answer to the agent's most recent request for it: a name comes off the list
    when its request is answered and goes on when its request gets no valid reply. A refresh that stops before
    asking (no handshake reply, no settings reply, a serial error) leaves the list as it was, and a command's
    read-back asks only for the settings, so it does not change the list either. A listed reading keeps its
    last value, which is the default above (a placeholder) if the unit has never answered it. The controller
    (`MitsubishiCN105`) starts with both names listed, except in mock mode, where the simulator supplies both
    readings and the list stays empty; a bare `ACState()` lists none. The list is replaced, never changed in
    place, so a state serialised meanwhile never sees it half-built.

    `target_temp_step` is the setpoint step the unit's last settings reply shows it can hold, in C: 0.5 when the
    reply used the half-degree byte or its one-byte setpoint carried the half-degree bit `0x10`, else 1.0. It is
    0.5 until a settings reply has been decoded, and always in mock mode.
    """

    power: str = "OFF"
    mode: str = "COOL"
    target_temp: float = 22.0
    target_temp_step: float = 0.5
    room_temp: float = 24.0
    fan_speed: str = "AUTO"
    vane: str = "AUTO"
    wide_vane: str = "|"
    operating: bool = False
    connected: bool = False
    mock_mode: bool = False
    link_error: str = ""
    unanswered: List[str] = field(default_factory=list)
    last_updated: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the AC state including derived Fahrenheit temperatures.

        Returns:
            Dictionary representation of the current AC state.

        """
        # The list is read before the readings: a name comes off it only after its answer was stored, so a state
        # serialised while a refresh runs can name a reading that was just answered, but never pair a value that is
        # not an answer (the 24.0 default, say) with a list that leaves it out.
        unanswered: List[str] = list(self.unanswered)
        data: Dict[str, Any] = asdict(self)
        data["unanswered"] = unanswered
        # From the values just copied, so that each Fahrenheit value matches its Celsius one.
        data["target_temp_f"] = round(data["target_temp"] * 9.0 / 5.0 + 32.0, 1)
        data["room_temp_f"] = round(data["room_temp"] * 9.0 / 5.0 + 32.0, 1)
        return data


def build_connect_packet() -> bytes:
    """Build initial CN105 handshake packet (`0x5A`).

    Returns:
        Framed 8-byte CN105 connect packet.

    """
    return build_packet(PKT_CONNECT_REQ, [0xCA, 0x01])


def build_info_request_packet(info_type: int = 0x02) -> bytes:
    """Build CN105 info request packet (`0x42`).

    Args:
        info_type: Subtype (`0x02` settings, `0x03` room temperature, `0x06` compressor status).

    Returns:
        Framed 22-byte CN105 info request packet.

    """
    payload: list[int] = [0x00] * 16
    payload[0] = info_type
    return build_packet(PKT_INFO_REQ, payload)


def normalize_target_temp(target_temp: Any) -> float:
    """Validate a target temperature and clamp it to `16.0`-`31.0` C in 0.5 C steps.

    Args:
        target_temp: Requested temperature in Celsius; must be a finite `int` or `float`.

    Returns:
        Clamped temperature rounded to the nearest 0.5 C.

    Raises:
        ValueError: If the value is not a finite number (booleans are rejected).

    """
    # bool is an int subclass, and float(True) would silently become 1.0 C.
    if isinstance(target_temp, bool) or not isinstance(target_temp, (int, float)):
        raise ValueError(f"Invalid target_temp: {target_temp!r} (expected a number)")
    try:
        celsius: float = float(target_temp)
    except OverflowError as exc:
        # Integers such as 10**400 cannot be converted to float at all.
        raise ValueError(f"Invalid target_temp: {target_temp!r} (out of range)") from exc
    if not math.isfinite(celsius):
        raise ValueError(f"Invalid target_temp: {target_temp!r} (must be finite)")
    # Clamp before doubling so that huge finite floats cannot overflow round().
    clamped: float = max(16.0, min(31.0, celsius))
    return round(clamped * 2.0) / 2.0


def _lookup_choice(name: str, value: Any, choices: Dict[str, int]) -> int:
    """Map a string control value to its CN105 byte.

    Args:
        name: Field name used in the error message.
        value: Requested value; must be a string from `choices` (case-insensitive).
        choices: Protocol map from upper-case names to wire bytes.

    Returns:
        Wire byte for the value.

    Raises:
        ValueError: If the value is not a string or not one of the known names.

    """
    if not isinstance(value, str):
        raise ValueError(f"Invalid {name}: {value!r} (expected one of {sorted(choices)})")
    key: str = value.upper()
    if key not in choices:
        raise ValueError(f"Invalid {name}: {value}")
    return choices[key]


def build_set_packet(
    *,
    power: Optional[str] = None,
    mode: Optional[str] = None,
    target_temp: Optional[float] = None,
    fan_speed: Optional[str] = None,
    vane: Optional[str] = None,
    wide_vane: Optional[str] = None,
    temp_mode: Optional[bool] = None,
    wide_vane_flag: bool = False,
) -> bytes:
    """Build a 16-byte CN105 control command packet (`0x41`).

    `MitsubishiCN105` passes the form the unit's last settings reply showed: it never sends a command
    before it has decoded one, so on hardware it never calls this with `temp_mode=None`. That value (both
    setpoint bytes) is kept for callers that build frames without a unit, such as tests.

    Args:
        power: Optional power state (`ON` or `OFF`).
        mode: Optional operating mode (`HEAT`, `DRY`, `COOL`, `FAN`, `AUTO`).
        target_temp: Optional target temperature in Celsius (`16.0` to `31.0`).
        fan_speed: Optional fan speed (`AUTO`, `QUIET`, `1`, `2`, `3`, `4`).
        vane: Optional vertical vane position (`AUTO`, `1`..`5`, `SWING`).
        wide_vane: Optional horizontal wide vane position (`<<`, `<`, `|`, `>`, `>>`, `<>`, `SWING`).
        temp_mode: Extended 0.5 C mode (`True` sets data byte 14, `False` sets data byte 5, `None` sets both).
        wide_vane_flag: Whether to set bit `0x80` in the wide-vane byte (data byte 13), for a unit whose
            settings reply shows its wide vane with the high nibble `0x8`; it changes nothing without
            `wide_vane`.

    Returns:
        Framed 22-byte CN105 set packet.

    Raises:
        ValueError: If any control parameter has the wrong type or is outside the supported CN105 values.

    """
    payload: list[int] = [0x00] * 16
    payload[0] = 0x01

    ctrl_flags_1: int = 0x00
    ctrl_flags_2: int = 0x00

    if power is not None:
        ctrl_flags_1 |= CTRL_POWER
        payload[3] = _lookup_choice("power state", power, POWER_MAP)

    if mode is not None:
        ctrl_flags_1 |= CTRL_MODE
        payload[4] = _lookup_choice("mode", mode, MODE_MAP)

    if target_temp is not None:
        clamped: float = normalize_target_temp(target_temp)
        ctrl_flags_1 |= CTRL_TEMP
        # Legacy units read payload[5]; extended 0.5 C units read payload[14] (128 + 2 * C).
        if temp_mode is not True:
            # muart celsius_to_setpoint: low nibble is 31 - whole degrees, bit 0x10 marks a half degree.
            whole: int = int(clamped)
            payload[5] = ((31 - whole) & 0x0F) | (0x10 if clamped - whole >= 0.5 else 0x00)
        if temp_mode is not False:
            payload[14] = 0x80 | int(round(clamped * 2.0))

    if fan_speed is not None:
        ctrl_flags_1 |= CTRL_FAN
        payload[6] = _lookup_choice("fan_speed", fan_speed, FAN_MAP)

    if vane is not None:
        ctrl_flags_1 |= CTRL_VANE
        payload[7] = _lookup_choice("vane", vane, VANE_MAP)

    if wide_vane is not None:
        ctrl_flags_2 |= 0x01
        payload[13] = _lookup_choice("wide_vane", wide_vane, WIDE_VANE_MAP) | (
            WIDE_VANE_FLAG if wide_vane_flag else 0x00
        )

    payload[1] = ctrl_flags_1
    payload[2] = ctrl_flags_2
    return build_packet(PKT_SET_REQ, payload)


def parse_info_response(packet: bytes, state: ACState) -> bool:
    """Parse a validated CN105 response packet (`0x62`) into the given `ACState`.

    Args:
        packet: Complete raw CN105 response bytes.
        state: Target `ACState` instance to update in place.

    Returns:
        True if the packet was valid and updated `state`.

    """
    if not verify_packet(packet) or packet[1] != PKT_INFO_RESP:
        return False

    payload: bytes = packet[5:-1]
    if not payload:
        return False

    subtype: int = payload[0]
    if subtype == 0x02 and len(payload) >= 12:
        state.power = POWER_REV_MAP.get(payload[3], state.power)
        # Units with an i-see sensor set bit 0x08 on modes 0x01..0x07 (0x08 itself is AUTO).
        mode_raw: int = payload[4] - 0x08 if payload[4] > 0x08 else payload[4]
        state.mode = MODE_REV_MAP.get(mode_raw, state.mode)
        if payload[11] != 0x00 and (payload[11] & 0x80):
            state.target_temp = (payload[11] - 128) / 2.0
        else:
            # muart setpoint_to_celsius: low nibble is 31 - whole degrees, bit 0x10 adds 0.5 C.
            legacy: int = payload[5]
            state.target_temp = float(31 - (legacy & 0x0F)) + (0.5 if legacy & 0x10 else 0.0)
        state.fan_speed = FAN_REV_MAP.get(payload[6], state.fan_speed)
        state.vane = VANE_REV_MAP.get(payload[7], state.vane)
        wv_val: int = payload[10] & 0x0F
        if payload[10] == 0x00:
            # mitsi.py's "NA": this unit does not report its wide vane, so no earlier or default value stands.
            state.wide_vane = WIDE_VANE_NOT_REPORTED
        elif wv_val in WIDE_VANE_REV_MAP:
            state.wide_vane = WIDE_VANE_REV_MAP[wv_val]
        state.last_updated = time.time()
        return True

    if subtype == 0x03 and len(payload) >= 7:
        if payload[6] != 0x00:
            # Half-degree form (data byte 6 = 128 + 2 x C), below 0 C for bytes under 0x80; only 0x00 means
            # that the unit reports the one-byte form alone. A setpoint keeps its stricter rule (bit 0x80).
            state.room_temp = (payload[6] - 128) / 2.0
        else:
            state.room_temp = float(payload[3] + 10)
        state.last_updated = time.time()
        return True

    if subtype == 0x06 and len(payload) >= 5:
        state.operating = bool(payload[4])
        state.last_updated = time.time()
        return True

    return False


def _requested_settings(
    *,
    power: Optional[str],
    mode: Optional[str],
    target_temp: Optional[float],
    fan_speed: Optional[str],
    vane: Optional[str],
    wide_vane: Optional[str],
) -> Dict[str, Any]:
    """Return the settings a command sends, in the form the unit reports them back.

    The values must already have passed `build_set_packet`, so strings are known names and the
    temperature is a finite number.

    Args:
        power: Requested power state, or None.
        mode: Requested mode, or None.
        target_temp: Requested target temperature in Celsius, or None.
        fan_speed: Requested fan speed, or None.
        vane: Requested vertical vane, or None.
        wide_vane: Requested wide vane, or None.

    Returns:
        Field name -> value (upper-case text, temperature clamped to the 0.5 C grid) for each field given.

    """
    return {
        name: value.upper() if isinstance(value, str) else normalize_target_temp(value)
        for name, value in (
            ("power", power),
            ("mode", mode),
            ("target_temp", target_temp),
            ("fan_speed", fan_speed),
            ("vane", vane),
            ("wide_vane", wide_vane),
        )
        if value is not None
    }


def _settings_not_shown(requested: Dict[str, Any], settings_reply: bytes) -> Dict[str, Any]:
    """List the requested settings that a settings reply does not show.

    The reply is decoded on its own instead of into the cache: `parse_info_response` keeps a field's
    previous value when the reply holds a byte it does not know, and such a kept value must not
    confirm a command.

    Args:
        requested: Settings the command sent (see `_requested_settings`).
        settings_reply: A validated `0x62`/`0x02` settings reply.

    Returns:
        Field name -> the value the reply shows (empty text when it shows none) for each requested
        field it does not show; empty when the reply shows every requested value.

    """
    shown: ACState = ACState(power="", mode="", target_temp=math.nan, fan_speed="", vane="", wide_vane="")
    parse_info_response(settings_reply, shown)
    return {name: getattr(shown, name) for name, value in requested.items() if getattr(shown, name) != value}


def _fields_not_reported(settings_reply: bytes) -> Tuple[str, ...]:
    """List the fields a settings reply does not carry at all, so that reading again cannot show them.

    Args:
        settings_reply: A validated `0x62`/`0x02` settings reply.

    Returns:
        `("wide_vane",)` when data byte 10 is `0x00` (the unit does not report its wide vane), else `()`.

    """
    return ("wide_vane",) if settings_reply[5 + 10] == 0x00 else ()


def _describe_shown(not_shown: Dict[str, Any], requested: Dict[str, Any]) -> str:
    """Describe what the unit reported for each requested field it did not show.

    Args:
        not_shown: Field name -> the value the reply shows, empty text for a value it cannot decode.
        requested: Settings the command sent.

    Returns:
        Text such as `mode HEAT (requested COOL), wide_vane unknown (requested <<)`.

    """
    return ", ".join(
        f"{name} {value if value != '' else 'unknown'} (requested {requested[name]})"
        for name, value in not_shown.items()
    )


def _not_reported_words(fields: Tuple[str, ...]) -> str:
    """Name fields the unit does not report, for a message.

    Args:
        fields: Field names, such as `("wide_vane",)`.

    Returns:
        Words such as `wide vane`.

    """
    return " or ".join(name.replace("_", " ") for name in fields)


@dataclass
class _ReadBack:
    """What the settings read-backs after a command showed.

    Attributes:
        answered: Read-backs that got a valid reply.
        last_answered: Whether the last read-back got a valid reply.
        not_shown: Field name -> the value the last answered reply shows, for each requested field it does
            not show (empty text for a value it cannot decode); fields the unit does not report are left out.
        unreported: Requested fields the last answered reply does not carry at all.

    """

    answered: int = 0
    last_answered: bool = False
    not_shown: Dict[str, Any] = field(default_factory=dict)
    unreported: Tuple[str, ...] = ()


class MitsubishiCN105:
    """Thread-safe controller for a Mitsubishi Electric AC unit via CN105 UART."""

    def __init__(
        self,
        serial_port: str = "/dev/serial0",
        baudrate: int = DEFAULT_BAUD_RATE,
        mock: bool = False,
        on_state_change: Optional[Callable[[ACState], None]] = None,
        on_serial_activity: Optional[Callable[[], None]] = None,
    ) -> None:
        """Create the controller; the UART is opened later by `connect()`.

        Args:
            serial_port: UART device path wired to CN105.
            baudrate: CN105 serial speed, one of `SUPPORTED_BAUD_RATES` (always 8E1); the controller never
                changes it.
            mock: Whether simulated CN105 behaviour was explicitly requested.
            on_state_change: Optional callback invoked with the new state after it changes.
            on_serial_activity: Optional callback invoked once per real UART transaction (LED pulse).

        Raises:
            ValueError: If `baudrate` is not one of `SUPPORTED_BAUD_RATES`.

        """
        # Exactly an int: 2400.0 would pass the membership test, and True is an int subclass.
        if type(baudrate) is not int or baudrate not in SUPPORTED_BAUD_RATES:
            raise ValueError(
                f"Unsupported CN105 serial speed {baudrate!r}: use one of "
                f"{', '.join(str(rate) for rate in SUPPORTED_BAUD_RATES)} baud"
            )
        self.serial_port: str = serial_port
        self.baudrate: int = baudrate
        self.mock: bool = mock
        self.on_state_change: Optional[Callable[[ACState], None]] = on_state_change
        self.on_serial_activity: Optional[Callable[[], None]] = on_serial_activity
        self._lock: threading.Lock = threading.Lock()
        self._serial: Any = None
        # The unit's setpoint form, from its last settings reply: True for the half-degree byte (data byte 11
        # with bit 0x80), False for the one-byte form; None until a settings reply has been decoded, and while
        # it is None no command is sent without asking for one first.
        self._temp_mode: Optional[bool] = None
        # Whether the last settings reply showed the wide vane with the high nibble 0x8 (False until one does).
        self._wide_vane_flag: bool = False
        # Monotonic time of the last valid frame received from the indoor unit.
        self._last_rx: Optional[float] = None
        # Monotonic time before which nothing may be sent: the settle time after the port is opened,
        # then MIN_SEND_INTERVAL_SECONDS after the start of each transmission.
        self._send_not_before: float = -math.inf
        # No reading has been answered yet, so both are listed; in mock mode the simulator supplies both.
        self.state: ACState = ACState(mock_mode=mock, unanswered=[] if mock else list(READING_NAMES.values()))

    def connect(self) -> bool:
        """Open the UART (or start the mock simulator), perform the handshake and read the unit's state.

        A UART that cannot be opened does not switch the controller to the simulator: it stays in
        hardware mode with `connected` false and `link_error` set, and later requests retry the port.

        Returns:
            True when the mock simulator is ready or the unit answered the `0x5A` handshake.

        """
        with self._lock:
            if self.mock:
                self.state.connected = True
                self.state.mock_mode = True
                self.state.last_updated = time.time()
                logger.info("CN105 initialized in MOCK mode")
                self._notify_state()
                return True

            # Read the unit's real settings now so the cache does not start from the OFF default.
            self._poll_locked()
            self._notify_state()
            return self.state.connected

    def poll_status(self) -> ACState:
        """Query settings (`0x02`), room temperature (`0x03`), and compressor status (`0x06`).

        Without mock mode the poll re-sends the handshake first when the link is down or stale. A settings
        request without a valid reply stops the poll and leaves `connected` false; a room-temperature or
        compressor-status request without one is named in `state.unanswered` and the poll goes on (see
        `_poll_locked`). In mock mode the simulator moves the room temperature and the compressor status itself
        and nothing is listed.

        Returns:
            Updated `ACState` instance.

        """
        with self._lock:
            if self.mock:
                if self.state.power == "ON":
                    diff: float = self.state.target_temp - self.state.room_temp
                    if abs(diff) > 0.2:
                        step: float = 0.5 if diff > 0 else -0.5
                        self.state.room_temp = round(self.state.room_temp + step, 1)
                    self.state.operating = abs(self.state.target_temp - self.state.room_temp) >= 0.5
                else:
                    self.state.operating = False
                self.state.last_updated = time.time()
                return self.state

            self._poll_locked()
            self._notify_state()
            return self.state

    def _poll_locked(self) -> None:
        """Handshake if due, then request settings, room temperature and compressor status, holding `self._lock`.

        The settings request decides the link: without a valid reply the link is marked down and the poll stops,
        before the readings are asked for, so `state.unanswered` stays as it was (as it does when the port cannot
        be opened or the handshake is not answered). Each reading's request then updates the list: an answered
        one takes its name off, one without a valid reply puts it on, leaves the link up and that reading at its
        last value, and the poll goes on. Only a serial I/O error, which closes the port, marks the link down and
        stops the poll; the reading it hit is listed, and one not asked yet keeps its place on the list or off it.
        """
        if not self._ensure_link_locked() or self._request_info_locked(0x02) is None:
            return
        for subtype, name in READING_NAMES.items():
            answered: bool = self._request_info_locked(subtype, mark_link_down=False) is not None
            # After the request: an answer is stored before its name comes off the list (see ACState.to_dict).
            self._list_reading_locked(name, answered=answered)
            if answered:
                continue
            if self._serial is None:
                # A serial I/O error closed the port: there is nothing to ask the next request on.
                self._mark_link_down_locked(self._no_reply_reason(subtype))
                return
            logger.info(
                "CN105 %s request on %s got no valid reply; that reading keeps its last value and is listed as "
                "unanswered",
                READING_WORDS[name],
                self.serial_port,
            )

    def _list_reading_locked(self, name: str, *, answered: bool) -> None:
        """Take a reading's name off `state.unanswered` when its request was answered, or put it on when not.

        Args:
            name: A name from `READING_NAMES`.
            answered: Whether the request got a valid reply (already stored in the state).

        """
        listed: set[str] = set(self.state.unanswered)
        if answered:
            listed.discard(name)
        else:
            listed.add(name)
        # A new list, in the order a refresh asks for the readings, so a state serialised meanwhile never sees it
        # half-built.
        self.state.unanswered = [reading for reading in READING_NAMES.values() if reading in listed]

    def _no_reply_reason(self, subtype: int) -> str:
        """Word the link error for an info request that got no valid reply.

        Args:
            subtype: Info subtype.

        Returns:
            The reason stored in `ACState.link_error`.

        """
        return f"No valid reply to CN105 info request 0x{subtype:02X} on {self.serial_port}"

    def _request_info_locked(self, subtype: int, mark_link_down: bool = True) -> Optional[bytes]:
        """Send one `0x42` info request and parse the matching `0x62` reply into the cached state.

        Args:
            subtype: Info subtype (`0x02` settings, `0x03` room temperature, `0x06` compressor status).
            mark_link_down: Whether a request without a valid reply marks the link down; the caller
                passes False when it will ask again and decide itself.

        Returns:
            The valid reply of the requested subtype after parsing it, or None (the link is then marked
            down if `mark_link_down` is set).

        """
        resp: Optional[bytes] = self._write_and_read_locked(build_info_request_packet(subtype))
        if (
            resp is None
            or resp[1] != PKT_INFO_RESP
            or len(resp) < 7
            or resp[5] != subtype
            or not parse_info_response(resp, self.state)
        ):
            if mark_link_down:
                self._mark_link_down_locked(self._no_reply_reason(subtype))
            return None
        if subtype == 0x02:
            # parse_info_response accepts a settings reply only with data bytes 0 to 11, so both are there.
            # Whether the unit reports half-degree setpoints (data byte 11 with bit 0x80) decides the form of
            # the next temperature command; whether it flags its wide vane (data byte 10's high nibble 0x8)
            # decides bit 0x80 in the next wide-vane command. Every settings reply decides both again.
            self._temp_mode = bool(resp[5 + 11] & 0x80)
            self.state.target_temp_step = 0.5 if self._temp_mode or resp[5 + 5] & 0x10 else 1.0
            self._wide_vane_flag = (resp[5 + 10] & 0xF0) == WIDE_VANE_FLAG
        return resp

    def _open_serial_locked(self) -> bool:
        """Open the UART if it is not open yet, recording the reason when it cannot be opened.

        Returns:
            True if the serial port is open.

        """
        if self._serial is not None:
            return True
        try:
            import serial

            self._serial = serial.Serial(
                port=self.serial_port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_EVEN,
                stopbits=serial.STOPBITS_ONE,
                timeout=SERIAL_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            # Mock mode was not requested, so stay in hardware mode, refuse commands and retry on later requests.
            self._mark_link_down_locked(f"Cannot open CN105 UART {self.serial_port}: {exc}", level=logging.ERROR)
            return False
        # Nothing is sent until the freshly opened port has settled, like SwiCago's connect().
        self._send_not_before = max(self._send_not_before, time.monotonic() + PORT_SETTLE_SECONDS)
        logger.info("Opened CN105 UART %s @ %d 8E1", self.serial_port, self.baudrate)
        return True

    def _close_serial_locked(self) -> None:
        """Close and forget the serial port so the next request re-opens it."""
        port: Any = self._serial
        self._serial = None
        if port is not None:
            try:
                port.close()
            except Exception as exc:
                logger.debug("Error closing CN105 UART %s: %s", self.serial_port, exc)

    def _ensure_link_locked(self) -> bool:
        """Open the UART if needed and re-send the `0x5A` handshake when the link is down or stale.

        Returns:
            True if the link is up (handshake answered and a valid frame seen within `LINK_STALE_SECONDS`).

        """
        if not self._open_serial_locked():
            return False
        stale: bool = self._last_rx is None or time.monotonic() - self._last_rx > LINK_STALE_SECONDS
        if self.state.connected and not stale:
            return True
        reply: Optional[bytes] = self._write_and_read_locked(build_connect_packet())
        if reply is None or reply[1] != PKT_CONNECT_RESP:
            self._mark_link_down_locked(f"No valid 0x7A handshake reply from the indoor unit on {self.serial_port}")
            return False
        if not self.state.connected:
            logger.info("CN105 handshake answered on %s @ %d 8E1", self.serial_port, self.baudrate)
        self.state.connected = True
        self.state.link_error = ""
        return True

    def _mark_link_down_locked(self, reason: str, level: int = logging.WARNING) -> None:
        """Record that the CN105 link is down so the next transaction re-sends the handshake.

        Args:
            reason: Human-readable cause reported in `ACState.link_error`.
            level: Logging level used when the link was up or the reason changed.

        """
        # Log each change once instead of on every failed request.
        if self.state.connected or reason != self.state.link_error:
            logger.log(level, "CN105 link down: %s", reason)
        self.state.connected = False
        self.state.link_error = reason

    def apply_settings(
        self,
        *,
        power: Optional[str] = None,
        mode: Optional[str] = None,
        target_temp: Optional[float] = None,
        fan_speed: Optional[str] = None,
        vane: Optional[str] = None,
        wide_vane: Optional[str] = None,
    ) -> ACState:
        """Send a CN105 control packet and update cached state from the unit's read-back.

        Args:
            power: Optional power state (`ON` or `OFF`).
            mode: Optional mode (`HEAT`, `DRY`, `COOL`, `FAN`, `AUTO`).
            target_temp: Optional target temperature in Celsius (`16.0` to `31.0`).
            fan_speed: Optional fan speed (`AUTO`, `QUIET`, `1`..`4`).
            vane: Optional vertical vane (`AUTO`, `1`..`5`, `SWING`).
            wide_vane: Optional horizontal wide vane (`<<`, `<`, `|`, `>`, `>>`, `<>`, `SWING`).

        Returns:
            Updated `ACState` instance.

        Raises:
            ValueError: If a control value has the wrong type or is not supported.
            CN105UnconfirmedError: If the unit acknowledged the command but its settings read-back did not confirm it.
            CN105LinkError: If the UART is unavailable, the unit does not show its settings before the first
                command, or the unit does not acknowledge the command.
            CN105CommandRejectedError: If the unit answered the command with response code `0xFF` and its settings
                read-back does not show every requested value.

        """
        with self._lock:
            return self._apply_settings_locked(
                power=power,
                mode=mode,
                target_temp=target_temp,
                fan_speed=fan_speed,
                vane=vane,
                wide_vane=wide_vane,
            )

    def _apply_settings_locked(
        self,
        *,
        power: Optional[str] = None,
        mode: Optional[str] = None,
        target_temp: Optional[float] = None,
        fan_speed: Optional[str] = None,
        vane: Optional[str] = None,
        wide_vane: Optional[str] = None,
    ) -> ACState:
        """Build and transmit a CN105 control update while holding `self._lock`.

        In mock mode the simulator applies the values directly. On hardware the values are validated
        first, then the handshake is sent if due, then, while no settings reply has been decoded yet, a
        settings request (`0x02`): without a valid reply to it nothing is sent. The command is written in
        the form the unit's last settings reply showed (setpoint byte, wide-vane flag). The cached state
        changes only after the unit answers the command (`0x61`) and the `0x02` settings read-back, and it
        then holds what the unit reports (see `_confirm_settings_locked`).

        Args:
            power: Optional power state (`ON` or `OFF`).
            mode: Optional mode (`HEAT`, `DRY`, `COOL`, `FAN`, `AUTO`).
            target_temp: Optional target temperature in Celsius (`16.0` to `31.0`).
            fan_speed: Optional fan speed (`AUTO`, `QUIET`, `1`..`4`).
            vane: Optional vertical vane (`AUTO`, `1`..`5`, `SWING`).
            wide_vane: Optional horizontal wide vane (`<<`, `<`, `|`, `>`, `>>`, `<>`, `SWING`).

        Returns:
            Updated `ACState` instance.

        Raises:
            ValueError: If a control value has the wrong type or is not supported.
            CN105UnconfirmedError: If the unit acknowledged the command but its settings read-back did not confirm it.
            CN105LinkError: If the UART is unavailable, the unit does not show its settings before the first
                command, or the unit does not acknowledge the command.
            CN105CommandRejectedError: If the unit answered the command with response code `0xFF` and its settings
                read-back does not show every requested value.

        """
        # Validate every value before any UART traffic or cache change; the frame itself is built below, once
        # the unit's settings reply has shown which form it takes.
        build_set_packet(
            power=power,
            mode=mode,
            target_temp=target_temp,
            fan_speed=fan_speed,
            vane=vane,
            wide_vane=wide_vane,
        )
        requested: Dict[str, Any] = _requested_settings(
            power=power,
            mode=mode,
            target_temp=target_temp,
            fan_speed=fan_speed,
            vane=vane,
            wide_vane=wide_vane,
        )

        if not self.mock:
            if not self._ensure_link_locked() or (
                # Until a settings reply has been decoded the unit's setpoint form is unknown: ask for one first,
                # so that no temperature goes out in a form the unit has not shown (or in both forms at once).
                self._temp_mode is None and self._request_info_locked(0x02) is None
            ):
                self._notify_state()
                raise CN105LinkError(f"CN105 command not sent: {self.state.link_error}")
            pkt: bytes = build_set_packet(
                power=power,
                mode=mode,
                target_temp=target_temp,
                fan_speed=fan_speed,
                vane=vane,
                wide_vane=wide_vane,
                temp_mode=self._temp_mode,
                wide_vane_flag=self._wide_vane_flag,
            )
            reply: Optional[bytes] = self._write_and_read_locked(pkt)
            if reply is None or reply[1] != PKT_SET_RESP:
                self._mark_link_down_locked(
                    f"The indoor unit did not acknowledge the command (no valid 0x61 reply on {self.serial_port})"
                )
                self._notify_state()
                raise CN105LinkError(f"CN105 command not acknowledged: {self.state.link_error}")
            if len(reply) > 6 and reply[5] == SET_RESP_ERROR:
                # One protocol document calls this code an error, but whether the unit then ignored the command is
                # read from its settings, as after any other answer.
                logger.warning(
                    "CN105 command on %s answered with response code 0xFF: %s; reading the settings back",
                    self.serial_port,
                    pkt.hex(),
                )
                self._confirm_error_answer_locked(requested)
            else:
                self._confirm_settings_locked(requested)
            self._notify_state()
            return self.state

        if power is not None:
            self.state.power = power.upper()
        if mode is not None:
            self.state.mode = mode.upper()
        if target_temp is not None:
            self.state.target_temp = normalize_target_temp(target_temp)
        if fan_speed is not None:
            self.state.fan_speed = fan_speed.upper()
        if vane is not None:
            self.state.vane = vane.upper()
        if wide_vane is not None:
            self.state.wide_vane = wide_vane.upper()

        self.state.operating = self.state.power == "ON"
        self.state.last_updated = time.time()
        self._notify_state()
        return self.state

    def _read_back_locked(self, requested: Dict[str, Any]) -> _ReadBack:
        """Read the settings back after a command's `0x61` until they show what was requested.

        Each `0x02` read-back is paced like any other request, so the first goes out
        `MIN_SEND_INTERVAL_SECONDS` after the command. A read-back that gets no valid reply, or that shows
        other settings, is read once more, up to `SET_READ_BACK_ATTEMPTS` reads; after a serial I/O error
        the port is closed and there is nothing to read again on. A field the reply does not carry (see
        `_fields_not_reported`) is never a reason to read again, because no read can show it. Every reply
        goes into the cache, so the cache holds what the unit reports, never the requested values. Nothing
        here marks the link down: the caller does, with its own reason, when the last read is lost.

        Args:
            requested: The settings the command sent (see `_requested_settings`).

        Returns:
            How many reads were answered, whether the last one was, and what the last answered one did not
            show.

        """
        result: _ReadBack = _ReadBack()
        for attempt in range(1, SET_READ_BACK_ATTEMPTS + 1):
            reply: Optional[bytes] = self._request_info_locked(0x02, mark_link_down=False)
            if reply is None:
                result.last_answered = False
                if attempt < SET_READ_BACK_ATTEMPTS and self._serial is not None:
                    logger.info(
                        "CN105 settings read-back %d of %d on %s got no valid reply; reading once more",
                        attempt,
                        SET_READ_BACK_ATTEMPTS,
                        self.serial_port,
                    )
                    continue
                return result
            result.answered += 1
            result.last_answered = True
            not_carried: Tuple[str, ...] = _fields_not_reported(reply)
            result.unreported = tuple(name for name in requested if name in not_carried)
            result.not_shown = {
                name: value
                for name, value in _settings_not_shown(requested, reply).items()
                if name not in result.unreported
            }
            if not result.not_shown:
                break
            logger.info(
                "CN105 settings read-back %d of %d on %s does not show %s yet",
                attempt,
                SET_READ_BACK_ATTEMPTS,
                self.serial_port,
                ", ".join(f"{name} {requested[name]}" for name in result.not_shown),
            )
        return result

    def _reads_words(self, answered: int) -> str:
        """Say how many settings read-backs were answered, leading into what the last answer reports.

        Args:
            answered: Read-backs that got a valid reply.

        Returns:
            Words such as `after 2 settings read-backs (0x02) on /dev/serial0 it still reports`.

        """
        # A lost read-back read again counts among the reads, but only the answered ones showed anything.
        if answered == SET_READ_BACK_ATTEMPTS:
            return f"after {SET_READ_BACK_ATTEMPTS} settings read-backs (0x02) on {self.serial_port} it still reports"
        return (
            f"only {answered} of {SET_READ_BACK_ATTEMPTS} settings read-backs (0x02) on {self.serial_port} "
            "got a reply, and the last reply reports"
        )

    def _confirm_settings_locked(self, requested: Dict[str, Any]) -> None:
        """Read the settings back after an acknowledged command (`0x61`, response code not `0xFF`).

        See `_read_back_locked` for the reads. The link ends in the state of the last read-back, as after
        any other request: down when the last read gets no valid reply, even when an earlier one was
        answered (the message then says what that earlier reply showed), and up when the last read is
        answered, even after a lost first one.

        Args:
            requested: The settings the acknowledged command sent (see `_requested_settings`).

        Raises:
            CN105UnconfirmedError: If the last read-back gets no valid reply (the link is then marked down),
                if the read-backs show other settings than those requested, or if the only requested fields
                left unconfirmed are ones the unit does not report (in both of these the link stays up).

        """
        result: _ReadBack = self._read_back_locked(requested)
        not_shown: Dict[str, Any] = result.not_shown
        unreported: Tuple[str, ...] = result.unreported
        if not result.last_answered:
            if not_shown:
                # An earlier read-back was answered, with other settings: say so rather than that the
                # unit never answered, and leave out the fields that reply did show.
                not_carried_note: str = (
                    f"; this unit does not report its {_not_reported_words(unreported)}" if unreported else ""
                )
                self._mark_link_down_locked(
                    "The indoor unit acknowledged the last command (0x61) and answered a settings read-back "
                    f"(0x02) on {self.serial_port} with {_describe_shown(not_shown, requested)}, but did not "
                    f"answer the next one{not_carried_note}; the command was probably applied, so refresh "
                    "before retrying"
                )
                self._notify_state()
                raise CN105UnconfirmedError(
                    f"CN105 command applied but not confirmed: {self.state.link_error}",
                    requested=requested,
                    unconfirmed=(*not_shown, *unreported),
                    unreported=unreported,
                )
            self._mark_link_down_locked(
                "The indoor unit acknowledged the last command (0x61) but did not answer the settings "
                f"read-back (0x02) on {self.serial_port}; the command was probably applied, so refresh "
                "before retrying"
            )
            self._notify_state()
            raise CN105UnconfirmedError(
                f"CN105 command applied but not confirmed: {self.state.link_error}", requested=requested
            )
        if not not_shown and not unreported:
            return
        self._notify_state()
        unconfirmed: Tuple[str, ...] = (*not_shown, *unreported)
        if not not_shown:
            rest: str = (
                " and its settings read-back (0x02) shows the other settings"
                if len(requested) > len(unreported)
                else ""
            )
            logger.info(
                "CN105 command sent on %s; the unit does not report its %s",
                self.serial_port,
                _not_reported_words(unreported),
            )
            raise CN105UnconfirmedError(
                f"CN105 command sent; this unit does not report its {_not_reported_words(unreported)}, so that "
                f"cannot be confirmed (the indoor unit acknowledged the command with 0x61 on {self.serial_port}"
                f"{rest})",
                requested=requested,
                unconfirmed=unconfirmed,
                unreported=unreported,
            )
        reported: str = _describe_shown(not_shown, requested)
        if unreported:
            reported += f"; this unit does not report its {_not_reported_words(unreported)}"
        logger.warning("CN105 command acknowledged but not confirmed on %s: %s", self.serial_port, reported)
        raise CN105UnconfirmedError(
            "CN105 command applied but not confirmed: the indoor unit acknowledged it (0x61), but "
            f"{self._reads_words(result.answered)} {reported}; refresh before retrying",
            requested=requested,
            unconfirmed=unconfirmed,
            unreported=unreported,
        )

    def _confirm_error_answer_locked(self, requested: Dict[str, Any]) -> None:
        """Read the settings back after a `0x61` whose response code is `0xFF`, and judge the command by them.

        The reads are those after any other answer (`_read_back_locked`), and so is the link's state after
        them: down when the last read gets no valid reply, up otherwise. When the read-back shows every
        requested value the command counts as applied: the response code is logged as a warning and nothing
        is raised.

        Args:
            requested: The settings the command sent (see `_requested_settings`).

        Raises:
            CN105CommandRejectedError: If the read-back shows other values, gets no valid reply, or leaves only
                fields the unit does not report; the message names the response code and what the read-back
                showed, or that it was not answered.

        """
        result: _ReadBack = self._read_back_locked(requested)
        not_shown: Dict[str, Any] = result.not_shown
        unreported: Tuple[str, ...] = result.unreported
        answer: str = "the indoor unit answered it with response code 0xFF (error)"
        if not result.last_answered:
            earlier: str = (
                f", answered a settings read-back (0x02) with {_describe_shown(not_shown, requested)} but not the "
                "next one"
                if not_shown
                else " and did not answer the settings read-back (0x02)"
            )
            not_carried_note: str = (
                f"; this unit does not report its {_not_reported_words(unreported)}" if unreported and not_shown else ""
            )
            self._mark_link_down_locked(
                f"The indoor unit answered the last command with response code 0xFF (error) on {self.serial_port}"
                f"{earlier}{not_carried_note}; whether it applied the command is unknown, so refresh before retrying"
            )
            self._notify_state()
            raise CN105CommandRejectedError(f"CN105 command answered with an error: {self.state.link_error}")
        if not not_shown and not unreported:
            logger.warning(
                "CN105 command on %s was answered with response code 0xFF, but the settings read-back (0x02) shows "
                "every requested value, so it counts as applied",
                self.serial_port,
            )
            return
        self._notify_state()
        if not not_shown:
            rest: str = (
                ", and its settings read-back (0x02) shows the other settings"
                if len(requested) > len(unreported)
                else ""
            )
            message: str = (
                f"CN105 command answered with an error: {answer} on {self.serial_port}{rest}; this unit does not "
                f"report its {_not_reported_words(unreported)}, so the read-back cannot show whether it was applied"
            )
        else:
            reported: str = _describe_shown(not_shown, requested)
            if unreported:
                reported += f"; this unit does not report its {_not_reported_words(unreported)}"
            message = (
                f"CN105 command answered with an error: {answer}, and {self._reads_words(result.answered)} {reported}"
            )
        logger.warning("%s", message)
        raise CN105CommandRejectedError(message)

    def toggle_power(self) -> ACState:
        """Toggle AC power between `ON` and `OFF`, starting from the unit's current power state.

        On hardware the unit's settings are read first (`0x02`, under the same lock) so that a change
        made with the IR remote or before an agent restart is respected. When the unit does not answer
        that read, the cached power decides if an earlier settings reply was decoded; if none was, the
        command is not sent, as for any command before the unit has shown its settings.

        Returns:
            Updated `ACState` instance.

        Raises:
            CN105UnconfirmedError: If the unit acknowledged the command but its settings read-back did not confirm it.
            CN105LinkError: If the UART is unavailable, the unit has never shown its settings and does not
                answer the read, or the unit does not acknowledge the command.
            CN105CommandRejectedError: If the unit answered the command with response code `0xFF` and its
                settings read-back does not show the new power.

        """
        with self._lock:
            if not self.mock:
                if not self._ensure_link_locked() or (
                    # This read is the settings request every command needs first while the form is unknown.
                    self._request_info_locked(0x02) is None and self._temp_mode is None
                ):
                    self._notify_state()
                    raise CN105LinkError(f"CN105 command not sent: {self.state.link_error}")
                # Otherwise a failed read leaves the cached power untouched, which is the documented fallback.
            next_power: str = "OFF" if self.state.power == "ON" else "ON"
            return self._apply_settings_locked(power=next_power)

    @contextlib.contextmanager
    def hold_idle(self, timeout: float) -> Generator[bool, None, None]:
        """Wait for a CN105 transaction in progress to end, then keep new ones from starting until the block ends.

        A restart of the agent runs inside this block, so the process does not exit between a command
        and its read-back; a request that arrives meanwhile waits and sends nothing.

        Args:
            timeout: Longest wait in seconds for the transaction in progress.

        Yields:
            True when no transaction is running any more; False when the wait ran out and one still is.

        """
        idle: bool = self._lock.acquire(timeout=timeout)
        try:
            yield idle
        finally:
            if idle:
                self._lock.release()

    def _wait_to_send_locked(self) -> None:
        """Sleep until the pacing rules allow the next transmission.

        Holds `self._lock`, which only CN105 transactions (and a restart waiting in `hold_idle`) take: the
        cached health and state replies read `self.state` without it, and the LED test uses only the GPIO
        controller's lock, so neither waits.
        """
        while True:
            remaining: float = self._send_not_before - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(remaining)

    def _write_and_read_locked(self, packet: bytes) -> Optional[bytes]:
        """Write a CN105 frame once the pacing rules allow it, and read back the response frame under lock.

        Args:
            packet: Framed CN105 request packet.

        Returns:
            Validated response bytes, or `None` if no valid frame arrived.

        """
        if self._serial is None:
            return None
        self._wait_to_send_locked()
        if self.on_serial_activity:
            # Pulse the LED on every real UART transaction: handshake, polls and commands.
            self.on_serial_activity()
        try:
            self._serial.reset_input_buffer()
            # Counted from the start of this transmission (even one that fails part-way), not from its reply.
            self._send_not_before = time.monotonic() + MIN_SEND_INTERVAL_SECONDS
            self._serial.write(packet)
            self._serial.flush()
            frame: Optional[bytes] = self._read_frame_locked()
        except Exception as exc:
            # Drop the handle so the next request re-opens the port; the caller marks the link down.
            logger.error("CN105 serial I/O error on %s: %s", self.serial_port, exc)
            self._close_serial_locked()
            return None
        if frame is not None:
            self._last_rx = time.monotonic()
        return frame

    def _read_frame_locked(self) -> Optional[bytes]:
        """Read one CN105 frame, discarding noise before the `0xFC` start byte.

        The search for the start byte stops after `RESYNC_BYTE_BUDGET` noise bytes or once
        `SERIAL_TIMEOUT_SECONDS` have passed, whichever comes first.

        Returns:
            The frame if its header, length and checksum are valid, otherwise `None`.

        """
        # Resynchronise on the start byte like SwiCago readPacket(). Each read(1) may wait the full port
        # timeout, so a noise byte arriving just under once a second would otherwise keep this loop going.
        deadline: float = time.monotonic() + SERIAL_TIMEOUT_SECONDS
        start: bytes = b""
        for _ in range(RESYNC_BYTE_BUDGET + 1):
            start = self._serial.read(1)
            if not start or start[0] == HEADER_START or time.monotonic() >= deadline:
                break
        if not start or start[0] != HEADER_START:
            return None
        rest_of_header: bytes = self._serial.read(4)
        if len(rest_of_header) < 4:
            return None
        header: bytes = start + rest_of_header
        data_len: int = header[4]
        body: bytes = self._serial.read(data_len + 1)
        if len(body) < data_len + 1:
            return None
        frame: bytes = header + body
        return frame if verify_packet(frame) else None

    def _notify_state(self) -> None:
        """Invoke the state-change callback, logging (not raising) callback errors."""
        if self.on_state_change:
            try:
                self.on_state_change(self.state)
            except Exception as exc:
                logger.debug("State callback error: %s", exc)
