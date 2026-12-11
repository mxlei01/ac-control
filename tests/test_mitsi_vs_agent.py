"""Compare `ac_control.mitsi` (the reference library) with the Pi agent's own protocol module, `rpi_agent/cn105.py`.

The agent's module is the project's own implementation: first drafted without a reference at hand, then corrected
against and checked with SwiCago/HeatPump, the mUART protocol documentation, MitsubishiCN105ESPHome's recorded frames
and `mitsi.py`. No source text from any of them is copied into it; where it implements the same rule (the i-see
subtraction, the half-degree formulas, the wide-vane flag) it states that rule in its own code. Wherever the
reference has an answer, the two must agree byte for byte: the connect frame, the two info requests the reference
sends, set packets for power, mode, temperature, fan and vertical vane over every value, and the decoded settings
and room temperature. Every place where the agent deliberately does otherwise is asserted here as a difference, with
its reason; `tests/pi_standalone/test_cn105_minisplitpi_frames.py` lists the same differences against the saved
original. The port's two corrections (one-byte checksum, 0xFC inside a frame) are where it now agrees with the agent
and no longer with the original.

"""

from __future__ import annotations

import copy
import inspect
import itertools
import logging
import random
import sys
import types
from collections.abc import Iterator
from typing import Any

import pytest

from ac_control.mitsi import HeatPump, Packet, mitsi_lookup, open_serial
from ac_control.rpi_agent import cn105
from tests.mitsi_support import (
    FakeClock,
    ScriptedPort,
    StubSerialModule,
    make_frame,
    reference_checksum,
    room_reply,
    settings_data,
    settings_reply,
)

# The reference's attribute names and the agent's: `build_set_packet` keywords and `ACState` fields.
AGENT_NAMES: dict[str, str] = {
    "power": "power",
    "mode": "mode",
    "temp": "target_temp",
    "fan": "fan_speed",
    "vane": "vane",
    "dir": "wide_vane",
}
TABLES: dict[str, mitsi_lookup.LookupDict[Any, int]] = {
    "power": mitsi_lookup.POWER,
    "mode": mitsi_lookup.MODE,
    "temp": mitsi_lookup.TEMP,
    "fan": mitsi_lookup.FAN,
    "vane": mitsi_lookup.VANE,
    "dir": mitsi_lookup.DIR,
}
# The set temperatures both accept: the reference's TEMP without 31.5 C, which the agent clamps to 31 C.
SHARED_TEMPS: list[float] = [temp for temp in mitsi_lookup.TEMP if temp <= 31]
INFO_06: bytes = bytes.fromhex("fc42013010" + "06" + "00" * 15 + "77")
README_CONNECT_ACK: bytes = bytes.fromhex("fc7a01300100" + "54")
README_SETTINGS_ON_COOL_20: bytes = bytes.fromhex("fc62013010" + "02000001030b0000000003a800000000" + "a1")
README_ROOM_20: bytes = bytes.fromhex("fc62013010" + "0300000a0000a8" + "00" * 9 + "a8")
SET_ACK: bytes = make_frame(0x61, [0x00] * 16)
STATUS_IDLE: bytes = bytes.fromhex("fc62013010" + "06" + "00" * 15 + "57")


def reference_set_frame(wanted: dict[str, object], current: dict[str, Any] | None = None) -> bytes:
    """Return the set packet the reference library sends for `set(wanted)` from a current state.

    Args:
        wanted: The settings as `set()` is given them.
        current: The reported settings; a heat pump that knows nothing when None.

    Returns:
        The frame.

    """
    hp: HeatPump = HeatPump(**(current or {}))
    other: HeatPump = copy.copy(hp)
    other.from_dict(wanted)
    packet: Packet | None = hp.diff(other)
    assert packet is not None
    return bytes(packet.bytes)


def agent_set_frame(wanted: dict[str, object], temp_mode: bool | None = False) -> bytes:
    """Return the agent's set packet for the same settings.

    Args:
        wanted: The settings under the reference's names.
        temp_mode: The agent's temperature encoding: False the one-byte form the reference knows, True the
            half-degree form, None both (the function's form for no known unit; the controller never sends it).

    Returns:
        The frame.

    """
    keywords: dict[str, Any] = {AGENT_NAMES[name]: value for name, value in wanted.items()}
    return cn105.build_set_packet(temp_mode=temp_mode, **keywords)


def reference_decode(frame: bytes) -> dict[str, object]:
    """Decode one reply with the reference library's `loop()`.

    Args:
        frame: The reply.

    Returns:
        The reported attributes, None where nothing was decoded.

    """
    hp: HeatPump = HeatPump(clock=FakeClock())
    port: ScriptedPort = ScriptedPort()
    hp.ser = port
    port.feed(frame)
    while port.rx:
        hp.loop()
    return hp.to_dict()


