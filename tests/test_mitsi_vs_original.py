"""Compare `ac_control.mitsi` with the saved original library, which these tests load and run as the oracle.

The original is `docs/references/code/MiniSplitPi/mitsi.py` and `mitsi_lookup.py` (Hadley Rich's library with
MiniSplitPi's Python 3 change), loaded unmodified with a stand-in `serial` module and a fake clock
(`tests/mitsi_support.py`). Both libraries get the same inputs and must give the same bytes, values and log lines.
The only allowed differences are the port's two corrections, and every test that meets one says which:

- Correction 1, the one-byte checksum: where the byte sum before the checksum ends in 0xFD, 0xFE or 0xFF, the
  original's checksum is -1, -2 or -3 (it cannot send such a frame and rejects such a reply); the port's is that
  value `& 0xFF`.
- Correction 2, a 0xFC inside a frame: the original restarts the frame there and loses it; the port reads on.

`corrected_original` is the same saved source with the two corrections typed into it as text (`CORRECTIONS`): the
port must match it everywhere, also on the inputs a correction applies to and on noise of any byte value.

"""

from __future__ import annotations

import copy
import itertools
import logging
import random
import re
import sys
import time
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from unittest import mock

import pytest

import ac_control.mitsi
from ac_control.mitsi import HeatPump, Packet, mitsi_lookup, open_serial
from tests.mitsi_support import (
    MQMITSI_DIR,
    REFERENCE_CODE,
    REPORTED,
    FakeClock,
    Original,
    ScriptedPort,
    StubSerialModule,
    load_original,
    make_frame,
    original_checksum,
    reference_checksum,
    room_reply,
    settings_reply,
)

SETTINGS: tuple[str, ...] = ("power", "mode", "temp", "fan", "vane", "dir")
TABLES: dict[str, str] = {
    "power": "POWER",
    "mode": "MODE",
    "temp": "TEMP",
    "fan": "FAN",
    "vane": "VANE",
    "dir": "DIR",
}
# The base states the set-packet sweeps start from: the state of MQMitsi's README, and one where every setting
# differs from it, so that every value differs from at least one base.
BASE_A: dict[str, Any] = {
    "power": "OFF",
    "mode": "COOL",
    "temp": 22,
    "fan": "AUTO",
    "vane": "AUTO",
    "dir": "|",
    "room_temp": 20,
}
BASE_B: dict[str, Any] = {
    "power": "ON",
    "mode": "HEAT",
    "temp": 30.5,
    "fan": "QUIET",
    "vane": "SWING",
    "dir": "<<",
    "room_temp": 25,
}
# Real replies: MQMitsi README.md, and MitsubishiCN105ESPHome/MitsubishiCN105ESPHome captures
# (tests/pi_standalone names each).
README_CONNECT_ACK: bytes = bytes.fromhex("fc7a01300100" + "54")
README_ROOM_20: bytes = bytes.fromhex("fc62013010" + "0300000a0000a8" + "00" * 9 + "a8")
README_SETTINGS_ON_COOL_20: bytes = bytes.fromhex("fc62013010" + "02000001030b0000000003a800000000" + "a1")
README_ROOM_21: bytes = bytes.fromhex("fc62013010" + "0300000b0000aa" + "00" * 9 + "a5")
README_SETTINGS_OFF_COOL_22: bytes = bytes.fromhex("fc62013010" + "0200000003090000000003ac00000000" + "a0")
CAPTURES: list[bytes] = [
    README_CONNECT_ACK,
    README_ROOM_20,
    README_SETTINGS_ON_COOL_20,
    README_ROOM_21,
    README_SETTINGS_OFF_COOL_22,
    bytes.fromhex("fc62013010" + "02000001011a00000000" + "03ab00000000" + "91"),
    bytes.fromhex("fc62013010" + "02000000011c00000000" + "03a700000000" + "94"),
    bytes.fromhex("fc62013010" + "02000000080900010000" + "03ac00000000" + "9a"),
    bytes.fromhex("fc62013010" + "02000001011a03070000" + "03ab00000000" + "87"),
    bytes.fromhex("fc62013010" + "0300000d0000ae000000" + "000000000000" + "9f"),
    bytes.fromhex("fc62013010" + "06" + "00" * 15 + "57"),
    # Synthetic frames of tests/pi_standalone/test_cn105_minisplitpi_frames.py.
    bytes.fromhex("fc62013010" + "02000001021901040000010000000000" + "39"),
    bytes.fromhex("fc62013010" + "02000001091a0000000003ab00000000" + "89"),
    bytes.fromhex("fc62013010" + "0200000103090000000000ac00000000" + "a2"),
    bytes.fromhex("fc62013010" + "0200000103090000000083ac00000000" + "1f"),
    bytes.fromhex("fc62013010" + "0300000d0000af" + "00" * 9 + "9e"),
    bytes.fromhex("fc62013010" + "0600005901" + "00" * 11 + "fd"),
    bytes.fromhex("fc62013010" + "0600005a01" + "00" * 11 + "fc"),
]


# The port's two corrections as text substitutions in the saved `mitsi.py`, typed from its lines 125, 245 and 250.
CORRECTIONS: tuple[tuple[str, str], ...] = (
    (
        "c.bytes.append(0xFC - (sum(c.bytes) & 0xFF))",
        "c.bytes.append((0xFC - (sum(c.bytes) & 0xFF)) & 0xFF)",
    ),
    (
        "return 0xFC - (sum(self.bytes[0:-1]) & 0xFF)",
        "return (0xFC - (sum(self.bytes[0:-1]) & 0xFF)) & 0xFF",
    ),
    (
        "            if val == 0xFC:\n",
        "            if val == 0xFC and not (self.current_packet is not None and ("
        "self.current_packet.data_len is None or "
        "len(self.current_packet.bytes) < HEADER_LEN + self.current_packet.data_len + 1)):\n",
    ),
)


@pytest.fixture
def corrected_original() -> Original:
    """Load the saved original afresh with the port's two corrections typed into its source.

    Returns:
        The corrected original.

    """
    return load_original(FakeClock(), StubSerialModule(), corrections=CORRECTIONS)


@pytest.fixture
def original() -> Original:
    """Load the saved original afresh for one test.

    Returns:
        The original, its stand-in serial module and its clock.

    """
    return load_original(FakeClock(), StubSerialModule())


@pytest.fixture(scope="module")
def shared_original() -> Original:
    """Load the saved original once for the sweeps, which build fresh heat pumps and never use its clock.

    Returns:
        The original.

    """
    return load_original(FakeClock(), StubSerialModule())


def correction_1_applies(frame: list[int] | bytes) -> bool:
    """Tell whether the original's checksum for this frame is negative.

    Args:
        frame: A whole frame, checksum last.

    Returns:
        True when the byte sum before the checksum ends in 0xFD, 0xFE or 0xFF.

    """
    return original_checksum(frame[:-1]) < 0


def correction_2_applies(frame: bytes) -> bool:
    """Tell whether a frame holds 0xFC after its start byte, where the original would restart it.

    Args:
        frame: A whole frame.

    Returns:
        True when 0xFC appears after the first byte.

    """
    return 0xFC in frame[1:]


