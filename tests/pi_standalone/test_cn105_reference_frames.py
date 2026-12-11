"""Golden-vector tests for the CN105 frame codec, using frames from public references.

Sources (every literal frame below names one of them):

- SwiCago/HeatPump `src/HeatPump.h` (`CONNECT`, `HEADER`, `INFOHEADER`, `INFOMODE`, the byte maps) and
  `src/HeatPump.cpp` (`checkSum()`, which takes 0xFC minus the sum of every byte before the checksum and keeps the
  low byte; `createPacket()`; `createInfoPacket()`).
- MitsubishiCN105ESPHome/MitsubishiCN105ESPHome (formerly echavet/MitsubishiCN105ESPHome), commit `b24e428`:
  `tests/unit/test_real_frames.cpp`, `test_frame_parser.cpp`, `test_protocol.cpp` and `test_checksum.cpp`: frames
  and checksums, most of them captured from a real indoor unit (BSD 2-Clause; see `THIRD-PARTY-NOTICES.md`).
- muart-group IT protocol reference `docs/developer/it-protocol/index.mdx` (checksum) and
  `data-types/temperature-units.md` (`setpoint_to_celsius` / `celsius_to_setpoint`).
- Frames recorded on 2026-12-04 by running SwiCago/HeatPump's unmodified library (commit dc898d5) against a
  simulated unit: the wide-vane commands it sends to a unit whose settings reply flags the wide vane with
  the high nibble 0x8 (`SWICAGO_FLAGGED_WIDE_VANE` and its neighbours). They are data, recorded by running
  the library; no file of the library, and none of its code, is in this project. Where the code or the
  tests state the same protocol rule, they state it in their own code.

These tests are Django-free and use only the standard library, so they also run on the Pi's own
Python: `python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent.cn105 import (  # noqa: E402
    ACState,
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


# SwiCago HeatPump.h CONNECT[] and MitsubishiCN105ESPHome test_frame_parser.cpp "Real frame: CONNECT handshake".
CONNECT_FRAME: bytes = bytes.fromhex("fc5a013002ca01a8")
# MitsubishiCN105ESPHome test_frame_parser.cpp "Real frame: CONNECT response (ACK)".
CONNECT_ACK_FRAME: bytes = bytes.fromhex("fc7a01300100" + "54")
# SwiCago createInfoPacket() for the info requests 0x02, 0x03 and 0x06;
# MitsubishiCN105ESPHome test_checksum.cpp gives 0x7B for 0x02.
INFO_REQUEST_FRAMES: dict[int, bytes] = {
    0x02: bytes.fromhex("fc42013010" + "02" + "00" * 15 + "7b"),
    0x03: bytes.fromhex("fc42013010" + "03" + "00" * 15 + "7a"),
    0x06: bytes.fromhex("fc42013010" + "06" + "00" * 15 + "77"),
}
# MitsubishiCN105ESPHome test_real_frames.cpp RealChecksum.Settings_ON_HEAT_21_5
# (ON, HEAT, 21.5 C, fan AUTO, vane AUTO, wide |).
REAL_SETTINGS_ON_HEAT_21_5: bytes = bytes.fromhex("fc62013010" + "02000001011a00000000" + "03ab00000000" + "91")
# MitsubishiCN105ESPHome test_frame_parser.cpp CompleteSettingsFrame (OFF, HEAT, 19.5 C).
REAL_SETTINGS_OFF_HEAT_19_5: bytes = bytes.fromhex("fc62013010" + "02000000011c00000000" + "03a700000000" + "94")
# MitsubishiCN105ESPHome test_protocol.cpp ProtocolChecksum.RealSettingsResponse (OFF, AUTO, 22.0 C, vane 1).
REAL_SETTINGS_OFF_AUTO_22: bytes = bytes.fromhex("fc62013010" + "02000000080900010000" + "03ac00000000" + "9a")
# MitsubishiCN105ESPHome test_frame_parser.cpp SequentialFrames (ON, HEAT, 21.5 C, fan "2", vane SWING).
REAL_SETTINGS_FAN2_SWING: bytes = bytes.fromhex("fc62013010" + "02000001011a03070000" + "03ab00000000" + "87")
# MitsubishiCN105ESPHome test_real_frames.cpp RealChecksum.RoomTemp_23C (both encodings say 23.0 C).
REAL_ROOM_TEMP_23: bytes = bytes.fromhex("fc62013010" + "0300000d0000ae000000" + "000000000000" + "9f")
# MitsubishiCN105ESPHome test_real_frames.cpp RealChecksum.StatusIdle (compressor not operating).
REAL_STATUS_IDLE: bytes = bytes.fromhex("fc62013010" + "06" + "00" * 15 + "57")

# Recorded from SwiCago's library: the wide-vane command alone, for a unit whose last settings reply carried
# data byte 10 with the high nibble 0x8 (vectors 4148 to 4154; the one-byte-form vectors 1480 to 1486 are the
# same frames), and for one whose reply carried the plain value (vectors 2814 to 2820 and 611 to 617).
SWICAGO_FLAGGED_WIDE_VANE: dict[str, str] = {
    "<<": "fc4101301001000100000000000000000000810000fb",
    "<": "fc4101301001000100000000000000000000820000fa",
    "|": "fc4101301001000100000000000000000000830000f9",
    ">": "fc4101301001000100000000000000000000840000f8",
    ">>": "fc4101301001000100000000000000000000850000f7",
    "<>": "fc4101301001000100000000000000000000880000f4",
    "SWING": "fc41013010010001000000000000000000008c0000f0",
}
SWICAGO_PLAIN_WIDE_VANE: dict[str, str] = {
    "<<": "fc41013010010001000000000000000000000100007b",
    "<": "fc41013010010001000000000000000000000200007a",
    "|": "fc410130100100010000000000000000000003000079",
    ">": "fc410130100100010000000000000000000004000078",
    ">>": "fc410130100100010000000000000000000005000077",
    "<>": "fc410130100100010000000000000000000008000074",
    "SWING": "fc41013010010001000000000000000000000c000070",
}
# Recorded from SwiCago's library on a flagged unit: mode COOL with wide vane "|" (vector 4242), and 16 C in the
# one-byte form with wide vane "<<" (vector 1597).
SWICAGO_FLAGGED_MODE_COOL_WIDE_CENTRE: str = "fc4101301001020100030000000000000000830000f4"
SWICAGO_FLAGGED_ONE_BYTE_16_C_WIDE_FAR_LEFT: str = "fc4101301001040100000f00000000000000810000e8"


class ReferenceChecksumTests(unittest.TestCase):
    """The test-side checksum helper reproduces every published checksum it is used for."""

    def test_helper_matches_published_frames(self) -> None:
        """Each literal frame's last byte equals the SwiCago formula over the bytes before it."""
        frames: list[bytes] = [
            CONNECT_FRAME,
            CONNECT_ACK_FRAME,
            *INFO_REQUEST_FRAMES.values(),
            REAL_SETTINGS_ON_HEAT_21_5,
            REAL_SETTINGS_OFF_HEAT_19_5,
            REAL_SETTINGS_OFF_AUTO_22,
            REAL_SETTINGS_FAN2_SWING,
            REAL_ROOM_TEMP_23,
            REAL_STATUS_IDLE,
        ]
        for frame in frames:
            with self.subTest(frame=frame.hex()):
                self.assertEqual(frame[-1], reference_checksum(frame[:-1]))

    def test_compute_checksum_matches_echavet_vectors(self) -> None:
        """Literal input/output pairs from MitsubishiCN105ESPHome test_checksum.cpp and test_protocol.cpp."""
        self.assertEqual(compute_checksum(bytes.fromhex("fc5a013002ca01")), 0xA8)
        self.assertEqual(compute_checksum(b""), 0xFC)
        self.assertEqual(compute_checksum(bytes([0xFF, 0xFF, 0xFF, 0xFF])), 0x00)
        self.assertEqual(compute_checksum(bytes([0x42])), 0xBA)
        self.assertEqual(compute_checksum(bytes([0xFC, 0x04])), 0xFC)
        self.assertEqual(compute_checksum(REAL_SETTINGS_OFF_AUTO_22[:-1]), 0x9A)