# What the agent shows for a field it did not decode: an `ACState` starts with these.
KEPT: dict[str, Any] = {
    "power": "kept",
    "mode": "kept",
    "target_temp": -1.0,
    "room_temp": -1.0,
    "fan_speed": "kept",
    "vane": "kept",
    "wide_vane": "kept",
}


def agent_decode(frame: bytes) -> dict[str, object]:
    """Decode one reply with the agent's `parse_info_response`, under the reference's names.

    Args:
        frame: The reply.

    Returns:
        The decoded values; a field the reply did not change keeps its `KEPT` value.

    """
    state: cn105.ACState = cn105.ACState(**KEPT)
    cn105.parse_info_response(frame, state)
    return {
        "power": state.power,
        "mode": state.mode,
        "temp": state.target_temp,
        "fan": state.fan_speed,
        "vane": state.vane,
        "dir": state.wide_vane,
        "room_temp": state.room_temp,
    }


def test_the_connect_frame_is_the_same() -> None:
    """The reference's `start_packet` and the agent's `build_connect_packet()` are the same eight bytes."""
    assert bytes(HeatPump().start_packet.bytes) == cn105.build_connect_packet() == bytes.fromhex("fc5a013002ca01a8")


def test_the_two_reference_info_requests_are_the_same() -> None:
    """The settings (`0x02`) and room-temperature (`0x03`) requests are byte for byte the agent's."""
    assert [bytes(packet.bytes) for packet in HeatPump().info_packets] == [
        cn105.build_info_request_packet(0x02),
        cn105.build_info_request_packet(0x03),
    ]


@pytest.mark.parametrize("setting", ["power", "mode", "fan", "vane"])
@pytest.mark.parametrize("temp_mode", [False, None, True])
def test_every_value_of_power_mode_fan_and_vane_sends_the_same_bytes(setting: str, temp_mode: bool | None) -> None:
    """For each value, the reference's set packet equals the agent's, whatever temperature encoding the agent uses.

    Args:
        setting: The setting.
        temp_mode: The agent's temperature encoding, which does not touch these settings.

    """
    for value in TABLES[setting]:
        assert reference_set_frame({setting: value}) == agent_set_frame({setting: value}, temp_mode), value


def test_every_shared_set_temperature_sends_the_same_bytes() -> None:
    """16 to 31 C in half degrees, as number and as text: the reference's frame is the agent's one-byte form.

    `temp_mode=False` is a unit whose settings reply leaves data byte 11 at 0, the only encoding the reference has:
    data byte 5 holds 31 minus the whole degrees, plus 0x10 for a half degree.
    """
    for temp in SHARED_TEMPS:
        expected: bytes = agent_set_frame({"temp": temp})
        assert reference_set_frame({"temp": temp}) == expected
        assert reference_set_frame({"temp": str(temp)}) == expected
    assert len(SHARED_TEMPS) == 31


def test_every_combination_of_the_five_shared_settings_sends_the_same_bytes() -> None:
    """All 13,020 combinations of power, mode, shared temperature, fan and vane, from a state that knows nothing."""
    count: int = 0
    names: tuple[str, ...] = ("power", "mode", "temp", "fan", "vane")
    values: list[list[object]] = [list(TABLES[name]) if name != "temp" else list(SHARED_TEMPS) for name in names]
    for combination in itertools.product(*values):
        wanted: dict[str, object] = dict(zip(names, combination, strict=True))
        assert reference_set_frame(wanted) == agent_set_frame(wanted), wanted
        count += 1
    assert count == 2 * 5 * 31 * 6 * 7


def test_difference_the_agent_sends_every_field_it_is_given() -> None:
    """Difference: the reference leaves out settings equal to the reported ones; the agent sends all it is given.

    The agent passes on what the WebUI sent without comparing it with its cache, as the IR remote sends every setting
    with each press. Given only the changed settings, the agent sends the reference's frame.
    """
    current: dict[str, Any] = {"power": "OFF", "mode": "COOL", "temp": 22, "fan": "AUTO", "vane": "AUTO"}
    wanted: dict[str, object] = {"power": "ON", "mode": "COOL", "temp": 24, "fan": "QUIET", "vane": "1"}
    reference: bytes = reference_set_frame(wanted, current)
    assert reference[5 + 1] == 0x1D
    assert reference != agent_set_frame(wanted)
    assert agent_set_frame(wanted)[5 + 1] == 0x1F
    changed: dict[str, object] = {name: value for name, value in wanted.items() if current[name] != value}
    assert reference == agent_set_frame(changed)