def test_the_tables_are_the_originals(shared_original: Original) -> None:
    """The port has the original's tables: the same names, pairs, order, key types and table names.

    Args:
        shared_original: The original.

    """
    original_tables: dict[str, Any] = {
        name: value for name, value in vars(shared_original.lookup).items() if type(value).__name__ == "LookupDict"
    }
    assert sorted(original_tables) == sorted(mitsi_lookup.__all__[:-1])
    for name, original_table in original_tables.items():
        ported: mitsi_lookup.LookupDict[Any, int] = getattr(mitsi_lookup, name)
        assert list(ported.items()) == list(original_table.items()), name
        assert [type(key) for key in ported] == [type(key) for key in original_table], name
        assert ported.name == original_table.name


def test_every_byte_looks_up_as_in_the_original(shared_original: Original, caplog: pytest.LogCaptureFixture) -> None:
    """For every table and all 256 byte values, `lookup` gives the original's name and logs the original's message.

    Args:
        shared_original: The original.
        caplog: Captures both libraries' errors.

    """
    for name in mitsi_lookup.__all__[:-1]:
        caplog.clear()
        original_names: list[object] = [getattr(shared_original.lookup, name).lookup(byte) for byte in range(256)]
        original_log: list[str] = [record.getMessage() for record in caplog.records]
        caplog.clear()
        ported_names: list[object] = [getattr(mitsi_lookup, name).lookup(byte) for byte in range(256)]
        assert ported_names == original_names
        assert [type(found) for found in ported_names] == [type(found) for found in original_names]
        assert [record.getMessage() for record in caplog.records] == original_log


def test_build_makes_the_originals_frames(shared_original: Original) -> None:
    """For 3000 random types and data and every data length, `Packet.build` gives the original's bytes.

    Correction 1 applies where the original's last byte is negative; the port's is then that value `& 0xFF`.

    Args:
        shared_original: The original.

    """
    rng: random.Random = random.Random(20261203)
    cases: list[tuple[int, list[int]]] = [(0x41, [0x00] * length) for length in range(40)]
    cases += [(rng.randrange(256), [rng.randrange(256) for _ in range(rng.randrange(24))]) for _ in range(3000)]
    corrected: int = 0
    for packet_type, data in cases:
        original_bytes: list[int] = shared_original.mitsi.Packet.build(packet_type, data).bytes
        ported: Packet = Packet.build(packet_type, data)
        if original_bytes[-1] < 0:
            corrected += 1
            assert ported.bytes == [*original_bytes[:-1], original_bytes[-1] & 0xFF], "correction 1"
        else:
            assert ported.bytes == original_bytes
        assert ported.bytes[-1] == reference_checksum(ported.bytes[:-1])
    assert corrected > 0


def test_received_frames_check_as_in_the_original(shared_original: Original) -> None:
    """For a frame of every checksum residue, `checksum`, `valid`, `complete`, `type`, `data` and `str` agree.

    Correction 1: for the three residues where the original's checksum is negative, the original calls the frame
    invalid and the port valid.

    Args:
        shared_original: The original.

    """
    for residue in range(256):
        # Data byte 1 sets the byte sum's low byte; data byte 0 is 0x06 (status).
        filler: int = (residue - (0xFC + 0x62 + 0x01 + 0x30 + 0x10 + 0x06)) % 256
        frame: bytes = make_frame(0x62, [0x06, filler] + [0x00] * 14)
        assert sum(frame[:-1]) & 0xFF == residue
        original_packet: Any = shared_original.mitsi.Packet()
        ported: Packet = Packet()
        for packet in (original_packet, ported):
            packet.bytes = list(frame)
            packet.data_len = frame[4]
        assert (ported.complete, ported.type, ported.data) == (
            original_packet.complete,
            original_packet.type,
            original_packet.data,
        )
        assert str(ported) == str(original_packet)
        if residue in (0xFD, 0xFE, 0xFF):
            assert (original_packet.checksum, original_packet.valid) == (0xFC - residue, False), "correction 1"
            assert (ported.checksum, ported.valid) == (frame[-1], True), "correction 1"
        else:
            assert (
                (ported.checksum, ported.valid)
                == (original_packet.checksum, original_packet.valid)
                == (
                    frame[-1],
                    True,
                )
            )


def _heat_pumps(original: Original, state: dict[str, object]) -> tuple[Any, HeatPump]:
    """Make an original and a ported heat pump with the same reported attributes.

    Args:
        original: The original.
        state: The attributes.

    Returns:
        The original's heat pump and the port's.

    """
    original_hp: Any = original.mitsi.HeatPump()
    ported: HeatPump = HeatPump()
    for name, value in state.items():
        setattr(original_hp, name, value)
        setattr(ported, name, value)
    return original_hp, ported


def _compare_diffs(original_hp: Any, ported: HeatPump, original_wanted: Any, ported_wanted: HeatPump) -> str:
    """Compare the two `diff()` results and say what happened.

    Args:
        original_hp: The original's current heat pump.
        ported: The port's current heat pump.
        original_wanted: The original's wanted heat pump.
        ported_wanted: The port's wanted heat pump.

    Returns:
        `"same"`, `"none"` (both None) or `"correction 1"`.

    """
    original_packet: Any = original_hp.diff(original_wanted)
    ported_packet: Packet | None = ported.diff(ported_wanted)
    if original_packet is None:
        assert ported_packet is None
        return "none"
    assert ported_packet is not None
    if original_packet.bytes[-1] < 0:
        assert ported_packet.bytes == [*original_packet.bytes[:-1], original_packet.bytes[-1] & 0xFF]
        return "correction 1"
    assert ported_packet.bytes == original_packet.bytes
    return "same"


@pytest.mark.parametrize("base", [BASE_A, BASE_B], ids=["base A", "base B"])
@pytest.mark.parametrize("setting", SETTINGS)
def test_every_single_setting_change_sends_the_originals_bytes(
    shared_original: Original, base: dict[str, object], setting: str
) -> None:
    """Each value of each setting, from each base, wanted as `set()` stores it: the original's set packet.

    The temperature is tried as the number and as the string MiniSplitPi passes on. The only correction met is the
    wide vane to "NA" alone (byte sum 0x1FF), which the original cannot send.

    Args:
        shared_original: The original.
        base: The current state.
        setting: The setting changed.

    """
    outcomes: list[tuple[object, str]] = []
    for value in getattr(mitsi_lookup, TABLES[setting]):
        for wanted_value in (value, str(value)) if setting == "temp" else (value,):
            original_hp, ported = _heat_pumps(shared_original, base)
            original_wanted: Any = copy.copy(original_hp)
            ported_wanted: HeatPump = copy.copy(ported)
            original_wanted.from_dict({setting: wanted_value})
            ported_wanted.from_dict({setting: wanted_value})
            outcomes.append((wanted_value, _compare_diffs(original_hp, ported, original_wanted, ported_wanted)))
    corrected: list[object] = [value for value, outcome in outcomes if outcome == "correction 1"]
    assert corrected == (["NA"] if setting == "dir" and base["dir"] != "NA" else [])
    unchanged: list[object] = [value for value, outcome in outcomes if outcome == "none"]
    assert unchanged == [value for value, _ in outcomes if value == base[setting] or str(value) == str(base[setting])]