class OutgoingFrameTests(unittest.TestCase):
    """Frames the agent sends are byte-identical to the reference frames."""

    def test_connect_packet_matches_swicago(self) -> None:
        """`build_connect_packet()` equals SwiCago's CONNECT constant."""
        self.assertEqual(build_connect_packet(), CONNECT_FRAME)

    def test_info_requests_match_swicago_create_info_packet(self) -> None:
        """The three info requests equal SwiCago createInfoPacket() output."""
        for subtype, expected in INFO_REQUEST_FRAMES.items():
            with self.subTest(subtype=subtype):
                self.assertEqual(build_info_request_packet(subtype), expected)

    def test_set_packets_match_real_captures(self) -> None:
        """SET frames captured from a real unit (MitsubishiCN105ESPHome test_real_frames.cpp RealChecksum.SET_*)."""
        cases: list[tuple[str, bytes, bytes]] = [
            (
                "SET_Heat_21_5",
                build_set_packet(power="ON", mode="HEAT", target_temp=21.5, temp_mode=True),
                bytes.fromhex("fc41013010" + "0107000101" + "00" * 9 + "ab00" + "c9"),
            ),
            (
                "SET_FanOnly_19_5",
                build_set_packet(power="ON", mode="FAN", target_temp=19.5, temp_mode=True),
                bytes.fromhex("fc41013010" + "0107000107" + "00" * 9 + "a700" + "c7"),
            ),
            (
                "SET_OFF_21_5",
                build_set_packet(power="OFF", target_temp=21.5, temp_mode=True),
                bytes.fromhex("fc41013010" + "0105000000" + "00" * 9 + "ab00" + "cd"),
            ),
            (
                "SET_VaneUp",
                build_set_packet(vane="2"),
                bytes.fromhex("fc41013010" + "0110000000" + "0000" + "02" + "00" * 8 + "6b"),
            ),
            (
                "SET_FanMedium",
                build_set_packet(fan_speed="2"),
                bytes.fromhex("fc41013010" + "0108000000" + "00" + "03" + "00" * 9 + "72"),
            ),
            (
                "SET_VaneSwing",
                build_set_packet(vane="SWING"),
                bytes.fromhex("fc41013010" + "0110000000" + "0000" + "07" + "00" * 8 + "66"),
            ),
        ]
        for name, built, captured in cases:
            with self.subTest(name=name):
                self.assertEqual(built.hex(), captured.hex())

    def test_set_packet_all_fields_matches_swicago_create_packet(self) -> None:
        """Every field set, laid out as SwiCago createPacket() does (flags 0x1F / 0x01, fan, vane, wide vane)."""
        # Header fc 41 01 30 10 and data byte 0 = 0x01; data byte 1 = 0x1F and data byte 2 = 0x01 (the flags); power
        # ON, COOL, fan QUIET, vane "2", wide vane "|" in data byte 13; in the half-degree form 22.5 C is
        # 22.5 x 2 + 128 = 0xAD in data byte 14.
        enhanced: bytes = bytes.fromhex("fc41013010" + "011f010103" + "00" + "0102" + "00" * 5 + "03ad00" + "a6")
        self.assertEqual(
            build_set_packet(
                power="ON",
                mode="COOL",
                target_temp=22.5,
                fan_speed="QUIET",
                vane="2",
                wide_vane="|",
                temp_mode=True,
            ).hex(),
            enhanced.hex(),
        )
        # In the one-byte form 22 C is 31 - 22 = 0x09 in data byte 5, and data byte 14 stays zero.
        legacy: bytes = bytes.fromhex("fc41013010" + "011f010103" + "09" + "0102" + "00" * 5 + "030000" + "4a")
        self.assertEqual(
            build_set_packet(
                power="ON",
                mode="COOL",
                target_temp=22.0,
                fan_speed="QUIET",
                vane="2",
                wide_vane="|",
                temp_mode=False,
            ).hex(),
            legacy.hex(),
        )
        for frame in (enhanced, legacy):
            self.assertEqual(frame[-1], reference_checksum(frame[:-1]))

    def test_legacy_setpoint_encodes_half_degree_bit(self) -> None:
        """Muart celsius_to_setpoint: 22.5 C -> 0x19, 22.0 C -> 0x09, 31.0 C -> 0x00, 16.5 C -> 0x1F."""
        for celsius, wire in ((22.5, 0x19), (22.0, 0x09), (31.0, 0x00), (16.0, 0x0F), (16.5, 0x1F)):
            with self.subTest(celsius=celsius):
                payload: bytes = build_set_packet(target_temp=celsius, temp_mode=False)[5:-1]
                self.assertEqual(payload[5], wire)
                self.assertEqual(payload[14], 0x00)

    def test_build_set_packet_rejects_wrong_types_with_value_error(self) -> None:
        """Bad types and non-finite numbers raise ValueError, never AttributeError or OverflowError."""
        bad_calls: list[dict[str, Any]] = [
            {"power": 1},
            {"power": True},
            {"mode": True},
            {"mode": None, "fan_speed": 2},
            {"vane": 3},
            {"wide_vane": ["|"]},
            {"target_temp": float("inf")},
            {"target_temp": float("-inf")},
            {"target_temp": float("nan")},
            {"target_temp": 10**400},
            {"target_temp": True},
            {"target_temp": "22"},
            {"target_temp": {"invalid": 1}},
        ]
        for kwargs in bad_calls:
            with self.subTest(kwargs=repr(kwargs)), self.assertRaises(ValueError):
                build_set_packet(**kwargs)

    def test_huge_finite_target_temp_is_clamped(self) -> None:
        """Finite numbers stay valid and are clamped to 16-31 C (clamping is intended behaviour)."""
        self.assertEqual(build_set_packet(target_temp=1e308, temp_mode=True)[5 + 14], 0x80 | 62)
        self.assertEqual(build_set_packet(target_temp=-1e308, temp_mode=True)[5 + 14], 0x80 | 32)
        self.assertEqual(build_set_packet(target_temp=22, temp_mode=True)[5 + 14], 0x80 | 44)