def test_difference_31_5_c_is_sent_as_31_c_by_the_agent() -> None:
    """Difference: the reference's TEMP has 31.5 C (0x10); the agent clamps to 16-31 C, as SwiCago does."""
    assert reference_set_frame({"temp": 31.5}) == bytes.fromhex("fc410130100104000000100000000000000000000069")
    assert agent_set_frame({"temp": 31.5}) == agent_set_frame({"temp": 31}) == reference_set_frame({"temp": 31})


@pytest.mark.parametrize("temp", SHARED_TEMPS)
def test_difference_the_agent_adds_the_half_degree_setpoint(temp: float) -> None:
    """Difference: data byte 14 (128 + 2 x C), which the reference never writes.

    On a unit that reports data byte 11 (`temp_mode=True`) the agent writes only byte 14, as SwiCago's createPacket()
    does. `build_set_packet(temp_mode=None)` writes both forms; the controller never sends that frame, because it
    asks for a settings reply before its first command. The flags and data byte 5 are otherwise the reference's.

    Args:
        temp: The set temperature.

    """
    reference: bytes = reference_set_frame({"temp": temp})
    both: bytes = agent_set_frame({"temp": temp}, temp_mode=None)
    half_only: bytes = agent_set_frame({"temp": temp}, temp_mode=True)
    assert [index for index in range(22) if both[index] != reference[index]] == [5 + 14, 21]
    assert both[5 + 14] == half_only[5 + 14] == 0x80 + int(2 * temp)
    assert half_only[5 + 5] == 0x00
    assert half_only != reference
    for frame in (both, half_only):
        assert frame[-1] == reference_checksum(frame[:-1])


@pytest.mark.parametrize("value", [key for key in mitsi_lookup.DIR if key != "NA"])
def test_difference_the_wide_vane_layout_follows_swicago(value: str) -> None:
    """Difference: the reference flags the wide vane with 0x80 in data byte 1 and puts it in data byte 10.

    The agent follows SwiCago: flag 0x01 in data byte 2, value in data byte 13. Data byte 10 is where the unit
    reports the wide vane; as a command it is unproven (MQMitsi's README says the horizontal-vane codes were never
    worked out, and MiniSplitPi never sent one). The value byte is the same in both.

    Args:
        value: The wide vane.

    """
    reference: bytes = reference_set_frame({"dir": value}, {"dir": "SWING" if value != "SWING" else "|"})
    agent: bytes = agent_set_frame({"dir": value})
    assert reference != agent
    assert (reference[5 + 1], reference[5 + 2], agent[5 + 1], agent[5 + 2]) == (0x80, 0x00, 0x00, 0x01)
    assert reference[5 + 10] == agent[5 + 13] == mitsi_lookup.DIR[value]
    assert (reference[5 + 13], agent[5 + 10]) == (0x00, 0x00)


def test_difference_the_agent_has_no_wide_vane_na() -> None:
    """Difference: "NA" (0x00) is a reported value only; the agent refuses it as a command, the reference sends it.

    The reference's frame for it is the one correction 1 makes sendable (checksum 0xFD).
    """
    assert reference_set_frame({"dir": "NA"}, {"dir": "|"}) == bytes.fromhex("fc41013010" + "0180" + "00" * 14 + "fd")
    with pytest.raises(ValueError, match="wide_vane"):
        agent_set_frame({"dir": "NA"})


def test_difference_the_agent_takes_lower_case_names_and_only_numbers_for_temperature() -> None:
    """Difference: the agent upper-cases names and wants a number; the reference needs exact names, and takes text."""
    assert agent_set_frame({"mode": "cool"}) == reference_set_frame({"mode": "COOL"})
    with pytest.raises(KeyError):
        reference_set_frame({"mode": "cool"})
    assert reference_set_frame({"temp": "22"}) == agent_set_frame({"temp": 22.0})
    with pytest.raises(ValueError, match="target_temp"):
        agent_set_frame({"temp": "22"})


def test_the_checksum_is_the_same_one_byte_formula() -> None:
    """Both reduce the checksum to one byte (the port's correction 1): the same for 2000 random frames and each residue.

    The original does not (see `test_mitsi_vs_original.py`).
    """
    rng: random.Random = random.Random(42)
    for _ in range(2000):
        packet_type: int = rng.randrange(256)
        data: list[int] = [rng.randrange(256) for _ in range(rng.randrange(20))]
        assert bytes(Packet.build(packet_type, data).bytes) == cn105.build_packet(packet_type, data)
    for residue in range(256):
        assert bytes(Packet.build(0x62, [residue] + [0x00] * 15).bytes)[-1] == cn105.compute_checksum(
            [0xFC, 0x62, 0x01, 0x30, 0x10, residue]
        )