@pytest.mark.parametrize("start", ["base A", "unknown"])
def test_every_combination_of_the_six_settings_sends_the_originals_bytes(shared_original: Original, start: str) -> None:
    """All 107,520 combinations of the six settings' values, from base A and from a heat pump that knows nothing.

    From base A the settings equal to it are left out of the packet, so this covers every subset of settings
    changed together. Correction 1 applies to the combinations whose byte sum ends in 0xFD to 0xFF.

    Args:
        shared_original: The original.
        start: The current state.

    """
    state: dict[str, object] = BASE_A if start == "base A" else {}
    original_hp, ported = _heat_pumps(shared_original, state)
    original_wanted, ported_wanted = _heat_pumps(shared_original, state)
    counts: dict[str, int] = {"same": 0, "none": 0, "correction 1": 0}
    for values in itertools.product(*(list(getattr(mitsi_lookup, TABLES[name])) for name in SETTINGS)):
        for name, value in zip(SETTINGS, values, strict=True):
            setattr(original_wanted, name, value)
            setattr(ported_wanted, name, value)
        counts[_compare_diffs(original_hp, ported, original_wanted, ported_wanted)] += 1
    assert sum(counts.values()) == 2 * 5 * 32 * 6 * 7 * 8
    if start == "base A":
        assert counts["none"] == 1
        assert counts["correction 1"] > 0
    else:
        assert counts == {"same": 107520, "none": 0, "correction 1": 0}


def _decode_by_loop(hp: Any, frame: bytes) -> tuple[dict[str, object], dict[int, bytes], str]:
    """Feed one frame to a fresh heat pump's `loop()` and report what it decoded.

    Args:
        hp: A heat pump of either library.
        frame: The frame.

    Returns:
        The reported attributes, the packet history as bytes, and the exception raised (empty when none).

    """
    port: ScriptedPort = ScriptedPort()
    hp.ser = port
    port.feed(frame)
    raised: str = ""
    try:
        while port.rx:
            hp.loop()
    except Exception as exc:
        raised = type(exc).__name__
    return hp.to_dict(), {key: bytes(packet.bytes) for key, packet in hp.packet_history.items()}, raised


def _decode_by_oracle(original: Original, frame: bytes) -> dict[str, object]:
    """Decode a frame with the original's own decoding, bypassing its framing and checksum.

    The frame is put in a heat pump's `current_packet` and decoded the way the original's `loop()` decodes a valid
    frame: `map_set_packet_to_attributes()` for data byte 0 = 0x02, `ROOM_TEMP.lookup(data[3])` for 0x03.

    Args:
        original: The original.
        frame: The frame.

    Returns:
        The reported attributes.

    """
    hp: Any = original.mitsi.HeatPump()
    packet: Any = original.mitsi.Packet()
    packet.bytes = list(frame)
    packet.data_len = frame[4]
    hp.current_packet = packet
    if packet.data[0] == 0x02:
        hp.map_set_packet_to_attributes()
    if packet.data[0] == 0x03:
        hp.room_temp = original.lookup.ROOM_TEMP.lookup(packet.data[3])
    return hp.to_dict()


def reply_corpus() -> list[bytes]:
    """Return the reply frames both libraries decode in the corpus test.

    The real and synthetic captures; every value of every table in a settings reply, one setting at a time; every
    byte value 0x00 to 0xFF in each decoded settings byte; 3000 random settings replies of table values (data byte
    11 random too); every byte value as a room temperature; and status, acknowledgement and connect replies.

    Returns:
        The frames.

    """
    frames: list[bytes] = list(CAPTURES)
    positions: dict[str, str] = {
        "power": "power",
        "mode": "mode",
        "temp": "temp",
        "fan": "fan",
        "vane": "vane",
        "dir": "wide",
    }
    for setting, keyword in positions.items():
        for byte in getattr(mitsi_lookup, TABLES[setting]).values():
            frames.append(settings_reply(**{keyword: byte}))
        for byte in range(256):
            frames.append(settings_reply(**{keyword: byte}))
    rng: random.Random = random.Random(3)
    for _ in range(3000):
        chosen: dict[str, int] = {
            keyword: rng.choice(list(getattr(mitsi_lookup, TABLES[setting]).values()))
            for setting, keyword in positions.items()
        }
        frames.append(settings_reply(**chosen, byte11=rng.randrange(256)))
    frames += [room_reply(room=byte, byte6=(0x80 + 2 * byte) & 0xFF) for byte in range(256)]
    frames += [make_frame(0x62, [0x06, 0x00, 0x00, byte, byte & 1] + [0x00] * 11) for byte in range(256)]
    frames += [make_frame(0x61, [0x00] * 16), make_frame(0x7A, [0x00]), make_frame(0x62, [0x09] + [0x00] * 15)]
    return frames


def test_the_reply_corpus_decodes_as_in_the_original(
    shared_original: Original, caplog: pytest.LogCaptureFixture
) -> None:
    """Every corpus reply decodes to the original's values, through `loop()` and through the original's decoding.

    The port's `loop()` always gives what the original's own decoding gives from the frame. The original's `loop()`
    gives the same, except for the frames a correction applies to, which it loses: correction 1 (checksum 0xFD to
    0xFF, rejected as invalid) and correction 2 (0xFC after the start byte, where it restarts). Both are met here.

    Args:
        shared_original: The original.
        caplog: Keeps the lookup errors out of the output.

    """
    caplog.set_level(logging.CRITICAL)
    caplog.set_level(logging.CRITICAL, logger="ac_control.mitsi")
    corpus: list[bytes] = reply_corpus()
    counts: dict[str, int] = {"same": 0, "correction 1": 0, "correction 2": 0}
    for frame in corpus:
        oracle: dict[str, object] = _decode_by_oracle(shared_original, frame)
        ported, ported_history, ported_raised = _decode_by_loop(HeatPump(), frame)
        original, original_history, _ = _decode_by_loop(shared_original.mitsi.HeatPump(), frame)
        assert (ported, ported_history, ported_raised) == (oracle, {frame[5]: frame}, ""), frame.hex()
        assert [type(value) for value in ported.values()] == [type(value) for value in oracle.values()]
        if correction_1_applies(frame) or correction_2_applies(frame):
            assert original_history.get(frame[5]) != frame, frame.hex()
            counts["correction 1" if correction_1_applies(frame) else "correction 2"] += 1
        else:
            assert (original, original_history) == (ported, ported_history), frame.hex()
            counts["same"] += 1
    assert counts["correction 1"] > 0
    assert counts["correction 2"] > 0
    assert sum(counts.values()) == len(corpus) > 5000


# In a twin, every clock read moves that side's clock on by CLOCK_TICK and every write by WRITE_TIME.
CLOCK_TICK: float = 0.001
WRITE_TIME: float = 0.05


