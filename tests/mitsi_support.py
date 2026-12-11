"""Shared tools for the `ac_control.mitsi` tests: frames, a scripted serial port, a fake clock and the saved original.

The original library is loaded from `docs/references/code/` exactly as it is saved, with a stand-in `serial` module
(the original imports pyserial when it is imported) and a stand-in for its `time` module, so the tests can compare it
with the port without hardware and without waiting:

    clock = FakeClock()
    serial_module = StubSerialModule()
    original = load_original(clock, serial_module)
    hp = original.mitsi.HeatPump("/dev/ttyAMA0")
    hp.connect()                        # serial_module.port records the connect frame

`load_original(..., corrections=...)` loads the same saved source with exact text substitutions, each of which must
occur once: the tests use it to compare the port with the original plus the port's two corrections.

Every checksum the tests expect comes from `reference_checksum`, SwiCago's formula, never from the code under test.

"""

from __future__ import annotations

import sys
import types
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
REFERENCE_CODE: Path = REPO_ROOT / "docs" / "references" / "code"
MINISPLITPI_DIR: Path = REFERENCE_CODE / "MiniSplitPi"
MQMITSI_DIR: Path = REFERENCE_CODE / "MQMitsi"

# The reported attributes of both libraries, in their order.
REPORTED: tuple[str, ...] = ("power", "mode", "temp", "fan", "vane", "dir", "room_temp")


def reference_checksum(frame_without_checksum: Iterable[int]) -> int:
    """Return the CN105 checksum as SwiCago `checkSum()` computes it, independent of both libraries.

    Args:
        frame_without_checksum: Every frame byte before the checksum, including the `0xFC` start byte.

    Returns:
        The checksum byte: 0xFC minus the sum of the bytes, kept to its low byte.

    """
    return (0xFC - sum(frame_without_checksum)) & 0xFF


def original_checksum(frame_without_checksum: Iterable[int]) -> int:
    """Return the checksum as the original `mitsi.py` writes it, `0xFC - (sum & 0xFF)`, which can be negative.

    Args:
        frame_without_checksum: Every frame byte before the checksum.

    Returns:
        The original's value: -3 to 0xFC.

    """
    return 0xFC - (sum(frame_without_checksum) & 0xFF)


def make_frame(packet_type: int, data: Sequence[int], header: Sequence[int] = (0x01, 0x30)) -> bytes:
    """Build a frame with the reference checksum.

    Args:
        packet_type: The type byte, such as `0x62`.
        data: The data bytes.
        header: The two bytes after the type.

    Returns:
        `0xFC`, the type, the header bytes, the length, the data and the checksum.

    """
    body: list[int] = [0xFC, packet_type, *header, len(data), *data]
    return bytes([*body, reference_checksum(body)])


def settings_data(
    power: int = 0x00,
    mode: int = 0x03,
    temp: int = 0x09,
    fan: int = 0x00,
    vane: int = 0x00,
    wide: int = 0x03,
    byte11: int = 0x00,
) -> list[int]:
    """Return the 16 data bytes of a settings reply (`0x62`, data byte 0 = `0x02`).

    Args:
        power: Data byte 3.
        mode: Data byte 4.
        temp: Data byte 5, the one-byte set temperature.
        fan: Data byte 6.
        vane: Data byte 7.
        wide: Data byte 10, the wide vane.
        byte11: Data byte 11, the half-degree set temperature (`0x80 + 2 x C`) of units that have it.

    Returns:
        The data bytes.

    """
    data: list[int] = [0x00] * 16
    data[0] = 0x02
    data[3], data[4], data[5], data[6], data[7], data[10], data[11] = power, mode, temp, fan, vane, wide, byte11
    return data


def settings_reply(**fields: int) -> bytes:
    """Return a settings reply frame.

    Args:
        **fields: Data bytes by the names `settings_data` takes.

    Returns:
        The frame.

    """
    return make_frame(0x62, settings_data(**fields))


def room_reply(room: int = 0x0A, byte6: int = 0x00) -> bytes:
    """Return a room-temperature reply frame (`0x62`, data byte 0 = `0x03`).

    Args:
        room: Data byte 3, the room temperature minus 10.
        byte6: Data byte 6, the half-degree room temperature (`0x80 + 2 x C`) of units that have it.

    Returns:
        The frame.

    """
    data: list[int] = [0x00] * 16
    data[0], data[3], data[6] = 0x03, room, byte6
    return make_frame(0x62, data)


class ScriptedPort:
    """Stand-in for an open `serial.Serial` with `timeout=0`: reads return what has been fed, never waiting.

    Attributes:
        rx: Bytes fed and not read yet.
        written: Every write, as bytes, in order.
        written_types: The type of each object written, to check that frames go out as `bytearray`.
        read_sizes: The `size` of every read.
        clock: A clock each write moves on by `write_time`, so a clock read before a write differs from one after
            it; None for writes that take no time.
        write_time: How long a write takes on `clock`.

    """

    def __init__(self, clock: FakeClock | None = None, write_time: float = 0.0) -> None:
        """Start with nothing to read and nothing written.

        Args:
            clock: The clock writes move on, or None.
            write_time: Seconds each write takes on that clock.

        """
        self.rx: bytearray = bytearray()
        self.written: list[bytes] = []
        self.written_types: list[type] = []
        self.read_sizes: list[int] = []
        self.clock: FakeClock | None = clock
        self.write_time: float = write_time

    def feed(self, data: Iterable[int]) -> None:
        """Make bytes available to the next reads, as if the unit had sent them.

        Args:
            data: The bytes.

        """
        self.rx.extend(data)

    def read(self, size: int = 1) -> bytes:
        """Return up to `size` of the bytes fed so far.

        Args:
            size: Most bytes to return.

        Returns:
            The bytes, possibly none.

        """
        self.read_sizes.append(size)
        chunk: bytes = bytes(self.rx[:size])
        del self.rx[:size]
        return chunk

    def write(self, data: bytearray, /) -> int:
        """Record a frame sent to the unit.

        Args:
            data: The frame.

        Returns:
            The number of bytes.

        """
        self.written_types.append(type(data))
        self.written.append(bytes(data))
        if self.clock is not None:
            self.clock.advance(self.write_time)
        return len(data)