def shared_settings_replies() -> Iterator[bytes]:
    """Yield settings replies the reference has an answer for: one-byte temperature, data byte 11 at 0.

    Every value of every table one at a time (the wide vane without "NA"), then 3000 random combinations.

    Yields:
        The replies.

    """
    keywords: dict[str, str] = {"power": "power", "mode": "mode", "temp": "temp", "fan": "fan", "vane": "vane"}
    for name, keyword in keywords.items():
        for byte in TABLES[name].values():
            yield settings_reply(**{keyword: byte})
    for byte in [value for key, value in mitsi_lookup.DIR.items() if key != "NA"]:
        yield settings_reply(wide=byte)
    rng: random.Random = random.Random(7)
    for _ in range(3000):
        yield settings_reply(
            power=rng.choice(list(mitsi_lookup.POWER.values())),
            mode=rng.choice(list(mitsi_lookup.MODE.values())),
            temp=rng.choice(list(mitsi_lookup.TEMP.values())),
            fan=rng.choice(list(mitsi_lookup.FAN.values())),
            vane=rng.choice(list(mitsi_lookup.VANE.values())),
            wide=rng.choice([value for key, value in mitsi_lookup.DIR.items() if key != "NA"]),
        )


def test_settings_replies_decode_to_the_same_values() -> None:
    """Every table value, and 3000 random combinations, decode to the same settings in both."""
    count: int = 0
    for frame in shared_settings_replies():
        reference: dict[str, object] = reference_decode(frame)
        agent: dict[str, object] = agent_decode(frame)
        assert {name: agent[name] for name in AGENT_NAMES} == {name: reference[name] for name in AGENT_NAMES}
        count += 1
    assert count > 3000


def test_real_replies_decode_to_the_same_values() -> None:
    """The MQMitsi README's and MitsubishiCN105ESPHome's real settings replies (data byte 11 agrees with byte 5)."""
    for frame in (
        README_SETTINGS_ON_COOL_20,
        bytes.fromhex("fc62013010" + "0200000003090000000003ac00000000" + "a0"),
        bytes.fromhex("fc62013010" + "02000001011a00000000" + "03ab00000000" + "91"),
        bytes.fromhex("fc62013010" + "02000000080900010000" + "03ac00000000" + "9a"),
        bytes.fromhex("fc62013010" + "02000001011a03070000" + "03ab00000000" + "87"),
    ):
        reference: dict[str, object] = reference_decode(frame)
        agent: dict[str, object] = agent_decode(frame)
        assert {name: agent[name] for name in AGENT_NAMES} == {name: reference[name] for name in AGENT_NAMES}


@pytest.mark.parametrize("byte", range(0x20))
def test_room_temperatures_decode_to_the_same_values(byte: int) -> None:
    """Data byte 3 from 0x00 to 0x1F, with data byte 6 at 0 or agreeing with it: 10 to 41 C in both.

    Args:
        byte: Data byte 3.

    """
    for byte6 in (0x00, 0x80 + 2 * (10 + byte)):
        frame: bytes = room_reply(room=byte, byte6=byte6)
        assert reference_decode(frame)["room_temp"] == agent_decode(frame)["room_temp"] == 10 + byte


def test_difference_half_degree_temperatures_are_read_by_the_agent_only() -> None:
    """Difference: the agent reads the half-degree bytes, data byte 11 (set) and 6 (room), like SwiCago.

    The reference reads only data byte 5 and data byte 3, so where they disagree it shows the whole degree.
    """
    setting: bytes = settings_reply(power=0x01, temp=0x09, byte11=0x80 + 45)
    assert (reference_decode(setting)["temp"], agent_decode(setting)["temp"]) == (22, 22.5)
    room: bytes = room_reply(room=0x0D, byte6=0x80 + 47)
    assert (reference_decode(room)["room_temp"], agent_decode(room)["room_temp"]) == (23, 23.5)
    # Any non-zero data byte 6 counts for the agent, so under 0x80 the room is below 0 C.
    frost: bytes = room_reply(room=0x0D, byte6=0x7E)
    assert (reference_decode(frost)["room_temp"], agent_decode(frost)["room_temp"]) == (23, -1.0)