@dataclass
class Twin:
    """An original and a ported heat pump fed the same bytes, clocks and commands, step by step.

    Attributes:
        original: The original library.
        original_hp: The original's heat pump.
        ported: The port's heat pump.
        original_port: The original's scripted port.
        ported_port: The port's scripted port.
        original_clock: The original's clock.
        ported_clock: The port's clock.
        raised: The last step's exceptions, original and port, as `(type name, args)`.

    """

    original: Original
    original_hp: Any
    ported: HeatPump
    original_port: ScriptedPort
    ported_port: ScriptedPort
    original_clock: FakeClock
    ported_clock: FakeClock
    raised: tuple[tuple[str, tuple[Any, ...]] | None, tuple[str, tuple[Any, ...]] | None] = (None, None)

    @classmethod
    def connect(cls, original: Original) -> Twin:
        """Connect a heat pump of each library to its own scripted port and its own clock at 1000 s.

        Each clock moves on `CLOCK_TICK` every time it is read and `WRITE_TIME` every time its port is written to,
        so `last_send` and the clock's time after a step show how many times, and on which side of each write,
        the library read the clock.

        Args:
            original: The original library; its module clock is replaced by a fresh one.

        Returns:
            The twin.

        """
        original_clock: FakeClock = FakeClock(tick=CLOCK_TICK)
        ported_clock: FakeClock = FakeClock(tick=CLOCK_TICK)
        original.mitsi.time = types.SimpleNamespace(time=original_clock, sleep=original_clock.sleep)
        original.serial.port = ScriptedPort(original_clock, WRITE_TIME)
        original_hp: Any = original.mitsi.HeatPump("/dev/ttyAMA0")
        original_hp.connect()
        ported_port: ScriptedPort = ScriptedPort(ported_clock, WRITE_TIME)
        ported: HeatPump = HeatPump(
            "/dev/ttyAMA0", serial_factory=lambda name: ported_port, clock=ported_clock, sleep=ported_clock.sleep
        )
        ported.connect()
        return cls(original, original_hp, ported, original.serial.port, ported_port, original_clock, ported_clock)

    def feed(self, data: bytes) -> None:
        """Make bytes arrive on both ports.

        Args:
            data: The bytes.

        """
        self.original_port.feed(data)
        self.ported_port.feed(data)

    def advance(self, seconds: float) -> None:
        """Move both clocks on.

        Args:
            seconds: How far.

        """
        self.original_clock.advance(seconds)
        self.ported_clock.advance(seconds)

    def set(self, state: dict[str, object]) -> None:
        """Ask both for the same settings.

        Args:
            state: The wanted settings.

        """
        self.original_hp.set(dict(state))
        self.ported.set(dict(state))

    def loop(self) -> None:
        """Run one `loop()` of each, recording what each raised."""
        outcomes: list[tuple[str, tuple[Any, ...]] | None] = []
        for hp in (self.original_hp, self.ported):
            try:
                hp.loop()
                outcomes.append(None)
            except Exception as exc:
                outcomes.append((type(exc).__name__, exc.args))
        self.raised = (outcomes[0], outcomes[1])

    def observed(self, side: str) -> dict[str, object]:
        """Return everything one side shows: attributes, flags, wanted state, timing, history and what it wrote.

        Args:
            side: `"original"` or `"ported"`.

        Returns:
            The observations.

        """
        hp: Any = self.original_hp if side == "original" else self.ported
        port: ScriptedPort = self.original_port if side == "original" else self.ported_port
        clock: FakeClock = self.original_clock if side == "original" else self.ported_clock
        return {
            "state": hp.to_dict(),
            "types": [type(value) for value in hp.to_dict().values()],
            "dirty": hp.dirty,
            "valid": hp.valid,
            "wanted": dict(hp.wanted_state),
            "index": hp.info_packet_index,
            "last_send": hp.last_send,
            "current": None if hp.current_packet is None else list(hp.current_packet.bytes),
            "history": {key: list(packet.bytes) for key, packet in hp.packet_history.items()},
            "written": list(port.written),
            "written_types": list(port.written_types),
            "unread": bytes(port.rx),
            "now": clock.now,
            "clock_reads": clock.reads,
            "sleeps": list(clock.sleeps),
        }

    def assert_same(self) -> None:
        """Both sides raised the same and show the same."""
        assert self.raised[0] == self.raised[1]
        assert self.observed("ported") == self.observed("original")


def test_connect_opens_and_writes_as_the_original(original: Original, monkeypatch: pytest.MonkeyPatch) -> None:
    """`connect()` opens the port with the original's `serial.Serial` arguments and writes the same connect frame.

    Args:
        original: The original.
        monkeypatch: Puts a stand-in `serial` module in place for the port's `open_serial`.

    """
    original_hp: Any = original.mitsi.HeatPump("/dev/ttyAMA0")
    original_hp.connect()
    stub: StubSerialModule = StubSerialModule()
    monkeypatch.setitem(sys.modules, "serial", stub)
    ported: HeatPump = HeatPump("/dev/ttyAMA0")
    ported.connect()
    assert ported.serial_factory is open_serial
    assert stub.opened == original.serial.opened == [(("/dev/ttyAMA0", 2400), {"parity": "E", "timeout": 0})]
    assert stub.port.written == original.serial.port.written == [bytes.fromhex("fc5a013002ca01a8")]
    assert stub.port.written_types == original.serial.port.written_types == [bytearray]
    for name in ("", None):
        quiet: Any = original.mitsi.HeatPump(name)
        quiet.connect()
        assert not hasattr(quiet, "ser")
    assert len(original.serial.opened) == 1


def test_a_new_heat_pump_matches_the_original(original: Original) -> None:
    """Fresh heat pumps, with and without keywords, show the same; `room_temp` given as a keyword is dropped by both.

    Args:
        original: The original.

    """
    with_colour: dict[str, Any] = {**BASE_A, "colour": "red"}
    for keywords in ({}, with_colour):
        original_hp: Any = original.mitsi.HeatPump("/dev/ttyAMA0", **keywords)
        ported: HeatPump = HeatPump("/dev/ttyAMA0", **keywords)
        assert ported.to_dict() == original_hp.to_dict()
        assert (ported.dirty, ported.valid) == (original_hp.dirty, original_hp.valid)
        assert ported.start_packet.bytes == original_hp.start_packet.bytes
        assert [packet.bytes for packet in ported.info_packets] == [packet.bytes for packet in original_hp.info_packets]
        assert hasattr(ported, "colour") == hasattr(original_hp, "colour") is False
    assert ported.room_temp is original_hp.room_temp is None


def test_to_dict_from_dict_valid_and_dirty_match_the_original(original: Original) -> None:
    """The same sequence of `from_dict`, attribute changes and dirty resets gives the same results.

    Args:
        original: The original.

    """
    original_hp: Any = original.mitsi.HeatPump()
    ported: HeatPump = HeatPump()
    steps: list[Callable[[Any], None]] = [
        lambda hp: setattr(hp, "dirty", False),
        lambda hp: hp.from_dict({"power": "ON", "mode": "", "temp": 0, "fan": None, "x": 1}),
        lambda hp: setattr(hp, "dirty", False),
        lambda hp: setattr(hp, "temp", 22),
        lambda hp: setattr(hp, "dirty", False),
        lambda hp: setattr(hp, "temp", 22.0),
        lambda hp: hp.from_dict(BASE_B),
        lambda hp: setattr(hp, "dirty", False),
        lambda hp: setattr(hp, "last_send", 5),
        lambda hp: setattr(hp, "vane", None),
    ]
    for step in steps:
        step(original_hp)
        step(ported)
        assert (ported.to_dict(), ported.dirty, ported.valid) == (
            original_hp.to_dict(),
            original_hp.dirty,
            original_hp.valid,
        )


Step = tuple[str, Any]