class IncomingFrameTests(unittest.TestCase):
    """Real captured replies are accepted and decoded; corrupted ones are rejected."""

    def test_verify_packet_accepts_real_frames(self) -> None:
        """Every captured reply passes `verify_packet`."""
        for frame in (
            CONNECT_ACK_FRAME,
            REAL_SETTINGS_ON_HEAT_21_5,
            REAL_SETTINGS_OFF_HEAT_19_5,
            REAL_SETTINGS_OFF_AUTO_22,
            REAL_SETTINGS_FAN2_SWING,
            REAL_ROOM_TEMP_23,
            REAL_STATUS_IDLE,
        ):
            with self.subTest(frame=frame.hex()):
                self.assertTrue(verify_packet(frame))

    def test_verify_packet_rejects_any_single_byte_flip(self) -> None:
        """Flipping one bit anywhere in a real frame makes it invalid."""
        for index in range(len(REAL_SETTINGS_ON_HEAT_21_5)):
            corrupted: bytearray = bytearray(REAL_SETTINGS_ON_HEAT_21_5)
            corrupted[index] ^= 0x01
            with self.subTest(index=index):
                self.assertFalse(verify_packet(bytes(corrupted)))
        self.assertFalse(verify_packet(REAL_SETTINGS_ON_HEAT_21_5[:-1]))
        self.assertFalse(verify_packet(REAL_SETTINGS_ON_HEAT_21_5 + b"\x00"))
        # MitsubishiCN105ESPHome test_frame_parser.cpp BadChecksum: the connect ACK with 0x55 instead of 0x54.
        self.assertFalse(verify_packet(bytes.fromhex("fc7a01300100" + "55")))

    def test_parse_real_settings_frames(self) -> None:
        """Settings replies decode to what each capture holds (MitsubishiCN105ESPHome's tests record part of it)."""
        state: ACState = ACState()
        self.assertTrue(parse_info_response(REAL_SETTINGS_ON_HEAT_21_5, state))
        self.assertEqual(
            (state.power, state.mode, state.target_temp, state.fan_speed, state.vane, state.wide_vane),
            ("ON", "HEAT", 21.5, "AUTO", "AUTO", "|"),
        )
        self.assertTrue(parse_info_response(REAL_SETTINGS_OFF_HEAT_19_5, state))
        self.assertEqual((state.power, state.mode, state.target_temp), ("OFF", "HEAT", 19.5))
        self.assertTrue(parse_info_response(REAL_SETTINGS_OFF_AUTO_22, state))
        self.assertEqual((state.power, state.mode, state.target_temp, state.vane), ("OFF", "AUTO", 22.0, "1"))
        self.assertTrue(parse_info_response(REAL_SETTINGS_FAN2_SWING, state))
        self.assertEqual((state.power, state.fan_speed, state.vane), ("ON", "2", "SWING"))

    def test_parse_real_room_temp_and_status_frames(self) -> None:
        """Room temperature and compressor-status replies decode to what the captures hold (23 C, not operating)."""
        state: ACState = ACState(room_temp=0.0, operating=True)
        self.assertTrue(parse_info_response(REAL_ROOM_TEMP_23, state))
        self.assertEqual(state.room_temp, 23.0)
        self.assertTrue(parse_info_response(REAL_STATUS_IDLE, state))
        self.assertFalse(state.operating)

    def test_legacy_setpoint_byte_decodes_half_degree_bit(self) -> None:
        """With the enhanced byte 11 cleared, byte 5 decodes as muart setpoint_to_celsius does.

        The real captures carry 0x1A next to 0xAB (21.5 C) and 0x1C next to 0xA7 (19.5 C), so byte 5
        alone must give the same temperature.
        """
        for frame, expected in ((REAL_SETTINGS_ON_HEAT_21_5, 21.5), (REAL_SETTINGS_OFF_HEAT_19_5, 19.5)):
            legacy_only: bytearray = bytearray(frame[:-1])
            legacy_only[5 + 11] = 0x00
            legacy_only.append(reference_checksum(bytes(legacy_only)))
            state: ACState = ACState()
            with self.subTest(expected=expected):
                self.assertTrue(parse_info_response(bytes(legacy_only), state))
                self.assertEqual(state.target_temp, expected)
        whole_degree: bytearray = bytearray(REAL_SETTINGS_OFF_AUTO_22[:-1])
        whole_degree[5 + 11] = 0x00
        whole_degree.append(reference_checksum(bytes(whole_degree)))
        state = ACState()
        self.assertTrue(parse_info_response(bytes(whole_degree), state))
        self.assertEqual(state.target_temp, 22.0)


