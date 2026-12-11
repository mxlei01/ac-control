"""Frames and state of a Mitsubishi indoor unit on CN105, ported from Hadley Rich's `mitsi.py`.

`Packet` builds and checks one frame: the start byte `0xFC`, the type, `0x01 0x30`, the data length, the data and
a checksum. `HeatPump` keeps the unit's reported settings: `connect()` opens the port and sends the connect frame,
and each `loop()` reads what the unit sent, decodes it, and, when more than a second has passed since the last send,
sends a set packet for any wanted change (see `set()`) and then the next info request.

The two corrections and every other change from the original are listed in the package docstring
(`ac_control.mitsi`). `main()` is the original's script mode: `python -m ac_control.mitsi <serial port>` logs what
the unit sends.

"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from typing import Any, ClassVar, Protocol, Self, TextIO, cast

from ac_control.mitsi.mitsi_lookup import (
    CONTROL_PACKET_POSITIONS,
    CONTROL_PACKET_VALUES,
    DIR,
    FAN,
    MODE,
    POWER,
    ROOM_TEMP,
    TEMP,
    VANE,
    LookupDict,
)

HEADER_LEN: int = 5

log: logging.Logger = logging.getLogger(__name__)

# The table each setting of a settings reply is decoded with. The original finds it by name in its module's
# globals(); this is the same lookup with the names written out.
SETTINGS_TABLES: dict[str, LookupDict[Any, int]] = {
    "POWER": POWER,
    "MODE": MODE,
    "TEMP": TEMP,
    "FAN": FAN,
    "VANE": VANE,
    "DIR": DIR,
}


class SerialPort(Protocol):
    """The part of a `serial.Serial` the library uses: a read that does not wait, and a write."""

    def read(self, size: int = 1) -> bytes:
        """Return the bytes received so far, at most `size`, without waiting for more.

        Args:
            size: Most bytes to return.

        Returns:
            The bytes, possibly none.

        """

    def write(self, data: bytearray, /) -> int | None:
        """Send bytes to the unit.

        Args:
            data: The frame.

        Returns:
            The number of bytes written, as pyserial gives it.

        """


type SerialFactory = Callable[[str], SerialPort]


def open_serial(port: str) -> SerialPort:
    """Open the serial port as the original `connect()` does: 2400 baud, even parity, reads that do not wait.

    pyserial supplies the 8 data bits and 1 stop bit by default. It is imported here, not when this module is
    imported, so the package imports and runs its tests without it.

    Args:
        port: The device, such as `/dev/ttyAMA0`.

    Returns:
        The open `serial.Serial`.

    """
    import serial

    return serial.Serial(port, 2400, parity=serial.PARITY_EVEN, timeout=0)


def _time() -> float:
    """Read `time.time()`, looking it up at each call as the original's `time.time()` does.

    So a caller that patches `time.time` (with `unittest.mock.patch`, say) reaches the default clock too.

    Returns:
        The time in seconds since the epoch.

    """
    return time.time()


def _sleep(seconds: float) -> None:
    """Call `time.sleep()`, looking it up at each call as the original's `time.sleep()` does.

    Args:
        seconds: How long to wait.

    """
    time.sleep(seconds)


def _byte(table: LookupDict[str, int], name: str | None) -> int:
    """Return the byte a table gives a setting's name, as the original's `TABLE[name]` does.

    Args:
        table: The setting's table.
        name: The wanted value; None when the other heat pump never had one.

    Returns:
        The byte.

    Raises:
        KeyError: If the table has no such name; for None that is `KeyError(None)`, as in the original.

    """
    if name is None:
        raise KeyError(name)
    return table[name]


def _inside_frame(packet: Packet | None) -> bool:
    """Tell whether a frame is being received and has not reached the length its header announced.

    A frame that has reached its length is normally finished and dropped by `loop()`. One is left behind only when
    decoding it raised (a frame too short to decode); like the original, the port then starts afresh at the next
    `0xFC`.

    Args:
        packet: The heat pump's `current_packet`.

    Returns:
        True from the start byte until the header's length byte is known, and then while bytes are still due.

    """
    if packet is None:
        return False
    return packet.data_len is None or len(packet.bytes) < HEADER_LEN + packet.data_len + 1


class HeatPump:
    """The settings an indoor unit reports, the link to it, and the settings wanted of it.

    The reported attributes are None until the unit has reported them. `set()` stores wanted values, and `loop()`
    sends a set packet for those that differ from the reported ones until the unit reports them all.

    Attributes:
        reported_attributes: The names of the settings the unit reports, in the order `to_dict()` gives them.
        port: The serial device; `connect()` does nothing without one.
        ser: The open port, set by `connect()`; it does not exist before, as in the original.
        power: `"ON"` or `"OFF"` (POWER).
        mode: `"HEAT"`, `"DRY"`, `"COOL"`, `"FAN"` or `"AUTO"` (MODE).
        temp: The set temperature in degrees Celsius (TEMP), or a value as `set()` was given it.
        fan: `"AUTO"`, `"QUIET"` or `"1"` to `"4"` (FAN).
        vane: The vertical vane, `"AUTO"`, `"1"` to `"5"` or `"SWING"` (VANE).
        dir: The wide vane, `"NA"`, `"<<"`, `"<"`, `"|"`, `">"`, `">>"`, `"<>"` or `"SWING"` (DIR).
        room_temp: The room temperature in whole degrees Celsius (ROOM_TEMP).
        dirty: Set to True whenever a reported attribute changes value; the caller clears it.
        info_packet_index: Which of `info_packets` the next info request is.
        last_send: The clock's time of the last frame sent; 0 before the first.
        current_packet: The frame being received, or None between frames.
        packet_history: The last valid frame received for each value of its data byte 0.
        wanted_state: The settings asked for with `set()` and not yet all reported by the unit.
        start_packet: The connect frame (`0x5A`).
        info_packets: The info requests sent in turn: settings (`0x02`), then room temperature (`0x03`).
        serial_factory: Opens the port in `connect()`; `open_serial` unless another is given.
        clock: Gives the time in seconds for the send pacing; `time.time()`, looked up at each call, unless
            another is given.
        sleep: Waits a number of seconds after a set packet; `time.sleep()`, looked up at each call, unless
            another is given.

    """

    reported_attributes: ClassVar[tuple[str, ...]] = ("power", "mode", "temp", "fan", "vane", "dir", "room_temp")

    port: str | None
    ser: SerialPort
    power: str | None
    mode: str | None
    temp: float | str | None
    fan: str | None
    vane: str | None
    dir: str | None
    room_temp: int | None
    dirty: bool
    info_packet_index: int
    last_send: float
    current_packet: Packet | None
    packet_history: dict[int, Packet]
    wanted_state: dict[str, object]
    start_packet: Packet
    info_packets: list[Packet]
    serial_factory: SerialFactory
    clock: Callable[[], float]
    sleep: Callable[[float], None]

    def __init__(
        self,
        port: str | None = None,
        *,
        serial_factory: SerialFactory = open_serial,
        clock: Callable[[], float] = _time,
        sleep: Callable[[float], None] = _sleep,
        **kwargs: object,
    ) -> None:
        """Set up the heat pump without opening the port.

        As in the original, a reported attribute can be given as a keyword (`power="ON"`) and other keywords are
        ignored, but `room_temp` is then reset to None whatever was given.

        Args:
            port: The serial device.
            serial_factory: Opens the port in `connect()`.
            clock: The time in seconds, for the send pacing.
            sleep: Waits after a set packet.
            **kwargs: Starting values of the reported attributes.

        """
        self.port = port
        self.serial_factory = serial_factory
        self.clock = clock
        self.sleep = sleep
        for item in self.reported_attributes:
            setattr(self, item, kwargs.get(item, None))
        self.dirty = True
        self.room_temp = None
        self.info_packet_index = 0
        self.last_send = 0
        self.current_packet = None
        self.packet_history = {}
        self.wanted_state = {}
        self.start_packet = Packet.build(0x5A, [0xCA, 0x01])
        self.info_packets = [
            Packet.build(0x42, [0x02] + [0x00] * 0x0F),
            Packet.build(0x42, [0x03] + [0x00] * 0x0F),
        ]

    def __setattr__(self, item: str, value: object) -> None:
        """Set an attribute, and set `dirty` when a reported attribute changes value.

        Used downstream to tell whether the state changed since it was last looked at.

        Args:
            item: The attribute's name.
            value: Its new value.

        """
        if item in self.reported_attributes and getattr(self, item, None) != value:
            self.dirty = True
        super().__setattr__(item, value)

    def to_dict(self) -> dict[str, object]:
        """Return the reported attributes.

        Returns:
            Name to value, in the order of `reported_attributes`.

        """
        d: dict[str, object] = {}
        for item in self.reported_attributes:
            d[item] = getattr(self, item)
        return d

    def from_dict(self, d: Mapping[str, object]) -> None:
        """Set the reported attributes the mapping gives a true value; others, and false values, are left alone.

        Args:
            d: Name to value.

        """
        for item in self.reported_attributes:
            if d.get(item, None):
                setattr(self, item, d.get(item))

    @property
    def valid(self) -> bool:
        """Whether every reported attribute has a value (is not None).

        Returns:
            True when the unit has reported everything.

        """
        for item in self.reported_attributes:
            if getattr(self, item, None) is None:
                return False
        return True

    def connect(self) -> None:
        """Open `port` and send the connect frame; without a port, do nothing.

        The unit's connect reply is not waited for or checked.

        """
        if self.port:
            self.ser = self.serial_factory(self.port)
            self.ser.write(bytearray(self.start_packet.bytes))

    def map_set_packet_to_attributes(self) -> None:
        """Decode the settings reply in `current_packet` into the reported attributes.

        Each setting with a position in `CONTROL_PACKET_POSITIONS` is read from that data byte and looked up in its
        table; a byte the table does not hold sets the attribute to None (and logs an error).

        """
        # Called only while a frame is current. Without one this raises AttributeError, as the original does.
        packet: Packet = cast(Packet, self.current_packet)
        result: list[tuple[str, object]] = []
        for attribute_name in self.reported_attributes:
            # The table's name is the attribute's in capitals: 'power' -> 'POWER'.
            table_name: str = attribute_name.upper()
            position: int | None = CONTROL_PACKET_POSITIONS.get(table_name, None)
            if position:
                raw_value: int = packet.data[position]
                # The original wraps this in `except KeyError`, which nothing here can raise: every name with a
                # position has a table, and `lookup` catches its own errors.
                converted_value: object = SETTINGS_TABLES[table_name].lookup(raw_value)
                setattr(self, attribute_name, converted_value)
                result.append((attribute_name, converted_value))
        log.debug("Set Packet: %s", result)

    def loop(self) -> None:
        """Read and decode what the unit sent, then send a wanted change and the next info request when it is time.

        Up to 22 bytes are read. A `0xFC` byte starts a frame unless it falls inside one (see `_inside_frame`); a
        byte that arrives between frames and is not `0xFC` ends this call at once, leaving the rest of what was read
        and the sending below for the next call (as in the original). A complete frame with a valid checksum is
        decoded by its data byte 0: `0x02` settings, `0x03` room temperature. It is logged when it differs from the
        last frame with the same data byte 0, and becomes that frame in `packet_history`.

        More than one second after the last send, a wanted change that the reported settings do not show yet is
        sent as a set packet, followed after a one-second sleep by the settings request; once the reported settings
        show every wanted value, the wanted state is cleared and the next info request is sent instead.

        """
        res: bytes = self.ser.read(22)
        for val in res:
            # Correction: the original starts a new frame at every 0xFC, also inside a frame.
            if val == Packet.START_BYTE and not _inside_frame(self.current_packet):
                self.current_packet = Packet()
            if self.current_packet is None:
                log.debug("No packet!")
                return
            packet: Packet = self.current_packet
            packet.bytes.append(val)
            if len(packet.bytes) == HEADER_LEN:
                packet.data_len = val
            if packet.complete:
                if packet.valid:
                    if packet.data[0] == 0x02:  # Set Packet
                        self.map_set_packet_to_attributes()
                    if packet.data[0] == 0x03:  # Temp Packet
                        self.room_temp = ROOM_TEMP.lookup(packet.data[3])
                        log.debug("Temp Packet: %s", self.room_temp)
                    if not (packet.data[0] in self.packet_history and packet == self.packet_history[packet.data[0]]):
                        log.debug(
                            "HP Packet: 0x%x : %s : 0x%x",
                            packet.type,
                            ",".join([f"{x:02x}" for x in packet.data]),
                            packet.checksum,
                        )
                    self.packet_history[packet.data[0]] = packet
                    self.current_packet = None
                else:
                    log.info("HP Packet Invalid")
                    self.current_packet = None

        if self.clock() - self.last_send > 1:
            # Check whether the reported state matches the wanted state.
            if self.wanted_state:
                wanted: HeatPump = copy(self)
                wanted.from_dict(self.wanted_state)
                set_packet: Packet | None = self.diff(wanted)
                if set_packet is not None:
                    log.debug(
                        "Sending packet: 0x%x : %s : 0x%x",
                        set_packet.type,
                        ",".join([f"{x:02x}" for x in set_packet.data]),
                        set_packet.checksum,
                    )
                    self.ser.write(bytearray(set_packet.bytes))
                    self.last_send = self.clock()
                    self.info_packet_index = 0
                    self.sleep(1)
                else:
                    self.wanted_state = {}

            self.ser.write(bytearray(self.info_packets[self.info_packet_index].bytes))
            self.last_send = self.clock()
            self.info_packet_index += 1
            if self.info_packet_index >= len(self.info_packets):
                self.info_packet_index = 0

    def set(self, state: Mapping[str, object]) -> None:
        """Add settings to the wanted state; `loop()` sends them until the unit reports them.

        Args:
            state: Reported attribute name to wanted value, such as `{"temp": "22", "mode": "COOL"}`.

        """
        self.wanted_state.update(state)

    def diff(self, other: HeatPump | None) -> Packet | None:
        """Build the set packet that changes this heat pump's settings to another's.

        Only the settings that differ are flagged in data byte 1 and filled in; a false `temp` on `other` is
        ignored. Data byte 2 and data bytes 8, 9 and 11 to 15 stay 0.

        Args:
            other: The heat pump with the wanted settings.

        Returns:
            The set packet (`0x41`), or None when `other` is None or nothing differs.

        Raises:
            KeyError: If a differing setting of `other` is not in its table.
            ValueError: If `other.temp` is a string that is not a number.

        """
        if not other:
            return None
        data: list[int] = [0x00] * 0x10
        data[0] = 0x01
        if self.power != other.power:
            data[1] += CONTROL_PACKET_VALUES["POWER"]
            data[CONTROL_PACKET_POSITIONS["POWER"]] = _byte(POWER, other.power)
        if self.mode != other.mode:
            data[1] += CONTROL_PACKET_VALUES["MODE"]
            data[CONTROL_PACKET_POSITIONS["MODE"]] = _byte(MODE, other.mode)
        if other.temp and self.temp != float(other.temp):
            data[1] += CONTROL_PACKET_VALUES["TEMP"]
            data[CONTROL_PACKET_POSITIONS["TEMP"]] = TEMP[float(other.temp)]
        if self.fan != other.fan:
            data[1] += CONTROL_PACKET_VALUES["FAN"]
            data[CONTROL_PACKET_POSITIONS["FAN"]] = _byte(FAN, other.fan)
        if self.vane != other.vane:
            data[1] += CONTROL_PACKET_VALUES["VANE"]
            data[CONTROL_PACKET_POSITIONS["VANE"]] = _byte(VANE, other.vane)
        if self.dir != other.dir:
            data[1] += CONTROL_PACKET_VALUES["DIR"]
            data[CONTROL_PACKET_POSITIONS["DIR"]] = _byte(DIR, other.dir)
        if data[1] > 0x00:
            return Packet.build(0x41, data)
        return None


class Packet:
    """One CN105 frame, being received byte by byte or built whole.

    Attributes:
        START_BYTE: The first byte of every frame.
        EXTRA_HEADER: The two header bytes after the type.
        bytes: The frame's bytes so far, checksum included once it is complete.
        data_len: The data length from header byte 4, once received; `build()` leaves it None.

    """

    START_BYTE: ClassVar[int] = 0xFC
    EXTRA_HEADER: ClassVar[list[int]] = [0x01, 0x30]
    # Equal packets compare by their bytes, which change while a frame is received, so a packet has no hash (as in
    # the original, where defining __eq__ removes it).
    __hash__: ClassVar[None] = None

    def __init__(self) -> None:
        """Start an empty frame."""
        self.bytes: list[int] = []
        self.data_len: int | None = None

    def __eq__(self, other: object) -> bool:
        """Compare by bytes.

        Args:
            other: Another packet, or anything else with a `bytes` attribute.

        Returns:
            Whether the bytes are equal.

        Raises:
            AttributeError: If `other` has no `bytes` attribute (a packet compared with None, for one), as in the
                original.

        """
        return self.bytes == getattr(other, "bytes")

    def __str__(self) -> str:
        """Show the bytes as `0xfc,0x42,...`.

        Returns:
            The bytes in hexadecimal, comma-separated.

        """
        return ",".join([f"0x{x:02x}" for x in self.bytes])

    @classmethod
    def build(cls, type: int, data: Sequence[int]) -> Self:
        """Build a whole frame: start byte, type, `0x01 0x30`, data length, data and checksum.

        Correction: the checksum byte is `(0xFC - (sum & 0xFF)) & 0xFF`. The original leaves out the final
        `& 0xFF`, so for a byte sum ending in `0xFD`, `0xFE` or `0xFF` it is -1, -2 or -3 and the frame cannot be
        sent.

        Args:
            type: The frame type, such as `0x41` (set) or `0x42` (info request).
            data: The data bytes.

        Returns:
            The packet; its `data_len` stays None, as in the original.

        """
        c = cls()
        c.bytes = [c.START_BYTE, type] + c.EXTRA_HEADER
        c.bytes.append(len(data))
        c.bytes += data
        c.bytes.append((0xFC - (sum(c.bytes) & 0xFF)) & 0xFF)
        return c

    @property
    def checksum(self) -> int:
        """The checksum the bytes before the last one call for.

        Correction: reduced to one byte with `& 0xFF`, as in `build()`; the original gives -1 to -3 for a byte sum
        ending in `0xFD` to `0xFF`, so such a frame never counts as valid.

        Returns:
            `(0xFC - (sum & 0xFF)) & 0xFF` over every byte but the last.

        """
        return (0xFC - (sum(self.bytes[0:-1]) & 0xFF)) & 0xFF

    @property
    def type(self) -> int:
        """The frame type, header byte 1.

        Returns:
            The type byte.

        """
        return self.bytes[1]

    @property
    def complete(self) -> bool:
        """Whether every byte the header announced has arrived.

        Returns:
            True once the data length is known and the frame holds header, data and checksum.

        """
        return self.data_len is not None and len(self.bytes) == HEADER_LEN + self.data_len + 1

    @property
    def valid(self) -> bool:
        """Whether the frame is complete and its last byte is its checksum.

        Returns:
            True for a complete frame with a matching checksum.

        """
        return self.complete and self.checksum == self.bytes[-1]

    @property
    def data(self) -> list[int]:
        """The data bytes, between the 5-byte header and the checksum.

        Returns:
            The data bytes.

        """
        return self.bytes[HEADER_LEN:-1]


def main(
    argv: Sequence[str] | None = None,
    *,
    serial_factory: SerialFactory = open_serial,
    clock: Callable[[], float] = _time,
    sleep: Callable[[float], None] = _sleep,
) -> int:
    """Log at DEBUG level everything the unit sends, as the original does when run as a script, until Ctrl-C.

    Args:
        argv: The command line, program name first; `sys.argv` when None.
        serial_factory: Opens the port.
        clock: The heat pump's clock.
        sleep: Waits one second between two `loop()` calls, and is the heat pump's sleep.

    Returns:
        0 after Ctrl-C; 1 when no serial port was given.

    """
    args: list[str] = list(sys.argv if argv is None else argv)
    log.setLevel(logging.DEBUG)
    console: logging.StreamHandler[TextIO] = logging.StreamHandler()
    log.addHandler(console)
    if len(args) >= 2:
        hp: HeatPump = HeatPump(args[1], serial_factory=serial_factory, clock=clock, sleep=sleep)
        hp.connect()
        while True:
            try:
                hp.loop()
                sleep(1)
            except KeyboardInterrupt:
                print("Exiting.")
                return 0

    print("Expected the first argument to be a serial port.")
    return 1