# Named sessions: ("feed", bytes), ("advance", seconds), ("set", state) and ("loop", None).
SESSIONS: dict[str, list[Step]] = {
    "README monitoring": [
        ("loop", None),
        ("feed", README_CONNECT_ACK),
        ("advance", 1.25),
        ("loop", None),
        ("feed", README_SETTINGS_ON_COOL_20),
        ("advance", 1.25),
        ("loop", None),
        ("feed", README_ROOM_20),
        ("advance", 1.25),
        ("loop", None),
        ("feed", README_SETTINGS_ON_COOL_20),
        ("advance", 1.25),
        ("loop", None),
        ("loop", None),
    ],
    "README command": [
        ("feed", README_SETTINGS_ON_COOL_20 + README_ROOM_20),
        ("loop", None),
        ("loop", None),
        ("set", {"power": "ON", "temp": "18.0"}),
        ("advance", 0.5),
        ("loop", None),
        ("advance", 0.75),
        ("loop", None),
        ("advance", 1.5),
        ("loop", None),
        ("feed", settings_reply(power=0x01, mode=0x03, temp=0x0D, wide=0x03, byte11=0xA4)),
        ("advance", 1.5),
        ("loop", None),
        ("advance", 1.5),
        ("loop", None),
    ],
    "MiniSplitPi command with every setting": [
        ("feed", README_SETTINGS_OFF_COOL_22),
        ("loop", None),
        ("set", {"power": "ON", "mode": "HEAT", "temp": "21.5", "fan": "2", "vane": "SWING", "dir": "<<"}),
        ("advance", 2.0),
        ("loop", None),
        ("feed", settings_reply(power=0x01, mode=0x01, temp=0x1A, fan=0x03, vane=0x07, wide=0x01)),
        ("advance", 2.0),
        ("loop", None),
        ("advance", 2.0),
        ("loop", None),
    ],
    "split, back-to-back and noisy frames": [
        ("feed", README_SETTINGS_ON_COOL_20[:3]),
        ("loop", None),
        ("feed", README_SETTINGS_ON_COOL_20[3:9]),
        ("loop", None),
        ("feed", README_SETTINGS_ON_COOL_20[9:] + README_ROOM_21 + README_CONNECT_ACK),
        ("advance", 1.25),
        ("loop", None),
        ("loop", None),
        ("feed", b"\x00\x42" + README_ROOM_20 + b"\x13"),
        ("advance", 1.25),
        ("loop", None),
        ("loop", None),
        ("feed", README_ROOM_20[:-1] + b"\x00" + README_ROOM_20),
        ("loop", None),
        ("loop", None),
        ("loop", None),
    ],
    "unknown bytes and short frames": [
        ("feed", settings_reply(power=0x01, mode=0x09, temp=0x30, fan=0x04, vane=0x06, wide=0x83)),
        ("loop", None),
        ("feed", room_reply(room=0x40)),
        ("advance", 2.0),
        ("loop", None),
        ("feed", make_frame(0x62, [0x02, 0x00, 0x00, 0x01])),
        ("loop", None),
        ("feed", make_frame(0x7A, [])),
        ("loop", None),
        ("feed", make_frame(0x62, [0x03, 0x00, 0x00])),
        ("loop", None),
        ("feed", b"\x00\x13" + README_ROOM_21),
        ("advance", 2.0),
        ("loop", None),
        ("loop", None),
    ],
    "wanted values outside the tables": [
        ("feed", README_SETTINGS_ON_COOL_20),
        ("loop", None),
        ("set", {"mode": "cool"}),
        ("advance", 2.0),
        ("loop", None),
        ("advance", 2.0),
        ("loop", None),
        ("set", {"mode": "COOL", "temp": "warm"}),
        ("loop", None),
        ("set", {"temp": "15"}),
        ("loop", None),
    ],
}


@pytest.mark.parametrize("name", list(SESSIONS))
def test_sessions_write_the_same_frames_in_the_same_order(
    original: Original, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    """Scripted sessions: after every step both show the same state, history, writes, sleeps, errors and log lines.

    Args:
        original: The original.
        caplog: Captures both libraries' logs.
        name: The session.

    """
    # The port's loggers sit under `ac_control`, which the Django settings give their own level and handlers.
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="ac_control.mitsi")
    twin: Twin = Twin.connect(original)
    loops: int = 0
    for action, argument in SESSIONS[name]:
        if action == "loop":
            twin.loop()
            loops += 1
        else:
            getattr(twin, action)(argument)
        twin.assert_same()
    assert loops > 0
    assert len(twin.ported_port.written) > 1
    original_log: list[tuple[int, str]] = [
        (record.levelno, record.getMessage()) for record in caplog.records if record.name.startswith("mitsi")
    ]
    ported_log: list[tuple[int, str]] = [
        (record.levelno, record.getMessage()) for record in caplog.records if record.name.startswith("ac_control.mitsi")
    ]
    assert ported_log == original_log
    assert len(ported_log) > 1


def test_correction_1_in_a_session_the_original_cannot_send_the_wide_vane_na(original: Original) -> None:
    """Correction 1: asked for wide vane "NA" alone, the original raises `ValueError` before writing; the port sends.

    The two agree up to that step. The original then raises at every send, because its wanted state stays.

    Args:
        original: The original.

    """
    twin: Twin = Twin.connect(original)
    twin.feed(README_SETTINGS_ON_COOL_20)
    twin.loop()
    twin.assert_same()
    twin.set({"dir": "NA"})
    twin.advance(2.0)
    twin.loop()
    assert twin.raised == (("ValueError", ("byte must be in range(0, 256)",)), None)
    na_frame: bytes = bytes.fromhex("fc41013010" + "0180" + "00" * 14 + "fd")
    assert twin.ported_port.written[-2:] == [na_frame, bytes.fromhex("fc42013010" + "02" + "00" * 15 + "7b")]
    assert na_frame not in twin.original_port.written
    assert original_checksum(na_frame[:-1]) == -3
    twin.advance(2.0)
    twin.loop()
    assert twin.raised[0] == ("ValueError", ("byte must be in range(0, 256)",))


def test_correction_2_in_a_session_the_original_loses_a_reply_holding_0xfc(original: Original) -> None:
    """Correction 2: a settings reply ending in checksum 0xFC is lost by the original and read by the port.

    So the port sees the unit report the wanted mode, clears its wanted state and goes on to the room-temperature
    request; the original sends the set packet again.

    Args:
        original: The original.

    """
    twin: Twin = Twin.connect(original)
    twin.feed(README_SETTINGS_ON_COOL_20)
    twin.loop()
    twin.set({"mode": "HEAT"})
    twin.advance(2.0)
    twin.loop()
    twin.assert_same()
    # ON, HEAT, 20 C, as the README's reply but for the mode; data byte 12 (not decoded) brings the checksum to 0xFC.
    reply: bytes = make_frame(
        0x62, [0x02, 0x00, 0x00, 0x01, 0x01, 0x0B, 0x00, 0x00, 0x00, 0x00, 0x03, 0xA8, 0xA7, 0, 0, 0]
    )
    assert reply[-1] == 0xFC
    assert correction_2_applies(reply)
    twin.feed(reply)
    twin.advance(2.0)
    twin.loop()
    assert twin.raised == (None, None)
    assert twin.ported.mode == "HEAT"
    assert twin.original_hp.mode == "COOL"
    assert twin.ported.wanted_state == {}
    assert twin.original_hp.wanted_state == {"mode": "HEAT"}
    assert twin.ported_port.written[-1] == bytes.fromhex("fc42013010" + "03" + "00" * 15 + "7a")
    assert twin.original_port.written[-2][1] == 0x41