@pytest.mark.parametrize(
    ("mode", "agent_mode"),
    [(0x09, "HEAT"), (0x0A, "DRY"), (0x0B, "COOL"), (0x0C, "kept"), (0x0D, "kept"), (0x0E, "kept"), (0x0F, "FAN")],
)
def test_difference_isee_modes_are_decoded_by_the_agent_only(mode: int, agent_mode: str) -> None:
    """Difference: modes with the i-see bit 0x08 (0x09 to 0x0F): the reference gives None, the agent subtracts 0x08.

    Args:
        mode: The mode byte.
        agent_mode: What the agent shows: the mode without the bit, or the earlier value where there is none.

    """
    frame: bytes = settings_reply(mode=mode)
    assert reference_decode(frame)["mode"] is None
    assert agent_decode(frame)["mode"] == agent_mode


def test_difference_wide_vane_bytes_the_reference_reads_otherwise() -> None:
    """Difference: wide-vane byte 0x00 is "NA" to the reference and not reported ("") to the agent.

    A byte with the 0x80 flag (0x81 to 0x8C) is None to the reference and its low four bits to the agent, as SwiCago
    reads it. The agent, like SwiCago, also keeps the flag for its next wide-vane command (see below).
    """
    na: bytes = settings_reply(wide=0x00)
    assert (reference_decode(na)["dir"], agent_decode(na)["dir"]) == ("NA", cn105.WIDE_VANE_NOT_REPORTED)
    for key, byte in mitsi_lookup.DIR.items():
        if key == "NA":
            continue
        flagged: bytes = settings_reply(wide=0x80 | byte)
        assert (reference_decode(flagged)["dir"], agent_decode(flagged)["dir"]) == (None, key)


def test_difference_bytes_outside_the_tables() -> None:
    """Difference: a settings byte the table lacks is None to the reference; the agent keeps the earlier value.

    A one-byte set temperature above 0x1F the agent reads by its low nibble and bit 0x10 (muart's
    setpoint_to_celsius); a room temperature byte above 0x1F it reads as 10 + byte.
    """
    frame: bytes = settings_reply(power=0x02, fan=0x04, vane=0x06, temp=0x3A)
    reference: dict[str, object] = reference_decode(frame)
    agent: dict[str, object] = agent_decode(frame)
    assert (reference["power"], reference["fan"], reference["vane"], reference["temp"]) == (None, None, None, None)
    assert (agent["power"], agent["fan"], agent["vane"], agent["temp"]) == ("kept", "kept", "kept", 21.5)
    room: bytes = room_reply(room=0x20)
    assert (reference_decode(room)["room_temp"], agent_decode(room)["room_temp"]) == (None, 42.0)