def room_reply(byte3: int, byte6: int) -> bytes:
    """Build a room-temperature reply (`0x62`, data byte 0 = `0x03`) with the reference checksum.

    Args:
        byte3: Data byte 3, the one-byte form (room temperature minus 10).
        byte6: Data byte 6, the half-degree form.

    Returns:
        The frame.

    """
    data: bytearray = bytearray(16)
    data[0], data[3], data[6] = 0x03, byte3, byte6
    body: bytes = bytes([0xFC, 0x62, 0x01, 0x30, 0x10]) + bytes(data)
    return body + bytes([reference_checksum(body)])


class WideVaneFlagFrameTests(unittest.TestCase):
    """`build_set_packet(wide_vane_flag=...)`: bit 0x80 in data byte 13, byte for byte as SwiCago's library sends it."""

    def test_recorded_literals_carry_the_reference_checksum(self) -> None:
        """Each recorded frame is 22 bytes and ends in the reference checksum, so a typo cannot pass unseen."""
        frames: list[str] = [
            *SWICAGO_FLAGGED_WIDE_VANE.values(),
            *SWICAGO_PLAIN_WIDE_VANE.values(),
            SWICAGO_FLAGGED_MODE_COOL_WIDE_CENTRE,
            SWICAGO_FLAGGED_ONE_BYTE_16_C_WIDE_FAR_LEFT,
        ]
        for frame in frames:
            with self.subTest(frame=frame):
                raw: bytes = bytes.fromhex(frame)
                self.assertEqual((len(raw), raw[-1]), (22, reference_checksum(raw[:-1])))

    def test_every_wide_vane_with_and_without_the_flag(self) -> None:
        """All seven positions: the flag gives the recorded flagged frame, no flag (the default) the plain one."""
        self.assertEqual(sorted(SWICAGO_FLAGGED_WIDE_VANE), sorted(SWICAGO_PLAIN_WIDE_VANE))
        for value, flagged in SWICAGO_FLAGGED_WIDE_VANE.items():
            with self.subTest(wide_vane=value):
                self.assertEqual(build_set_packet(wide_vane=value, wide_vane_flag=True).hex(), flagged)
                self.assertEqual(
                    build_set_packet(wide_vane=value, wide_vane_flag=False).hex(), SWICAGO_PLAIN_WIDE_VANE[value]
                )
                self.assertEqual(build_set_packet(wide_vane=value).hex(), SWICAGO_PLAIN_WIDE_VANE[value])

    def test_far_left_after_0x83_and_after_0x03(self) -> None:
        """Wide vane `<<`: `...810000fb` on a unit that reported `0x83`, `...0100007b` on one that reported `0x03`."""
        self.assertEqual(
            build_set_packet(wide_vane="<<", wide_vane_flag=True).hex(), "fc4101301001000100000000000000000000810000fb"
        )
        self.assertEqual(
            build_set_packet(wide_vane="<<", wide_vane_flag=False).hex(), "fc41013010010001000000000000000000000100007b"
        )

    def test_the_flag_with_other_fields(self) -> None:
        """Mode with wide vane, and a one-byte temperature with wide vane: the recorded frames, flag in data byte 13."""
        self.assertEqual(
            build_set_packet(mode="COOL", wide_vane="|", wide_vane_flag=True).hex(),
            SWICAGO_FLAGGED_MODE_COOL_WIDE_CENTRE,
        )
        self.assertEqual(
            build_set_packet(target_temp=16.0, wide_vane="<<", temp_mode=False, wide_vane_flag=True).hex(),
            SWICAGO_FLAGGED_ONE_BYTE_16_C_WIDE_FAR_LEFT,
        )

    def test_the_flag_changes_nothing_without_a_wide_vane(self) -> None:
        """Power, mode, temperature, fan and vane frames are the same with and without the flag."""
        cases: list[dict[str, Any]] = [
            {"power": "ON"},
            {"mode": "DRY"},
            {"target_temp": 22.5, "temp_mode": True},
            {"target_temp": 22.5, "temp_mode": False},
            {"fan_speed": "QUIET", "vane": "SWING"},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=repr(kwargs)):
                built: bytes = build_set_packet(wide_vane_flag=True, **kwargs)
                self.assertEqual(built, build_set_packet(**kwargs))
                self.assertEqual(built[5 + 13], 0x00)

    def test_a_bad_wide_vane_is_refused_whatever_the_flag(self) -> None:
        """Validation is unchanged: an unknown wide vane raises ValueError with the flag set too."""
        bad_values: list[Any] = ["NA", "", "|<", 3]
        for bad in bad_values:
            with self.subTest(wide_vane=bad), self.assertRaises(ValueError):
                build_set_packet(wide_vane=bad, wide_vane_flag=True)

    def test_a_flagged_settings_reply_decodes_by_its_low_nibble(self) -> None:
        """Recorded settings replies with `0x81` (`<<`) and `0x82` (`<`) in data byte 10 decode to those positions."""
        for reply, expected in (
            ("fc620130100200000103090000000081ac0000000021", "<<"),
            ("fc620130100200000103090000000082ac0000000020", "<"),
            ("fc6201301002000001030900000000810000000000cd", "<<"),
        ):
            state: ACState = ACState(wide_vane="SWING")
            with self.subTest(reply=reply):
                self.assertTrue(parse_info_response(bytes.fromhex(reply), state))
                self.assertEqual(state.wide_vane, expected)