def _random_reply(rng: random.Random) -> bytes:
    """Return a random reply the unit could send, leaving out frames a correction applies to.

    Args:
        rng: The random source.

    Returns:
        The frame.

    """
    while True:
        kind: int = rng.randrange(6)
        if kind == 0:
            frame: bytes = settings_reply(
                power=rng.choice([0x00, 0x01]),
                mode=rng.choice([0x01, 0x02, 0x03, 0x07, 0x08, 0x09]),
                temp=rng.randrange(0x21),
                fan=rng.choice([0x00, 0x01, 0x02, 0x03, 0x05, 0x06]),
                vane=rng.choice([0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x07]),
                wide=rng.choice([0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x08, 0x0C]),
                byte11=rng.randrange(256),
            )
        elif kind == 1:
            frame = room_reply(room=rng.randrange(0x22))
        elif kind == 2:
            frame = make_frame(0x62, [0x06, 0x00, 0x00, rng.randrange(256), rng.randrange(2)] + [0x00] * 11)
        elif kind == 3:
            frame = README_CONNECT_ACK
        elif kind == 4:
            frame = make_frame(0x61, [0x00] * 16)
        else:
            frame = rng.choice(CAPTURES[:10])
        if not (correction_1_applies(frame) or correction_2_applies(frame)):
            return frame


def _random_wanted(rng: random.Random) -> dict[str, object]:
    """Return random wanted settings as `set()` is given them, now and then one outside its table.

    Args:
        rng: The random source.

    Returns:
        The settings.

    """
    wanted: dict[str, object] = {}
    for setting in rng.sample(SETTINGS, rng.randrange(1, 4)):
        value: object = rng.choice(list(getattr(mitsi_lookup, TABLES[setting])))
        wanted[setting] = str(value) if setting == "temp" and rng.random() < 0.5 else value
    if rng.random() < 0.05:
        wanted[rng.choice(SETTINGS)] = "bogus"
    return wanted


def _random_session(rng: random.Random) -> Iterator[Step]:
    """Yield the steps of a random session.

    Args:
        rng: The random source.

    Yields:
        Steps for `Twin`.

    """
    for _ in range(rng.randrange(10, 60)):
        roll: float = rng.random()
        if roll < 0.35:
            data: bytes = _random_reply(rng)
            if rng.random() < 0.1:
                data = bytes([rng.randrange(0xFC)]) + data
            cut: int = rng.randrange(len(data) + 1)
            yield ("feed", data[:cut])
            yield ("loop", None)
            yield ("feed", data[cut:])
        elif roll < 0.45:
            yield ("set", _random_wanted(rng))
        elif roll < 0.6:
            yield ("advance", rng.choice([0.25, 0.5, 1.0, 1.25, 2.0, 3.5]))
        elif roll < 0.62:
            yield ("set", {})
        yield ("loop", None)


def test_random_sessions_write_the_same_frames(shared_original: Original, caplog: pytest.LogCaptureFixture) -> None:
    """400 random sessions of replies (split anywhere, sometimes after a noise byte), commands, waits and loops.

    After every step both show the same. A session stops where the original raises `ValueError` because a set
    packet's checksum is negative (correction 1); such sessions are counted, and the port must have written that
    frame with the one-byte checksum. Replies a correction applies to are left out here (see the corpus test).

    Args:
        shared_original: The original.
        caplog: Keeps the lookup errors out of the output.

    """
    caplog.set_level(logging.CRITICAL)
    caplog.set_level(logging.CRITICAL, logger="ac_control.mitsi")
    rng: random.Random = random.Random(1203)
    steps: int = 0
    corrected: int = 0
    raised: int = 0
    for _ in range(400):
        twin: Twin = Twin.connect(shared_original)
        for action, argument in _random_session(rng):
            if action == "loop":
                twin.loop()
            else:
                getattr(twin, action)(argument)
            steps += 1
            if twin.raised[0] == ("ValueError", ("byte must be in range(0, 256)",)) and twin.raised[1] is None:
                sent: bytes = twin.ported_port.written[-2]
                assert sent[1] == 0x41
                assert original_checksum(sent[:-1]) < 0, "correction 1"
                corrected += 1
                break
            twin.assert_same()
            raised += twin.raised[0] is not None
    assert steps > 20000
    assert corrected > 0
    assert raised > 0


def test_mqmitsi_copy_differs_only_in_reading_bytes(original: Original) -> None:
    """MQMitsi's own `mitsi.py` reads characters (`ord(c)`): given text it decodes like MiniSplitPi's copy and the port.

    Given the bytes pyserial returns on Python 3 it raises `TypeError`, which is the one line MiniSplitPi changed.

    Args:
        original: MiniSplitPi's copy.

    """
    mqmitsi: Original = load_original(FakeClock(), StubSerialModule(), MQMITSI_DIR)
    frames: bytes = README_CONNECT_ACK + README_ROOM_21 + README_SETTINGS_OFF_COOL_22

    class TextPort(ScriptedPort):
        """A port that returns text, as pyserial did on Python 2."""

        def read(self, size: int = 1) -> Any:
            """Return the bytes as Latin-1 text.

            Args:
                size: Most bytes to return.

            Returns:
                The text.

            """
            return super().read(size).decode("latin-1")

    decoded: list[dict[str, object]] = []
    for hp, port in (
        (mqmitsi.mitsi.HeatPump(), TextPort()),
        (original.mitsi.HeatPump(), ScriptedPort()),
        (HeatPump(clock=FakeClock()), ScriptedPort()),
    ):
        hp.ser = port
        port.feed(frames)
        while port.rx:
            hp.loop()
        decoded.append(hp.to_dict())
    assert decoded[0] == decoded[1] == decoded[2] == {**BASE_A, "room_temp": 21}
    with_bytes: Any = mqmitsi.mitsi.HeatPump()
    with_bytes.ser = ScriptedPort()
    with_bytes.ser.feed(frames)
    with pytest.raises(TypeError, match="ord"):
        with_bytes.loop()


def test_the_original_is_loaded_unmodified(original: Original) -> None:
    """The oracle is the saved file itself: its source still has the two defects the port corrects.

    Args:
        original: The original.

    """
    source: str = (MQMITSI_DIR.parent / "MiniSplitPi" / "mitsi.py").read_text(encoding="utf-8")
    assert "c.bytes.append(0xFC - (sum(c.bytes) & 0xFF))" in source
    assert "return 0xFC - (sum(self.bytes[0:-1]) & 0xFF)" in source
    assert "if val == 0xFC:\n                self.current_packet = Packet()" in source
    assert original.mitsi.__file__ == str(MQMITSI_DIR.parent / "MiniSplitPi" / "mitsi.py")
    assert original.mitsi.Packet.build(0x41, [0x01, 0x80] + [0x00] * 14).bytes[-1] == -3
    assert set(REPORTED) == set(original.mitsi.HeatPump.reported_attributes)


