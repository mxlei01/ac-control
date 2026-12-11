"""Pin the CN105 codec to MiniSplitPi's protocol library, Hadley Rich's `mitsi.py`.

MiniSplitPi (github.com/hobbez/MiniSplitPi, commit 19fd532) talks to the indoor unit through `mitsi.py`
and `mitsi_lookup.py` from hadleyrich/MQMitsi. Both are saved unchanged in `docs/references/code/` (see
its README). This project does not import them, and neither do these tests.

Every `MITSI_*` value below is a literal that the saved `docs/references/code/MiniSplitPi/mitsi.py`
produced when it was run on 2026-11-27 under CPython 3.14 with a stub `serial` module that recorded the
bytes written to the port and served queued reply bytes to `read()`. The comment next to each value
names the `mitsi.py` call that produced it, so it can be reproduced. The reply frames are real captures
printed in `docs/references/code/MQMitsi/README.md`, real captures from
MitsubishiCN105ESPHome/MitsubishiCN105ESPHome at commit b24e428 (the same ones
`test_cn105_reference_frames.py` uses), or synthetic frames with SwiCago's checksum for cases no
capture covers.

Where `mitsi.py` and `cn105.py` legitimately differ, the test asserts the difference and says why; in
each such case `cn105.py` follows SwiCago/HeatPump `src/HeatPump.cpp`. No expected value is computed
with the code under test.

Standard library only, so these tests also run on the Pi's Python:
`python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import sys
import time
import types
import unittest
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import patch

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent import cn105 as cn105_module  # noqa: E402
from ac_control.rpi_agent.cn105 import (  # noqa: E402
    ACState,
    MitsubishiCN105,
    build_connect_packet,
    build_info_request_packet,
    build_set_packet,
    compute_checksum,
    parse_info_response,
    verify_packet,
)


def reference_checksum(frame_without_checksum: bytes) -> int:
    """Return the CN105 checksum as SwiCago `checkSum()` computes it (independent of the code under test).

    Args:
        frame_without_checksum: Every frame byte before the checksum, including the `0xFC` start byte.

    Returns:
        The checksum byte.

    """
    return (0xFC - sum(frame_without_checksum)) & 0xFF


# HeatPump("/dev/ttyAMA0").connect() calls serial.Serial("/dev/ttyAMA0", 2400, parity=serial.PARITY_EVEN,
# timeout=0); pyserial's defaults supply 8 data bits and 1 stop bit. ("E" is pyserial's PARITY_EVEN.)
MITSI_SERIAL_ARGS: tuple[str, int] = ("/dev/ttyAMA0", 2400)
MITSI_SERIAL_KWARGS: dict[str, Any] = {"parity": "E", "timeout": 0}

# HeatPump.connect() then writes HeatPump.start_packet = Packet.build(0x5A, [0xCA, 0x01]).
MITSI_CONNECT: bytes = bytes.fromhex("fc5a013002ca01a8")

# HeatPump.info_packets = [Packet.build(0x42, [0x02] + [0x00] * 0x0F), Packet.build(0x42, [0x03] + [0x00] * 0x0F)];
# successive loop() calls more than 1 s apart wrote 0x02, 0x03, 0x02, ... (mitsi.py never asks for 0x06).
MITSI_INFO: dict[int, bytes] = {
    0x02: bytes.fromhex("fc42013010" + "02" + "00" * 15 + "7b"),
    0x03: bytes.fromhex("fc42013010" + "03" + "00" * 15 + "7a"),
}
# SwiCago createInfoPacket() for the compressor-status request 0x06, which cn105.py also sends; see
# test_cn105_reference_frames.
SWICAGO_INFO_06: bytes = bytes.fromhex("fc42013010" + "06" + "00" * 15 + "77")

# The state a HeatPump holds after a settings and a room-temperature reply (its reported attributes).
MITSI_CURRENT: dict[str, Any] = {
    "power": "OFF",
    "mode": "COOL",
    "temp": 22,
    "fan": "AUTO",
    "vane": "AUTO",
    "dir": "|",
    "room_temp": 20,
}


class MitsiSetCase(NamedTuple):
    """One set packet that mitsi.py wrote, and the same change expressed for `build_set_packet`."""

    name: str
    current: dict[str, Any]
    wanted: dict[str, str]
    ours: dict[str, Any]
    frame: str


# How each frame was produced: a HeatPump("/dev/ttyAMA0") whose reported attributes were MITSI_CURRENT
# updated with `current`, then set(wanted) and one loop() more than 1 s after the last send. loop()
# calls diff(), which flags and fills only the fields that differ from the current state, and writes
# Packet.build(0x41, data). `wanted` holds strings because MiniSplitPi.py passes the query values on.
# `ours` is the same change for build_set_packet(); `frame` is what mitsi.py wrote, in hex.
MITSI_SET_FRAMES: list[MitsiSetCase] = [
    MitsiSetCase("power ON", {}, {"power": "ON"}, {"power": "ON"}, "fc41013010010100010000000000000000000000007b"),
    MitsiSetCase(
        "power OFF", {"power": "ON"}, {"power": "OFF"}, {"power": "OFF"}, "fc41013010010100000000000000000000000000007c"
    ),
    MitsiSetCase("mode HEAT", {}, {"mode": "HEAT"}, {"mode": "HEAT"}, "fc41013010010200000100000000000000000000007a"),
    MitsiSetCase("mode DRY", {}, {"mode": "DRY"}, {"mode": "DRY"}, "fc410130100102000002000000000000000000000079"),
    MitsiSetCase("mode FAN", {}, {"mode": "FAN"}, {"mode": "FAN"}, "fc410130100102000007000000000000000000000074"),
    MitsiSetCase("mode AUTO", {}, {"mode": "AUTO"}, {"mode": "AUTO"}, "fc410130100102000008000000000000000000000073"),
    MitsiSetCase(
        "mode COOL",
        {"mode": "HEAT"},
        {"mode": "COOL"},
        {"mode": "COOL"},
        "fc410130100102000003000000000000000000000078",
    ),
    MitsiSetCase("16 C", {}, {"temp": "16"}, {"target_temp": 16.0}, "fc4101301001040000000f000000000000000000006a"),
    MitsiSetCase("16.5 C", {}, {"temp": "16.5"}, {"target_temp": 16.5}, "fc4101301001040000001f000000000000000000005a"),
    MitsiSetCase("18 C", {}, {"temp": "18"}, {"target_temp": 18.0}, "fc4101301001040000000d000000000000000000006c"),
    MitsiSetCase("21.5 C", {}, {"temp": "21.5"}, {"target_temp": 21.5}, "fc4101301001040000001a000000000000000000005f"),
    MitsiSetCase(
        "22 C", {"temp": 24}, {"temp": "22"}, {"target_temp": 22.0}, "fc410130100104000000090000000000000000000070"
    ),
    MitsiSetCase("22.5 C", {}, {"temp": "22.5"}, {"target_temp": 22.5}, "fc410130100104000000190000000000000000000060"),
    MitsiSetCase("24 C", {}, {"temp": "24"}, {"target_temp": 24.0}, "fc410130100104000000070000000000000000000072"),
    MitsiSetCase("30.5 C", {}, {"temp": "30.5"}, {"target_temp": 30.5}, "fc410130100104000000110000000000000000000068"),
    MitsiSetCase("31 C", {}, {"temp": "31"}, {"target_temp": 31.0}, "fc410130100104000000000000000000000000000079"),
    MitsiSetCase(
        "fan QUIET", {}, {"fan": "QUIET"}, {"fan_speed": "QUIET"}, "fc410130100108000000000100000000000000000074"
    ),
    MitsiSetCase("fan 1", {}, {"fan": "1"}, {"fan_speed": "1"}, "fc410130100108000000000200000000000000000073"),
    MitsiSetCase("fan 2", {}, {"fan": "2"}, {"fan_speed": "2"}, "fc410130100108000000000300000000000000000072"),
    MitsiSetCase("fan 3", {}, {"fan": "3"}, {"fan_speed": "3"}, "fc410130100108000000000500000000000000000070"),
    MitsiSetCase("fan 4", {}, {"fan": "4"}, {"fan_speed": "4"}, "fc41013010010800000000060000000000000000006f"),
    MitsiSetCase(
        "fan AUTO", {"fan": "2"}, {"fan": "AUTO"}, {"fan_speed": "AUTO"}, "fc410130100108000000000000000000000000000075"
    ),
    MitsiSetCase("vane 1", {}, {"vane": "1"}, {"vane": "1"}, "fc41013010011000000000000100000000000000006c"),
    MitsiSetCase("vane 2", {}, {"vane": "2"}, {"vane": "2"}, "fc41013010011000000000000200000000000000006b"),
    MitsiSetCase("vane 3", {}, {"vane": "3"}, {"vane": "3"}, "fc41013010011000000000000300000000000000006a"),
    MitsiSetCase("vane 4", {}, {"vane": "4"}, {"vane": "4"}, "fc410130100110000000000004000000000000000069"),
    MitsiSetCase("vane 5", {}, {"vane": "5"}, {"vane": "5"}, "fc410130100110000000000005000000000000000068"),
    MitsiSetCase(
        "vane SWING", {}, {"vane": "SWING"}, {"vane": "SWING"}, "fc410130100110000000000007000000000000000066"
    ),
    MitsiSetCase(
        "vane AUTO", {"vane": "3"}, {"vane": "AUTO"}, {"vane": "AUTO"}, "fc41013010011000000000000000000000000000006d"
    ),
    MitsiSetCase(
        "ON, HEAT, 21.5 C, fan 2, vane SWING",
        {},
        {"power": "ON", "mode": "HEAT", "temp": "21.5", "fan": "2", "vane": "SWING"},
        {"power": "ON", "mode": "HEAT", "target_temp": 21.5, "fan_speed": "2", "vane": "SWING"},
        "fc41013010011f0001011a0307000000000000000038",
    ),
    # mode COOL equals the current mode, so diff() leaves it out (flags 0x1D, no 0x02); the same change for
    # build_set_packet() is the four fields that differ.
    MitsiSetCase(
        "ON, COOL unchanged, 24 C, fan QUIET, vane 1",
        {},
        {"power": "ON", "mode": "COOL", "temp": "24", "fan": "QUIET", "vane": "1"},
        {"power": "ON", "target_temp": 24.0, "fan_speed": "QUIET", "vane": "1"},
        "fc41013010011d000100070101000000000000000056",
    ),
]

# Wide vane: (value, the HeatPump's current `dir`, frame mitsi.py wrote for set({"dir": value}) as above,
# frame laid out as SwiCago createPacket() does it: flag 0x01 in data byte 2 and the wide-vane value in data byte 13).
WIDE_VANE_FRAMES: list[tuple[str, str, str, str]] = [
    ("<<", "|", "fc4101301001800000000000000000010000000000fc", "fc41013010010001000000000000000000000100007b"),
    ("<", "|", "fc4101301001800000000000000000020000000000fb", "fc41013010010001000000000000000000000200007a"),
    ("|", ">", "fc4101301001800000000000000000030000000000fa", "fc410130100100010000000000000000000003000079"),
    (">", "|", "fc4101301001800000000000000000040000000000f9", "fc410130100100010000000000000000000004000078"),
    (">>", "|", "fc4101301001800000000000000000050000000000f8", "fc410130100100010000000000000000000005000077"),
    ("<>", "|", "fc4101301001800000000000000000080000000000f5", "fc410130100100010000000000000000000008000074"),
    ("SWING", "|", "fc41013010018000000000000000000c0000000000f1", "fc41013010010001000000000000000000000c000070"),
]

# Replies. MQMitsi README.md prints these from "./mitsi.py /dev/ttyAMA0" and mqmitsi talking to a real
# unit, as "HP Packet: <type> : <data bytes> : <checksum>"; the frame is fc <type> 01 30 10 <data> <checksum>.
README_CONNECT_ACK: bytes = bytes.fromhex("fc7a01300100" + "54")  # HP Packet: 0x7a : 00 : 0x54
README_ROOM_20: bytes = bytes.fromhex("fc62013010" + "0300000a0000a8" + "00" * 9 + "a8")
README_SETTINGS_ON_COOL_20: bytes = bytes.fromhex("fc62013010" + "02000001030b0000000003a800000000" + "a1")
README_ROOM_21: bytes = bytes.fromhex("fc62013010" + "0300000b0000aa" + "00" * 9 + "a5")
README_SETTINGS_OFF_COOL_22: bytes = bytes.fromhex("fc62013010" + "0200000003090000000003ac00000000" + "a0")
# MQMitsi README.md, mqmitsi log after the command {"power": "ON", "temp": "18.0"}; power was already ON,
# so diff() sent the temperature alone: "Sending packet: 0x41 : 01,04,00,00,00,0d,00,...,00 : 0x6c".
README_SENT_18_C: bytes = bytes.fromhex("fc41013010" + "0104000000" + "0d" + "00" * 10 + "6c")
# MitsubishiCN105ESPHome real captures (test_cn105_reference_frames.py names each source).
ECHAVET_ON_HEAT_21_5: bytes = bytes.fromhex("fc62013010" + "02000001011a00000000" + "03ab00000000" + "91")
ECHAVET_FAN2_SWING: bytes = bytes.fromhex("fc62013010" + "02000001011a03070000" + "03ab00000000" + "87")
ECHAVET_OFF_AUTO_22_VANE_1: bytes = bytes.fromhex("fc62013010" + "02000000080900010000" + "03ac00000000" + "9a")
ECHAVET_ROOM_23: bytes = bytes.fromhex("fc62013010" + "0300000d0000ae000000" + "000000000000" + "9f")
# Synthetic, SwiCago checksum: ON, DRY, 22.5 C in the one-byte encoding only (data byte 11 is 0), fan QUIET,
# vane 4, wide vane "<<".
LEGACY_ONLY_ON_DRY_22_5: bytes = bytes.fromhex("fc62013010" + "02000001021901040000010000000000" + "39")
# Synthetic: ON, mode 0x09 (HEAT with the i-see bit 0x08), 21.5 C, as the MitsubishiCN105ESPHome capture otherwise.
ISEE_HEAT_21_5: bytes = bytes.fromhex("fc62013010" + "02000001091a0000000003ab00000000" + "89")
# Synthetic: wide vane byte 0x00 (mitsi_lookup's "NA") and 0x83 ("|" with the high-nibble flag 0x80).
WIDE_VANE_00: bytes = bytes.fromhex("fc62013010" + "0200000103090000000000ac00000000" + "a2")
WIDE_VANE_83: bytes = bytes.fromhex("fc62013010" + "0200000103090000000083ac00000000" + "1f")
# Synthetic: room temperature 23 C in data byte 3 and 23.5 C in data byte 6 (0x80 + 2 x 23.5).
ROOM_23_5: bytes = bytes.fromhex("fc62013010" + "0300000d0000af" + "00" * 9 + "9e")
# Synthetic 0x06 compressor-status replies, compressor 0x59 / 0x5A, operating 1. Their byte sums end in 0xFF and 0x00,
# so their checksums are 0xFD and 0xFC.
STATUS_CHECKSUM_FD: bytes = bytes.fromhex("fc62013010" + "0600005901" + "00" * 11 + "fd")
STATUS_CHECKSUM_FC: bytes = bytes.fromhex("fc62013010" + "0600005a01" + "00" * 11 + "fc")

# What mitsi.py decoded from each reply: the frame queued on the stub port of a new HeatPump, loop() until
# the port was empty, then to_dict() (attributes it did not set stay None and are left out here).
MITSI_DECODED: list[tuple[str, bytes, dict[str, Any]]] = [
    ("README room 20", README_ROOM_20, {"room_temp": 20}),
    (
        "README settings ON COOL 20",
        README_SETTINGS_ON_COOL_20,
        {"power": "ON", "mode": "COOL", "temp": 20, "fan": "AUTO", "vane": "AUTO", "dir": "|"},
    ),
    ("README room 21", README_ROOM_21, {"room_temp": 21}),
    (
        "README settings OFF COOL 22",
        README_SETTINGS_OFF_COOL_22,
        {"power": "OFF", "mode": "COOL", "temp": 22, "fan": "AUTO", "vane": "AUTO", "dir": "|"},
    ),
    (
        "echavet ON HEAT 21.5",
        ECHAVET_ON_HEAT_21_5,
        {"power": "ON", "mode": "HEAT", "temp": 21.5, "fan": "AUTO", "vane": "AUTO", "dir": "|"},
    ),
    (
        "echavet fan 2 SWING",
        ECHAVET_FAN2_SWING,
        {"power": "ON", "mode": "HEAT", "temp": 21.5, "fan": "2", "vane": "SWING", "dir": "|"},
    ),
    (
        "echavet OFF AUTO 22 vane 1",
        ECHAVET_OFF_AUTO_22_VANE_1,
        {"power": "OFF", "mode": "AUTO", "temp": 22, "fan": "AUTO", "vane": "1", "dir": "|"},
    ),
    ("echavet room 23", ECHAVET_ROOM_23, {"room_temp": 23}),
    (
        "legacy-only ON DRY 22.5",
        LEGACY_ONLY_ON_DRY_22_5,
        {"power": "ON", "mode": "DRY", "temp": 22.5, "fan": "QUIET", "vane": "4", "dir": "<<"},
    ),
]

# mitsi.py's attribute names and the matching ACState fields.
MITSI_TO_OURS: dict[str, str] = {
    "power": "power",
    "mode": "mode",
    "temp": "target_temp",
    "fan": "fan_speed",
    "vane": "vane",
    "dir": "wide_vane",
    "room_temp": "room_temp",
}


class LiteralFrameTests(unittest.TestCase):
    """The literals themselves are well-formed, so a typo cannot hide behind a matching typo."""

    def test_every_literal_carries_swicagos_checksum(self) -> None:
        """Each literal frame's last byte is SwiCago's checksum of the bytes before it."""
        frames: list[bytes] = [
            MITSI_CONNECT,
            *MITSI_INFO.values(),
            SWICAGO_INFO_06,
            *(bytes.fromhex(case.frame) for case in MITSI_SET_FRAMES),
            *(bytes.fromhex(frame) for _, _, mitsi, swicago in WIDE_VANE_FRAMES for frame in (mitsi, swicago)),
            README_CONNECT_ACK,
            README_SENT_18_C,
            *(frame for _, frame, _ in MITSI_DECODED),
            ISEE_HEAT_21_5,
            WIDE_VANE_00,
            WIDE_VANE_83,
            ROOM_23_5,
            STATUS_CHECKSUM_FD,
            STATUS_CHECKSUM_FC,
        ]
        for frame in frames:
            with self.subTest(frame=frame.hex()):
                self.assertEqual(frame[-1], reference_checksum(frame[:-1]))
                self.assertEqual(len(frame), 5 + frame[4] + 1)


class OutgoingFrameTests(unittest.TestCase):
    """The frames `cn105.py` sends are the bytes `mitsi.py` sends for the same intent."""

    def test_connect_frame_matches_mitsi_start_packet(self) -> None:
        """`build_connect_packet()` equals what `HeatPump.connect()` writes."""
        self.assertEqual(build_connect_packet().hex(), MITSI_CONNECT.hex())

    def test_info_requests_match_mitsi_info_packets(self) -> None:
        """The `0x02` and `0x03` requests equal `HeatPump.info_packets`.

        `cn105.py` also asks for `0x06` (compressor status, SwiCago `RQST_PKT_STATUS`), which `mitsi.py`
        never requests.
        """
        for subtype, frame in MITSI_INFO.items():
            with self.subTest(subtype=subtype):
                self.assertEqual(build_info_request_packet(subtype).hex(), frame.hex())
        self.assertEqual(build_info_request_packet(0x06).hex(), SWICAGO_INFO_06.hex())
        self.assertNotIn(0x06, MITSI_INFO)

    def test_set_packets_match_mitsi(self) -> None:
        """Power, mode, temperature (half degrees included), fan and vane frames are byte-identical.

        `temp_mode=False` is the unit that reports only the one-byte setpoint (data byte 11 of its settings
        reply is 0), the only encoding `mitsi.py` knows. Both put 31 minus the whole degrees in the low
        nibble of data byte 5 and add 0x10 for a half degree (mitsi_lookup TEMP; muart celsius_to_setpoint).
        """
        for case in MITSI_SET_FRAMES:
            with self.subTest(case=case.name):
                self.assertEqual(build_set_packet(temp_mode=False, **case.ours).hex(), case.frame)

    def test_mqmitsi_readme_logged_the_same_set_packet(self) -> None:
        """The set packet MQMitsi's README logged against a real unit equals mitsi.py's and ours."""
        eighteen: MitsiSetCase = next(case for case in MITSI_SET_FRAMES if case.name == "18 C")
        self.assertEqual(README_SENT_18_C.hex(), eighteen.frame)
        self.assertEqual(build_set_packet(target_temp=18.0, temp_mode=False).hex(), README_SENT_18_C.hex())

    def test_half_degree_setpoint_by_temp_mode_differs_from_mitsi(self) -> None:
        """On a 0.5 C unit `cn105.py` writes data byte 14; `build_set_packet(temp_mode=None)` writes both bytes.

        `mitsi.py` only ever writes data byte 5. `cn105.py` learns from the settings reply whether the unit
        uses data byte 11 (128 + 2 x C), like SwiCago's `tempMode`: then it writes only data byte 14, as
        SwiCago's createPacket() does, and otherwise only data byte 5. The function still writes both bytes
        for `temp_mode=None`, but the controller never sends that frame: before its first command it asks for
        a settings reply, and sends nothing without one.
        """
        mitsi_22_5: str = next(case.frame for case in MITSI_SET_FRAMES if case.name == "22.5 C")
        both: str = "fc41013010" + "0104000000" + "19" + "00" * 8 + "ad00" + "b3"
        enhanced_only: str = "fc41013010" + "0104" + "00" * 12 + "ad00" + "cc"
        self.assertEqual(build_set_packet(target_temp=22.5, temp_mode=None).hex(), both)
        self.assertEqual(build_set_packet(target_temp=22.5, temp_mode=True).hex(), enhanced_only)
        # Same flags and byte 5 as mitsi.py when both are sent; only byte 14 and the checksum differ.
        differing: list[int] = [
            index for index, (a, b) in enumerate(zip(bytes.fromhex(both), bytes.fromhex(mitsi_22_5))) if a != b
        ]
        self.assertEqual(differing, [5 + 14, 21])
        for frame in (both, enhanced_only):
            self.assertEqual(bytes.fromhex(frame)[-1], reference_checksum(bytes.fromhex(frame)[:-1]))

    def test_31_5_c_is_clamped_to_31_c(self) -> None:
        """`mitsi_lookup.TEMP` has 31.5 C (0x10); `cn105.py` clamps to 16-31 C and sends 31 C.

        The one-byte encoding's low nibble spans 31 down to 16 C, mitsi_lookup pairs each whole degree with
        a half degree, and SwiCago's setTemperature() clamps at 31 C. `mitsi.py` wrote
        fc410130100104000000100000000000000000000069 for set({"temp": "31.5"}).
        """
        mitsi_31_5: str = "fc410130100104000000100000000000000000000069"
        mitsi_31: str = next(case.frame for case in MITSI_SET_FRAMES if case.name == "31 C")
        self.assertEqual(build_set_packet(target_temp=31.5, temp_mode=False).hex(), mitsi_31)
        self.assertNotEqual(mitsi_31, mitsi_31_5)

    def test_unchanged_fields_are_sent_as_given(self) -> None:
        """`mitsi.py` drops fields equal to its cached state; `cn105.py` sends every field it is given.

        The agent passes on exactly the fields the WebUI sent, without a diff against its cache. Sending
        the current mode again (flag 0x02, COOL 0x03) is what the IR remote does with every press.
        """
        mitsi_frame: str = next(case.frame for case in MITSI_SET_FRAMES if case.name.startswith("ON, COOL unchanged"))
        with_mode: str = "fc41013010" + "011f0001030701" + "01" + "00" * 8 + "51"
        built: str = build_set_packet(
            power="ON", mode="COOL", target_temp=24.0, fan_speed="QUIET", vane="1", temp_mode=False
        ).hex()
        self.assertEqual(built, with_mode)
        self.assertNotEqual(built, mitsi_frame)
        self.assertEqual(bytes.fromhex(with_mode)[-1], reference_checksum(bytes.fromhex(with_mode)[:-1]))

    def test_wide_vane_follows_swicago_not_mitsi(self) -> None:
        """Wide vane: `mitsi.py` uses flag 0x80 in data byte 1 and data byte 10; SwiCago 0x01 in byte 2, byte 13.

        Data byte 10 is where the unit *reports* the wide vane in its settings reply (all three agree on
        that). As a command it is unproven: MQMitsi's README says the horizontal-vane codes were never
        worked out, and MiniSplitPi.py tests `dir` against `DIR`, which it never imports, so MiniSplitPi
        never sent one. `cn105.py` sends SwiCago's layout.
        """
        for value, _current, mitsi_frame, swicago_frame in WIDE_VANE_FRAMES:
            with self.subTest(wide_vane=value):
                built: bytes = build_set_packet(wide_vane=value)
                self.assertEqual(built.hex(), swicago_frame)
                self.assertNotEqual(built.hex(), mitsi_frame)
                mitsi: bytes = bytes.fromhex(mitsi_frame)
                self.assertEqual((mitsi[5 + 1], mitsi[5 + 2]), (0x80, 0x00))
                self.assertEqual((built[5 + 1], built[5 + 2]), (0x00, 0x01))
                self.assertEqual(built[5 + 13], mitsi[5 + 10])
        mitsi_all_six: str = "fc41013010019f0001011b06050000010000000000b5"
        ours_all_six: str = "fc41013010011f0101011b0605000000000001000034"
        built_all_six: str = build_set_packet(
            power="ON", mode="HEAT", target_temp=20.5, fan_speed="4", vane="5", wide_vane="<<", temp_mode=False
        ).hex()
        self.assertEqual(built_all_six, ours_all_six)
        self.assertNotEqual(built_all_six, mitsi_all_six)

    def test_checksum_is_masked_where_mitsi_goes_negative(self) -> None:
        """When the byte sum ends in 0xFD-0xFF, SwiCago and `cn105.py` give 0xFF-0xFD; `mitsi.py` goes negative.

        diff() for a change of `dir` alone to "NA" builds Packet.build(0x41, [0x01, 0x80] + [0x00] * 14),
        whose byte sum is 0x1FF: its last element came out as -3 (0xFC - 0xFF), and bytearray() then raised
        "ValueError: byte must be in range(0, 256)", so mitsi.py cannot send it.
        """
        frame: bytes = bytes.fromhex("fc41013010" + "0180" + "00" * 14)
        mitsi_checksum: int = -3
        self.assertEqual(compute_checksum(frame), 0xFD)
        self.assertEqual(compute_checksum(frame), mitsi_checksum & 0xFF)
        self.assertEqual(reference_checksum(frame), 0xFD)


class ReplyDecodingTests(unittest.TestCase):
    """Replies decode to what `mitsi.py` decoded from them, except where SwiCago reads more."""

    def test_replies_decode_like_mitsi(self) -> None:
        """Every field `mitsi.py` decoded from these replies, `cn105.py` decodes to the same value."""
        for name, frame, mitsi_decoded in MITSI_DECODED:
            state: ACState = ACState()
            with self.subTest(reply=name):
                self.assertTrue(verify_packet(frame))
                self.assertTrue(parse_info_response(frame, state))
                for mitsi_field, value in mitsi_decoded.items():
                    self.assertEqual(getattr(state, MITSI_TO_OURS[mitsi_field]), value, mitsi_field)

    def test_isee_mode_is_decoded_where_mitsi_gives_none(self) -> None:
        """Mode byte 0x09: `mitsi.py` set `mode` to None and logged "Failed to lookup 9 from MODE".

        Units with an i-see sensor add 0x08 to the mode; SwiCago subtracts it from a mode byte above 0x08, and
        so does `cn105.py`, which reads HEAT. The other fields agree with mitsi.py: ON, 21.5, AUTO, AUTO, "|".
        """
        state: ACState = ACState(mode="COOL")
        self.assertTrue(parse_info_response(ISEE_HEAT_21_5, state))
        self.assertEqual(
            (state.power, state.mode, state.target_temp, state.fan_speed, state.vane, state.wide_vane),
            ("ON", "HEAT", 21.5, "AUTO", "AUTO", "|"),
        )

    def test_wide_vane_bytes_mitsi_reads_differently(self) -> None:
        """Wide vane byte 0x00: `mitsi.py` gave "NA". Byte 0x83: it gave None and logged an error.

        `cn105.py` reports 0x00 as not reported (empty text), like mitsi.py's "NA", instead of keeping an
        earlier value or the `|` default (SwiCago would fall back to "<<"). For 0x83 it reads the low nibble,
        as SwiCago does, giving "|". Like SwiCago, the controller also remembers that the
        last settings reply had the high nibble 0x8 and sets bit 0x80 in its next wide-vane command
        (`test_cn105_pacing.WideVaneFlagTests`); mitsi.py does neither.
        """
        for before in (">>", "|"):
            with self.subTest(before=before):
                state: ACState = ACState(wide_vane=before)
                self.assertTrue(parse_info_response(WIDE_VANE_00, state))
                self.assertEqual(state.wide_vane, "")
                self.assertTrue(parse_info_response(WIDE_VANE_83, state))
                self.assertEqual(state.wide_vane, "|")

    def test_half_degree_room_temperature_where_mitsi_reads_whole_degrees(self) -> None:
        """Room temperature: `mitsi.py` reads only data byte 3 and gave 23; `cn105.py` reads byte 6, 23.5.

        Like SwiCago, `cn105.py` takes data byte 6 whenever it is not zero (the byte minus 128, halved), so a byte under
        0x80 is a room below 0 C: 0x7E is -1.0 C, where data byte 3 would say 23.
        """
        state: ACState = ACState()
        self.assertTrue(parse_info_response(ROOM_23_5, state))
        self.assertEqual(state.room_temp, 23.5)
        below_zero: bytearray = bytearray(ROOM_23_5[:-1])
        below_zero[5 + 6] = 0x7E
        below_zero.append(reference_checksum(bytes(below_zero)))
        self.assertTrue(parse_info_response(bytes(below_zero), state))
        self.assertEqual(state.room_temp, -1.0)

    def test_status_replies_mitsi_rejects_or_drops(self) -> None:
        """`mitsi.py` logged "HP Packet Invalid" for the 0xFD frame and dropped the 0xFC frame without a word.

        Its checksum check fails when the byte sum ends in 0xFD-0xFF (see above), and it restarts a frame at
        every 0xFC byte, including a checksum of 0xFC. It never requests `0x06` anyway; `cn105.py` does and
        reads `operating` from data byte 4, as SwiCago does.
        """
        for frame in (STATUS_CHECKSUM_FD, STATUS_CHECKSUM_FC):
            state: ACState = ACState(operating=False)
            with self.subTest(frame=frame.hex()):
                self.assertTrue(verify_packet(frame))
                self.assertTrue(parse_info_response(frame, state))
                self.assertTrue(state.operating)

    def test_acknowledgements_are_valid_frames_but_not_info_replies(self) -> None:
        """`mitsi.py` only logs the `0x7A` connect reply ("HP Packet: 0x7a : 00 : 0x54" in its README).

        `cn105.py` accepts the frame and the controller checks its type itself; it is not a `0x62` reply.
        """
        self.assertTrue(verify_packet(README_CONNECT_ACK))
        self.assertFalse(parse_info_response(README_CONNECT_ACK, ACState()))


class ReplayPort:
    """Stand-in for `serial.Serial` that answers each request with a fixed frame."""

    def __init__(self, replies: dict[tuple[int, int], bytes]) -> None:
        """Store the replies.

        Args:
            replies: `(packet type, info subtype or 0)` of a request mapped to the bytes sent back.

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
            data: Request frame.

        Returns:
            Number of bytes written.

        """
        frame: bytes = bytes(data)
        self.written.append(frame)
        key: tuple[int, int] = (frame[1], frame[5] if frame[1] == 0x42 else 0)
        self.rx.extend(self.replies.get(key, b""))
        return len(frame)

    def flush(self) -> None:
        """Do nothing; writes complete at once."""

    def read(self, size: int = 1) -> bytes:
        """Return up to `size` queued bytes; an empty queue acts like a read timeout.

        Args:
            size: Maximum number of bytes.

        Returns:
            The bytes read.

        """
        chunk: bytes = bytes(self.rx[:size])
        del self.rx[:size]
        return chunk

    def close(self) -> None:
        """Do nothing."""


class SkippedSleepClock:
    """Stand-in for the `time` module inside `cn105.py` whose `sleep()` moves a fake monotonic clock.

    `cn105.py` keeps its frames at least 1 s apart and waits 2 s after opening the port, as `mitsi.py`
    and SwiCago do; this clock lets those waits pass at once. It changes no frame.
    """

    def __init__(self) -> None:
        """Start the fake monotonic clock at 1000 s."""
        self.now: float = 1000.0

    def monotonic(self) -> float:
        """Return the fake monotonic time.

        Returns:
            Seconds.

        """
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
        self.now += seconds


class LinkTests(unittest.TestCase):
    """The controller, on a port that replays real and synthetic replies, against what `mitsi.py` did."""

    def setUp(self) -> None:
        """Install a stand-in `serial` module whose `Serial` records its arguments, and skip the pacing waits."""
        self.enterContext(patch.object(cn105_module, "time", SkippedSleepClock()))
        self.opened: list[dict[str, Any]] = []
        self.port: ReplayPort = ReplayPort({})
        fake_serial: types.SimpleNamespace = types.SimpleNamespace(
            EIGHTBITS=8, PARITY_EVEN="E", STOPBITS_ONE=1, Serial=self._open
        )
        self.enterContext(patch.dict(sys.modules, {"serial": fake_serial}))

    def _open(self, **kwargs: Any) -> ReplayPort:
        """Record the `serial.Serial` arguments and return the replay port.

        Args:
            **kwargs: Arguments passed to `serial.Serial`.

        Returns:
            The replay port.

        """
        self.opened.append(kwargs)
        return self.port

    def _connect(self, status_reply: bytes) -> MitsubishiCN105:
        """Connect a controller to a unit that answers with MQMitsi's README frames and `status_reply`.

        Args:
            status_reply: The reply to the `0x06` request.

        Returns:
            The controller after `connect()`.

        """
        self.port.replies = {
            (0x5A, 0): README_CONNECT_ACK,
            (0x42, 0x02): README_SETTINGS_ON_COOL_20,
            (0x42, 0x03): README_ROOM_20,
            (0x42, 0x06): status_reply,
        }
        controller: MitsubishiCN105 = MitsubishiCN105(mock=False)
        controller.connect()
        return controller

    def test_serial_settings_match_mitsi(self) -> None:
        """2400 baud, 8 data bits, even parity, 1 stop bit, as mitsi.py; the read timeout differs.

        mitsi.py opens the port with `timeout=0` and reads whatever arrived since its last loop() (at most
        22 bytes, about once a second); `cn105.py` waits up to 1 s for each reply. MiniSplitPi uses
        `/dev/ttyAMA0`; `/dev/serial0` is the same PL011 UART once Bluetooth is disabled (both guides set
        `dtoverlay=disable-bt`).
        """
        controller: MitsubishiCN105 = self._connect(STATUS_CHECKSUM_FD)
        self.assertEqual(controller.serial_port, "/dev/serial0")
        self.assertEqual(len(self.opened), 1)
        opened: dict[str, Any] = self.opened[0]
        self.assertEqual(opened["baudrate"], MITSI_SERIAL_ARGS[1])
        self.assertEqual(opened["parity"], MITSI_SERIAL_KWARGS["parity"])
        self.assertEqual((opened["bytesize"], opened["stopbits"]), (8, 1))
        self.assertEqual(opened["timeout"], 1.0)
        self.assertNotEqual(opened["timeout"], MITSI_SERIAL_KWARGS["timeout"])

    def test_connect_and_poll_on_mqmitsi_readme_frames(self) -> None:
        """Fed the README's real replies, `cn105.py` reports what MiniSplitPi's API reported from them.

        A HeatPump fed the settings reply and then the room reply reported
        {"power": "ON", "mode": "COOL", "temp": 20, "fan": "AUTO", "vane": "AUTO", "dir": "|", "room_temp": 20}
        with `valid` true. Unlike mitsi.py, `cn105.py` is `connected` only after the `0x7A` reply, and it also
        asks for `0x06`.
        """
        controller: MitsubishiCN105 = self._connect(STATUS_CHECKSUM_FC)
        state: ACState = controller.state
        self.assertTrue(state.connected)
        self.assertEqual(
            (state.power, state.mode, state.target_temp, state.fan_speed, state.vane, state.wide_vane, state.room_temp),
            ("ON", "COOL", 20, "AUTO", "AUTO", "|", 20),
        )
        self.assertTrue(state.operating)
        self.assertEqual(
            [frame.hex() for frame in self.port.written],
            [MITSI_CONNECT.hex(), MITSI_INFO[0x02].hex(), MITSI_INFO[0x03].hex(), SWICAGO_INFO_06.hex()],
        )

    def test_poll_reads_the_status_frames_mitsi_loses(self) -> None:
        """Through the real read path, the 0xFD and 0xFC status frames are read and decoded.

        `cn105.py` reads the header and then exactly the announced length, so a 0xFC inside a frame is data.
        """
        for status in (STATUS_CHECKSUM_FD, STATUS_CHECKSUM_FC):
            with self.subTest(frame=status.hex()):
                self.port = ReplayPort({})
                controller: MitsubishiCN105 = self._connect(status)
                self.assertTrue(controller.state.connected)
                self.assertTrue(controller.state.operating)

    def test_no_connect_reply_means_not_connected(self) -> None:
        """`mitsi.py` writes the connect frame and never looks for a reply; `cn105.py` needs the `0x7A` reply."""
        controller: MitsubishiCN105 = MitsubishiCN105(mock=False)
        self.assertFalse(controller.connect())
        self.assertFalse(controller.state.connected)
        self.assertEqual([frame.hex() for frame in self.port.written], [MITSI_CONNECT.hex()])


if __name__ == "__main__":
    unittest.main()