class FakeClock:
    """A clock that moves when told to, when something sleeps on it, and, given a tick, on every read.

    With a tick, the time a reading returns depends on how many readings came before it, so comparing two libraries'
    clocks after the same steps also compares how often, and in what order, they read the time.

    Attributes:
        now: The time in seconds.
        sleeps: Every sleep asked for, in order.
        tick: How far each read moves the clock on, after returning the time.
        reads: How many times the clock was read.

    """

    def __init__(self, start: float = 1000.0, tick: float = 0.0) -> None:
        """Start the clock.

        Args:
            start: The first time it reads.
            tick: Seconds each read moves the clock on.

        """
        self.now: float = start
        self.sleeps: list[float] = []
        self.tick: float = tick
        self.reads: int = 0

    def __call__(self) -> float:
        """Read the clock, then move it on by the tick.

        Returns:
            The time in seconds.

        """
        value: float = self.now
        self.now += self.tick
        self.reads += 1
        return value

    def sleep(self, seconds: float) -> None:
        """Move the clock on instead of waiting.

        Args:
            seconds: The sleep asked for.

        """
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        """Move the clock on without recording a sleep.

        Args:
            seconds: How far.

        """
        self.now += seconds


class StubSerialModule(types.ModuleType):
    """Stand-in for the `serial` package: `Serial(...)` records its arguments and returns one `ScriptedPort`.

    Attributes:
        PARITY_EVEN: pyserial's constant for even parity.
        port: The port every `Serial(...)` returns.
        opened: The positional and keyword arguments of every `Serial(...)`.

    """

    PARITY_EVEN: str = "E"

    def __init__(self) -> None:
        """Create the module with a fresh port."""
        super().__init__("serial")
        self.port: ScriptedPort = ScriptedPort()
        self.opened: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def Serial(self, *args: Any, **kwargs: Any) -> ScriptedPort:
        """Record the arguments and return the port.

        Args:
            *args: Positional arguments.
            **kwargs: Keyword arguments.

        Returns:
            The scripted port.

        """
        self.opened.append((args, kwargs))
        return self.port


@dataclass
class Original:
    """The saved original library, loaded for one test.

    Attributes:
        mitsi: The loaded `mitsi.py`.
        lookup: The loaded `mitsi_lookup.py`.
        serial: The stand-in `serial` module it opens ports with.
        clock: The clock its `time.time()` and `time.sleep()` use.

    """

    mitsi: Any
    lookup: Any
    serial: StubSerialModule
    clock: FakeClock


def _exec_file(name: str, path: Path, corrections: Sequence[tuple[str, str]] = ()) -> types.ModuleType:
    """Run a Python file as a module of the given name, from its source, without adding it to `sys.modules`.

    The source is compiled here rather than imported, so no `__pycache__` is written next to the saved copies and no
    stale one can be read instead of them.

    Args:
        name: The module's `__name__`.
        path: The file.
        corrections: `(old, new)` text substitutions made in the source first; each `old` must occur exactly once.

    Returns:
        The executed module.

    Raises:
        ValueError: If a substitution's text does not occur exactly once.

    """
    source: str = path.read_text(encoding="utf-8")
    for old, new in corrections:
        if source.count(old) != 1:
            raise ValueError(f"{old!r} occurs {source.count(old)} times in {path}")
        source = source.replace(old, new)
    module: types.ModuleType = types.ModuleType(name)
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


def load_original(
    clock: FakeClock,
    serial_module: StubSerialModule,
    folder: Path = MINISPLITPI_DIR,
    corrections: Sequence[tuple[str, str]] = (),
) -> Original:
    """Load the saved `mitsi_lookup.py` and `mitsi.py`, unmodified, with stand-ins for `serial` and `time`.

    `mitsi.py` runs `import serial` and `from mitsi_lookup import ...` when it is imported, so the stand-in serial
    module and the loaded lookup module are in `sys.modules` while it loads, and taken out again afterwards. Its
    module-level `time` is then replaced, so `time.time()` reads `clock` and `time.sleep()` moves it.

    Args:
        clock: The clock the original reads and sleeps on.
        serial_module: The stand-in `serial` package.
        folder: `MINISPLITPI_DIR` (the default, MiniSplitPi's Python 3 copy) or `MQMITSI_DIR`.
        corrections: Exact text substitutions made in `mitsi.py`'s source as it loads; none by default, so the
            original runs unmodified.

    Returns:
        The loaded modules and their stand-ins.

    """
    saved: dict[str, types.ModuleType | None] = {name: sys.modules.get(name) for name in ("serial", "mitsi_lookup")}
    try:
        lookup: types.ModuleType = _exec_file("mitsi_lookup", folder / "mitsi_lookup.py")
        sys.modules["mitsi_lookup"] = lookup
        sys.modules["serial"] = serial_module
        mitsi: types.ModuleType = _exec_file("mitsi_original", folder / "mitsi.py", corrections)
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    setattr(mitsi, "time", types.SimpleNamespace(time=clock, sleep=clock.sleep))
    return Original(mitsi=mitsi, lookup=lookup, serial=serial_module, clock=clock)