def test_the_package_names_its_source_and_carries_the_licence() -> None:
    """The package docstring names both commits the reference README records, and its LICENSE holds the BSD notice.

    The notice is MQMitsi's `LICENSE` word for word, after the copyright line from MQMitsi's `README.md`.
    """
    readme: str = (REFERENCE_CODE / "README.md").read_text(encoding="utf-8")
    commits: list[str] = re.findall(r"`([0-9a-f]{40})`", readme)
    assert len(commits) == 2
    assert all(commit in str(ac_control.mitsi.__doc__) for commit in commits)
    package_licence: str = (REFERENCE_CODE.parents[2] / "src" / "ac_control" / "mitsi" / "LICENSE").read_text("utf-8")
    original_licence: str = (MQMITSI_DIR / "LICENSE").read_text(encoding="utf-8")
    assert package_licence.endswith("\nCopyright 2015-2019 Hadley Rich\n" + original_licence)
    assert "Copyright 2015-2019 Hadley Rich" in (MQMITSI_DIR / "README.md").read_text(encoding="utf-8")
    assert original_licence == (MQMITSI_DIR.parent / "MiniSplitPi" / "mitsi-LICENSE").read_text(encoding="utf-8")


def _random_raw_reply(rng: random.Random) -> bytes:
    """Return a random reply, a correction's case included, now and then cut short or with a changed length byte.

    Args:
        rng: The random source.

    Returns:
        The bytes.

    """
    while True:
        frame: bytes = _random_reply_any(rng)
        roll: float = rng.random()
        if roll < 0.08:
            # A corrupted length byte, up to 0xFF.
            frame = frame[:4] + bytes([rng.randrange(256)]) + frame[5:]
        elif roll < 0.14:
            frame = frame[: rng.randrange(1, len(frame))]
        elif roll < 0.18:
            changed: bytearray = bytearray(frame)
            changed[rng.randrange(len(changed))] = rng.randrange(256)
            frame = bytes(changed)
        if frame:
            return frame


def _random_reply_any(rng: random.Random) -> bytes:
    """Return a random reply the unit could send, without leaving out the frames a correction applies to.

    Args:
        rng: The random source.

    Returns:
        The frame.

    """
    kind: int = rng.randrange(5)
    if kind == 0:
        return settings_reply(
            power=rng.randrange(3),
            mode=rng.randrange(0x0B),
            temp=rng.randrange(0x22),
            fan=rng.randrange(8),
            vane=rng.randrange(8),
            wide=rng.randrange(0x0E),
            byte11=rng.randrange(256),
        )
    if kind == 1:
        return room_reply(room=rng.randrange(0x22), byte6=rng.randrange(256))
    if kind == 2:
        return make_frame(0x62, [0x06, 0x00, 0x00, rng.randrange(256), rng.randrange(2)] + [0x00] * 11)
    if kind == 3:
        return make_frame(rng.choice([0x61, 0x7A]), [rng.randrange(256) for _ in range(rng.randrange(17))])
    return rng.choice(CAPTURES)


def _random_session_any(rng: random.Random) -> Iterator[Step]:
    """Yield the steps of a random session whose noise bytes take any value, 0xFC included.

    Args:
        rng: The random source.

    Yields:
        Steps for `Twin`.

    """
    for _ in range(rng.randrange(10, 60)):
        roll: float = rng.random()
        if roll < 0.4:
            data: bytes = _random_raw_reply(rng)
            if rng.random() < 0.15:
                data = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 3))) + data
            cut: int = rng.randrange(len(data) + 1)
            yield ("feed", data[:cut])
            yield ("loop", None)
            yield ("feed", data[cut:])
        elif roll < 0.5:
            wanted: dict[str, object] = _random_wanted(rng)
            if rng.random() < 0.1:
                wanted["dir"] = "NA"
            yield ("set", wanted)
        elif roll < 0.65:
            yield ("advance", rng.choice([0.25, 0.5, 1.0, 1.25, 2.0, 3.5]))
        elif roll < 0.67:
            yield ("set", {})
        yield ("loop", None)


def test_random_sessions_match_the_original_with_both_corrections(caplog: pytest.LogCaptureFixture) -> None:
    """300 random sessions with noise of any byte value, against the original with the two corrections typed in.

    Replies a correction applies to, stray 0xFC bytes, frames cut short and corrupted length bytes are all in: after
    every step both show the same state, history, writes, clock readings, sleeps and errors.

    Args:
        caplog: Keeps the lookup errors out of the output.

    """
    caplog.set_level(logging.CRITICAL)
    caplog.set_level(logging.CRITICAL, logger="ac_control.mitsi")
    corrected: Original = load_original(FakeClock(), StubSerialModule(), corrections=CORRECTIONS)
    rng: random.Random = random.Random(31203)
    steps: int = 0
    stray: int = 0
    in_frame: int = 0
    for _ in range(300):
        twin: Twin = Twin.connect(corrected)
        for action, argument in _random_session_any(rng):
            if action == "feed" and argument:
                stray += argument[0] == 0xFC and twin.ported.current_packet is not None
                in_frame += 0xFC in argument[1:]
            if action == "loop":
                twin.loop()
            else:
                getattr(twin, action)(argument)
            steps += 1
            twin.assert_same()
    assert steps > 15000
    assert stray > 50
    assert in_frame > 500


def test_the_corrected_original_is_the_saved_source_with_three_substitutions() -> None:
    """Each correction's text occurs once in the saved `mitsi.py`, and a substitution that does not occur is refused."""
    source: str = (REFERENCE_CODE / "MiniSplitPi" / "mitsi.py").read_text(encoding="utf-8")
    assert [source.count(old) for old, _ in CORRECTIONS] == [1, 1, 1]
    with pytest.raises(ValueError, match="occurs 0 times"):
        load_original(FakeClock(), StubSerialModule(), corrections=(("not in the file", ""),))


def test_a_0xfc_in_the_header_is_kept_as_data(original: Original) -> None:
    """Correction 2 covers the header too: a stray 0xFC starts a frame whose type is the next reply's 0xFC.

    Its length is that reply's 0x30, 48 bytes, so the reply is not decoded. The original restarts at the reply's own
    0xFC and decodes it.

    Args:
        original: The original.

    """
    twin: Twin = Twin.connect(original)
    twin.feed(b"\xfc" + README_ROOM_21)
    twin.loop()
    twin.loop()
    packet: Packet | None = twin.ported.current_packet
    assert packet is not None
    assert packet.bytes[:5] == [0xFC, 0xFC, 0x62, 0x01, 0x30]
    assert packet.data_len == 0x30
    assert twin.ported.room_temp is None
    assert twin.original_hp.room_temp == 21