def test_difference_the_agent_takes_the_i_see_bit_off_any_mode_byte_above_0x08(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Difference: the agent subtracts 0x08 from every mode byte above 0x08, not only from 0x09 to 0x0F.

    So mode byte 0x10 is AUTO (0x08) to the agent and None to the reference; no other byte from 0x10 to 0xFF
    decodes in either, and the agent keeps its earlier value for them.

    Args:
        caplog: Keeps the reference's lookup errors out of the output.

    """
    caplog.set_level(logging.CRITICAL, logger="ac_control.mitsi")
    frame: bytes = settings_reply(mode=0x10)
    assert (reference_decode(frame)["mode"], agent_decode(frame)["mode"]) == (None, "AUTO")
    for mode in range(0x11, 0x100):
        frame = settings_reply(mode=mode)
        assert (reference_decode(frame)["mode"], agent_decode(frame)["mode"]) == (None, "kept"), hex(mode)


def test_difference_the_agent_reads_the_low_nibble_of_any_wide_vane_byte(caplog: pytest.LogCaptureFixture) -> None:
    """Difference: the agent reads a wide-vane byte by its low four bits whatever its high four bits are.

    Besides the 0x80 flag (above), a high nibble of 1 to 7 or 9 to F: 14 x 7 = 98 bytes whose low nibble is one of
    the seven wide-vane values are None to the reference and that value to the agent, 0x13 among them ("|").

    Args:
        caplog: Keeps the reference's lookup errors out of the output.

    """
    caplog.set_level(logging.CRITICAL, logger="ac_control.mitsi")
    assert (reference_decode(settings_reply(wide=0x13))["dir"], agent_decode(settings_reply(wide=0x13))["dir"]) == (
        None,
        "|",
    )
    names: dict[int, str] = {0x01: "<<", 0x02: "<", 0x03: "|", 0x04: ">", 0x05: ">>", 0x08: "<>", 0x0C: "SWING"}
    decoded: int = 0
    for byte in range(0x10, 0x100):
        if byte >> 4 == 0x8:
            continue
        frame: bytes = settings_reply(wide=byte)
        expected: str = names.get(byte & 0x0F, "kept")
        assert (reference_decode(frame)["dir"], agent_decode(frame)["dir"]) == (None, expected), hex(byte)
        decoded += expected != "kept"
    assert decoded == 98


def test_difference_the_agent_needs_12_settings_bytes_and_7_room_bytes() -> None:
    """Difference: a settings reply with 11 data bytes, or a room reply with 4 to 6, is decoded by the reference only.

    The reference needs data byte 10 (wide vane) and data byte 3 (room); the agent asks for data byte 11 and data
    byte 6, its half-degree bytes, and rejects a shorter reply.
    """
    short_settings: bytes = make_frame(0x62, settings_data()[:11])
    assert reference_decode(short_settings) == {
        "power": "OFF",
        "mode": "COOL",
        "temp": 22,
        "fan": "AUTO",
        "vane": "AUTO",
        "dir": "|",
        "room_temp": None,
    }
    assert cn105.parse_info_response(short_settings, cn105.ACState()) is False
    assert agent_decode(short_settings) == {
        "power": "kept",
        "mode": "kept",
        "temp": -1.0,
        "fan": "kept",
        "vane": "kept",
        "dir": "kept",
        "room_temp": -1.0,
    }
    for length in (4, 5, 6):
        short_room: bytes = make_frame(0x62, [0x03, 0x00, 0x00, 0x0B, 0x00, 0x00][:length])
        assert reference_decode(short_room)["room_temp"] == 21
        assert cn105.parse_info_response(short_room, cn105.ACState()) is False
    assert agent_decode(make_frame(0x62, [0x03, 0x00, 0x00, 0x0B, 0x00, 0x00, 0x00]))["room_temp"] == 21.0


@pytest.mark.parametrize(
    ("packet_type", "header"), [(0x61, (0x01, 0x30)), (0x7A, (0x01, 0x30)), (0x62, (0x02, 0x31))], ids=str
)
def test_difference_settings_data_in_another_frame_type_or_header_is_decoded_by_the_reference_only(
    packet_type: int, header: tuple[int, int]
) -> None:
    """Difference: the reference decodes by data byte 0 whatever the type and header bytes; the agent wants 0x62.

    Args:
        packet_type: The frame's type byte.
        header: Its two header bytes after the type.

    """
    frame: bytes = make_frame(packet_type, settings_data(), header=header)
    assert reference_decode(frame) == {
        "power": "OFF",
        "mode": "COOL",
        "temp": 22,
        "fan": "AUTO",
        "vane": "AUTO",
        "dir": "|",
        "room_temp": None,
    }
    assert cn105.parse_info_response(frame, cn105.ACState()) is False


def test_frames_the_original_loses_are_read_by_both() -> None:
    """Agreement the port's corrections bring: replies with a checksum of 0xFD to 0xFF or a 0xFC inside are read.

    The agent reads the header and then the announced length, and masks its checksum; so does the port now.
    """
    for frame in (
        bytes.fromhex("fc62013010" + "0600005901" + "00" * 11 + "fd"),
        bytes.fromhex("fc62013010" + "0600005a01" + "00" * 11 + "fc"),
        settings_reply(power=0x01, mode=0x01, temp=0x1A, byte11=0xFC),
    ):
        packet: Packet = Packet()
        packet.bytes = list(frame)
        packet.data_len = frame[4]
        assert packet.valid is cn105.verify_packet(frame) is True
        port: ScriptedPort = ScriptedPort()
        hp: HeatPump = HeatPump(clock=FakeClock())
        hp.ser = port
        port.feed(frame)
        hp.loop()
        assert hp.packet_history[frame[5]].bytes == list(frame)


def test_difference_the_agent_decodes_the_status_reply() -> None:
    """Difference: the reference never asks for `0x06` and decodes nothing from it; the agent reads `operating`."""
    frame: bytes = make_frame(0x62, [0x06, 0x00, 0x00, 0x00, 0x01] + [0x00] * 11)
    assert reference_decode(frame) == dict.fromkeys(("power", "mode", "temp", "fan", "vane", "dir", "room_temp"))
    state: cn105.ACState = cn105.ACState(operating=False)
    assert cn105.parse_info_response(frame, state)
    assert state.operating is True
    assert cn105.build_info_request_packet(0x06) == INFO_06
    assert INFO_06 not in [bytes(packet.bytes) for packet in HeatPump().info_packets]


def test_difference_acknowledgements_are_not_info_replies_to_the_agent() -> None:
    """The connect reply (`0x7A`) and a set reply (`0x61`): valid frames for both; neither decodes a setting.

    The reference files both under data byte 0 in its history; the agent's controller checks the type itself.
    """
    for frame in (README_CONNECT_ACK, SET_ACK):
        assert cn105.verify_packet(frame)
        assert not cn105.parse_info_response(frame, cn105.ACState())
        assert reference_decode(frame) == dict.fromkeys(("power", "mode", "temp", "fan", "vane", "dir", "room_temp"))


def test_difference_serial_settings() -> None:
    """2400 baud, even parity, 8 data bits and 1 stop bit in both; the reference reads without waiting.

    The reference opens the port with `timeout=0` and reads what has arrived (pyserial's defaults give 8 data bits
    and 1 stop bit); the agent sets all four and waits up to `SERIAL_TIMEOUT_SECONDS` (1 s) for each reply. The agent
    can also be started at 9600 baud for units that answer only there; the reference always opens at 2400.
    """
    stub: StubSerialModule = StubSerialModule()
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "serial", stub)
        open_serial("/dev/serial0")
    assert stub.opened == [(("/dev/serial0", 2400), {"parity": "E", "timeout": 0})]
    import serial

    defaults: inspect.Signature = inspect.signature(serial.Serial.__init__)
    assert (defaults.parameters["bytesize"].default, defaults.parameters["stopbits"].default) == (8, 1)
    assert serial.PARITY_EVEN == "E"
    assert cn105.SERIAL_TIMEOUT_SECONDS == 1.0
    assert (cn105.DEFAULT_BAUD_RATE, cn105.SUPPORTED_BAUD_RATES) == (2400, (2400, 9600))


class AgentPort:
    """Stand-in for the agent's `serial.Serial`: answers each request with a fixed reply.

    Attributes:
        replies: `(type, info subtype or 0)` of a request to the reply.
        written: The frames written.
        rx: Bytes not read yet.

    """

    def __init__(self, replies: dict[tuple[int, int], bytes]) -> None:
        """Store the replies.

        Args:
            replies: The replies.

        """
        self.replies: dict[tuple[int, int], bytes] = replies
        self.written: list[bytes] = []
        self.rx: bytearray = bytearray()

    def reset_input_buffer(self) -> None:
        """Discard unread bytes."""
        self.rx.clear()

    def write(self, data: bytes) -> int:
        """Record a request and queue its reply.

        Args:
            data: The request.

        Returns:
            Its length.

        """
        self.written.append(bytes(data))
        self.rx.extend(self.replies.get((data[1], data[5] if data[1] == 0x42 else 0), b""))
        return len(data)

    def flush(self) -> None:
        """Do nothing."""

    def read(self, size: int = 1) -> bytes:
        """Return up to `size` queued bytes.

        Args:
            size: Most bytes.

        Returns:
            The bytes.

        """
        chunk: bytes = bytes(self.rx[:size])
        del self.rx[:size]
        return chunk

    def close(self) -> None:
        """Do nothing."""


@pytest.fixture
def agent_port(monkeypatch: pytest.MonkeyPatch) -> AgentPort:
    """Give the agent a port that answers like a unit with the README's settings, and a clock that does not wait.

    Args:
        monkeypatch: Replaces `serial` and the agent module's `time`.

    Returns:
        The port; its replies can be changed by the test.

    """
    clock: FakeClock = FakeClock()
    port: AgentPort = AgentPort(
        {
            (0x5A, 0): README_CONNECT_ACK,
            (0x42, 0x02): README_SETTINGS_ON_COOL_20,
            (0x42, 0x03): README_ROOM_20,
            (0x42, 0x06): STATUS_IDLE,
            (0x41, 0): SET_ACK,
        }
    )
    fake_serial: types.SimpleNamespace = types.SimpleNamespace(
        EIGHTBITS=8, PARITY_EVEN="E", STOPBITS_ONE=1, Serial=lambda **kwargs: port
    )
    monkeypatch.setitem(sys.modules, "serial", fake_serial)
    monkeypatch.setattr(cn105, "time", types.SimpleNamespace(monotonic=clock, time=clock, sleep=clock.sleep))
    return port


def test_difference_the_agent_needs_the_connect_reply_and_polls_three_requests(agent_port: AgentPort) -> None:
    """Difference: the agent waits for the `0x7A` connect reply and then polls `0x02`, `0x03` and `0x06`.

    The reference sends the connect frame and never looks for a reply, and alternates `0x02` and `0x03`.

    Args:
        agent_port: The agent's port.

    """
    reference_port: ScriptedPort = ScriptedPort()
    reference: HeatPump = HeatPump("/dev/ttyAMA0", serial_factory=lambda name: reference_port)
    reference.connect()
    assert reference_port.written == [cn105.build_connect_packet()]
    controller: cn105.MitsubishiCN105 = cn105.MitsubishiCN105(mock=False)
    assert controller.connect() is True
    assert agent_port.written == [
        cn105.build_connect_packet(),
        bytes(reference.info_packets[0].bytes),
        bytes(reference.info_packets[1].bytes),
        INFO_06,
    ]
    agent_port.replies.pop((0x5A, 0))
    silent: cn105.MitsubishiCN105 = cn105.MitsubishiCN105(mock=False)
    assert silent.connect() is False


def test_difference_after_a_command_the_reference_repeats_and_the_agent_reads_back(agent_port: AgentPort) -> None:
    """Difference: a unit that never shows the change gets the reference's set packet again every second.

    The agent sends it once, reads the settings back twice and reports the command as applied but not confirmed.
    Both send the same set packet bytes.

    Args:
        agent_port: The agent's port.

    """
    clock: FakeClock = FakeClock()
    reference_port: ScriptedPort = ScriptedPort()
    reference: HeatPump = HeatPump(
        "/dev/ttyAMA0", serial_factory=lambda name: reference_port, clock=clock, sleep=clock.sleep
    )
    reference.connect()
    reference_port.feed(README_SETTINGS_ON_COOL_20)
    reference.loop()
    reference.set({"mode": "HEAT"})
    for _ in range(3):
        clock.advance(2.0)
        reference_port.feed(README_SETTINGS_ON_COOL_20)
        reference.loop()
    set_frame: bytes = agent_set_frame({"mode": "HEAT"})
    assert reference_port.written.count(set_frame) == 3
    controller: cn105.MitsubishiCN105 = cn105.MitsubishiCN105(mock=False)
    controller.connect()
    agent_port.written.clear()
    with pytest.raises(cn105.CN105UnconfirmedError):
        controller.apply_settings(mode="HEAT")
    assert agent_port.written == [
        set_frame,
        cn105.build_info_request_packet(0x02),
        cn105.build_info_request_packet(0x02),
    ]


@pytest.mark.parametrize(
    ("wide", "frame"),
    [
        (0x83, "fc4101301001000100000000000000000000810000fb"),
        (0x03, "fc41013010010001000000000000000000000100007b"),
    ],
    ids=["flagged", "plain"],
)
def test_difference_the_agent_echoes_the_wide_vane_flag(agent_port: AgentPort, wide: int, frame: str) -> None:
    """Difference: after a settings reply whose wide-vane byte has the high nibble 0x8 the agent sets bit 0x80 too.

    The frames are those SwiCago's library sent in the same case (recorded on 2026-12-04). The reference never sets
    it: its wide-vane command has flag 0x80 in data byte 1 and the plain value in data byte 10.

    Args:
        agent_port: The agent's port.
        wide: Data byte 10 of the unit's settings reply.
        frame: The agent's command for wide vane "<<", in hex.

    """
    agent_port.replies[(0x42, 0x02)] = settings_reply(power=0x01, wide=wide, byte11=0x80 + 44)
    controller: cn105.MitsubishiCN105 = cn105.MitsubishiCN105(mock=False)
    assert controller.connect() is True
    agent_port.written.clear()
    with pytest.raises(cn105.CN105UnconfirmedError):
        # The stand-in unit keeps reporting the old wide vane, so the command is not confirmed; only its bytes matter.
        controller.apply_settings(wide_vane="<<")
    assert agent_port.written[0].hex() == frame
    reference: bytes = reference_set_frame({"dir": "<<"}, {"dir": "|"})
    assert (reference[5 + 1], reference[5 + 10], reference[5 + 13]) == (0x80, 0x01, 0x00)


def test_both_keep_at_least_a_second_between_sends(agent_port: AgentPort) -> None:
    """Agreement: the reference sends only once more than 1 s has passed; the agent waits 1 s between starts.

    Args:
        agent_port: The agent's port.

    """
    clock: FakeClock = FakeClock()
    reference_port: ScriptedPort = ScriptedPort()
    reference: HeatPump = HeatPump("/dev/ttyAMA0", serial_factory=lambda name: reference_port, clock=clock)
    reference.connect()
    reference.loop()
    clock.advance(1.0)
    reference.loop()
    assert len(reference_port.written) == 2
    clock.advance(0.25)
    reference.loop()
    assert len(reference_port.written) == 3
    assert cn105.MIN_SEND_INTERVAL_SECONDS == 1.0