class RoomTemperatureTests(unittest.TestCase):
    """Room temperature: data byte 6 counts whenever it is not 0x00, below 0 C under 0x80; only 0x00 falls back."""

    def test_spot_values(self) -> None:
        """Literal values at the edges, worked out by hand from (byte - 128) / 2 and 10 + data byte 3."""
        cases: list[tuple[int, int, float]] = [
            (0x0D, 0x01, -63.5),
            (0x0D, 0x02, -63.0),
            (0x0D, 0x7E, -1.0),
            (0x0D, 0x7F, -0.5),
            (0x0D, 0x80, 0.0),
            (0x0D, 0x81, 0.5),
            (0x0D, 0xAE, 23.0),
            (0x0D, 0xAF, 23.5),
            (0x0D, 0xFF, 63.5),
            (0x0D, 0x00, 23.0),
            (0x00, 0x00, 10.0),
            (0x1F, 0x00, 41.0),
        ]
        for byte3, byte6, expected in cases:
            state: ACState = ACState(room_temp=99.0)
            with self.subTest(byte3=byte3, byte6=byte6):
                self.assertTrue(parse_info_response(room_reply(byte3, byte6), state))
                self.assertEqual(state.room_temp, expected)

    def test_every_value_of_data_byte_6(self) -> None:
        """All 256 values: (byte - 128) / 2 for 0x01 to 0xFF whatever data byte 3 says; 0x00 gives 10 + data byte 3."""
        below_zero: int = 0
        for byte6 in range(256):
            for byte3 in (0x00, 0x0D, 0x20):
                state: ACState = ACState(room_temp=99.0)
                self.assertTrue(parse_info_response(room_reply(byte3, byte6), state))
                expected: float = float(10 + byte3) if byte6 == 0x00 else (byte6 - 128) / 2
                self.assertEqual(state.room_temp, expected, (hex(byte3), hex(byte6)))
            below_zero += state.room_temp < 0
        self.assertEqual(below_zero, 127, "0x01 to 0x7F are below 0 C")

    def test_the_setpoint_keeps_its_rule(self) -> None:
        """Settings data byte 11 without bit 0x80 (0x01 to 0x7F) still falls back to data byte 5: never below 10 C."""
        for byte11 in (0x01, 0x2C, 0x7E, 0x7F):
            frame: bytearray = bytearray(REAL_SETTINGS_ON_HEAT_21_5[:-1])
            frame[5 + 11] = byte11
            frame.append(reference_checksum(bytes(frame)))
            state: ACState = ACState()
            with self.subTest(byte11=hex(byte11)):
                self.assertTrue(parse_info_response(bytes(frame), state))
                self.assertEqual(state.target_temp, 21.5)


if __name__ == "__main__":
    unittest.main()