@pytest.mark.parametrize(
    ("damage", "feeding", "original_lost", "ported_lost"),
    [
        ("length byte 0xFF", "one reply per loop", [0], list(range(12))),
        ("length byte 0x11", "one reply per loop", [0], [0, 1]),
        ("cut to 10 bytes", "one reply per loop", [0], [0, 1]),
        ("stray 0xFC before it", "one reply per loop", [], [0, 1, 2]),
        ("stray 0xFC before it", "all at once", [], list(range(32))),
    ],
)
def test_the_cost_of_correction_2_damaged_frames_swallow_the_replies_after_them(
    original: Original,
    caplog: pytest.LogCaptureFixture,
    damage: str,
    feeding: str,
    original_lost: list[int],
    ported_lost: list[int],
) -> None:
    """32 room replies, the first one damaged: which replies each library never decodes.

    The port trusts the header's length byte, so the damaged frame runs on over the replies after it, up to twelve
    of them for a length of 0xFF. After a stray 0xFC the frame is 48 bytes long; when everything arrives at once and
    is read 22 bytes at a time, every later read then starts with a reply's last byte, ends at once ("No packet!")
    and drops the next reply's start, so the port never finds its way back. The original loses only the damaged
    reply.

    Args:
        original: The original.
        caplog: Keeps the invalid-frame messages out of the output.
        damage: What is done to reply 0.
        feeding: Each reply fed and read on its own (two `loop()` calls), or all fed before 33 `loop()` calls.
        original_lost: The replies the original does not decode.
        ported_lost: The replies the port does not decode.

    """
    caplog.set_level(logging.CRITICAL)
    caplog.set_level(logging.CRITICAL, logger="ac_control.mitsi")
    replies: list[bytes] = [room_reply(room=index) for index in range(32)]
    damaged: list[bytes] = list(replies)
    if damage.startswith("length byte"):
        damaged[0] = replies[0][:4] + bytes([int(damage[-4:], 16)]) + replies[0][5:]
    elif damage == "cut to 10 bytes":
        damaged[0] = replies[0][:10]
    else:
        damaged[0] = b"\xfc" + replies[0]
    twin: Twin = Twin.connect(original)
    decoded: dict[str, set[int]] = {"original": set(), "ported": set()}

    def loop_and_record() -> None:
        """Run one `loop()` of each and note which reply each one has just decoded."""
        twin.loop()
        for side, hp in (("original", twin.original_hp), ("ported", twin.ported)):
            last: Any = hp.packet_history.get(0x03)
            if last is not None and bytes(last.bytes) in replies:
                decoded[side].add(replies.index(bytes(last.bytes)))

    if feeding == "all at once":
        twin.feed(b"".join(damaged))
        for _ in range(33):
            loop_and_record()
    else:
        for reply in damaged:
            twin.feed(reply)
            loop_and_record()
            loop_and_record()
    assert twin.original_port.rx == twin.ported_port.rx == bytearray()
    lost: dict[str, list[int]] = {side: sorted(set(range(32)) - seen) for side, seen in decoded.items()}
    assert lost == {"original": original_lost, "ported": ported_lost}


def test_the_documented_cost_of_correction_2_includes_replies_already_waiting() -> None:
    """The package's docstring and the saved code's README state the "all at once" case of the test above.

    The final technical review of round 3 found that both stated the cost as at most about twelve replies, while the
    test above already showed the port decoding nothing more once replies are waiting unread in the port's buffer.

    """
    readme: str = (REFERENCE_CODE / "README.md").read_text("utf-8")
    for text in (ac_control.mitsi.__doc__ or "", readme):
        flat: str = " ".join(text.split())
        assert (
            'every later 22-byte read then starts inside a reply and ends at its first byte ("No packet!"), so the '
            "port decodes nothing more until the buffer runs dry" in flat
        )
        assert "loses all 32 replies" in flat


def test_a_set_packet_reads_the_clock_three_times_and_last_send_after_the_info_request(
    original: Original, corrected_original: Original
) -> None:
    """The clock is read for the pacing check, after the set packet and after the info request, as in the original.

    The clock moves 0.1 s on every read and a write takes 0.05 s: check at 1000.0, set packet written, read at
    1000.15, sleep 1 s, info request written, read at 1001.3, which is `last_send`.

    Args:
        original: The original.
        corrected_original: The original with the corrections, to show the corrections do not touch this.

    """
    for side in ("original", "corrected", "ported"):
        clock: FakeClock = FakeClock(tick=0.1)
        port: ScriptedPort = ScriptedPort(clock, 0.05)
        hp: Any
        if side == "ported":
            hp = HeatPump(clock=clock, sleep=clock.sleep)
        else:
            loaded: Original = original if side == "original" else corrected_original
            loaded.mitsi.time = types.SimpleNamespace(time=clock, sleep=clock.sleep)
            hp = loaded.mitsi.HeatPump()
        hp.ser = port
        hp.set({"power": "ON"})
        hp.loop()
        assert [frame[1] for frame in port.written] == [0x41, 0x42], side
        assert clock.reads == 3, side
        assert clock.sleeps == [1], side
        assert round(hp.last_send, 6) == 1001.3, side


def test_the_default_clock_and_sleep_are_looked_up_at_each_call_as_in_the_original(original: Original) -> None:
    """Patching `time.time` and `time.sleep` reaches the default clock and sleep of both, so `loop()` does not wait.

    Args:
        original: The original, given back the real `time` module here.

    """
    original.mitsi.time = time
    for side in ("original", "ported"):
        hp: Any = original.mitsi.HeatPump() if side == "original" else HeatPump()
        port: ScriptedPort = ScriptedPort()
        hp.ser = port
        hp.set({"power": "ON"})
        with mock.patch("time.time", return_value=5000.0), mock.patch("time.sleep") as patched_sleep:
            hp.loop()
        assert patched_sleep.call_args_list == [mock.call(1)], side
        assert hp.last_send == 5000.0, side
        assert [frame[1] for frame in port.written] == [0x41, 0x42], side


def test_clearing_the_wanted_state_rebinds_it_as_in_the_original(original: Original) -> None:
    """Once the unit reports every wanted value, `wanted_state` becomes a new empty dict; the old one is untouched.

    Args:
        original: The original.

    """
    twin: Twin = Twin.connect(original)
    twin.feed(README_SETTINGS_ON_COOL_20)
    twin.loop()
    twin.set({"power": "ON"})
    kept: tuple[dict[str, object], dict[str, object]] = (twin.original_hp.wanted_state, twin.ported.wanted_state)
    twin.advance(2.0)
    twin.loop()
    twin.assert_same()
    assert twin.ported.wanted_state == twin.original_hp.wanted_state == {}
    assert kept == ({"power": "ON"}, {"power": "ON"})


class _NoDeepCopyPort(ScriptedPort):
    """A scripted port that cannot be deep-copied, as an open serial port may not be."""

    def __deepcopy__(self, memo: dict[int, object]) -> _NoDeepCopyPort:
        """Refuse to be deep-copied.

        Args:
            memo: The copy's memo.

        Raises:
            TypeError: Always.

        """
        raise TypeError("cannot deep-copy an open port")


def test_the_wanted_copy_is_shallow_and_shares_the_port_as_in_the_original(original: Original) -> None:
    """`loop()` compares against a shallow copy of the heat pump, so a port that cannot be deep-copied is no problem.

    Args:
        original: The original.

    """
    for side in ("original", "ported"):
        hp: Any = original.mitsi.HeatPump() if side == "original" else HeatPump(clock=FakeClock())
        if side == "original":
            original.mitsi.time = types.SimpleNamespace(time=FakeClock(), sleep=lambda seconds: None)
        port: _NoDeepCopyPort = _NoDeepCopyPort()
        hp.ser = port
        hp.set({"power": "ON"})
        hp.loop()
        assert [frame[1] for frame in port.written] == [0x41, 0x42], side
