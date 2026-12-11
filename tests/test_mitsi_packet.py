"""Check `ac_control.mitsi.Packet`: building, the checksum, the frame properties, equality and the string form.

Literal frames come from MQMitsi's README (logged against a real unit) and from what the saved `mitsi.py` wrote
(`tests/pi_standalone/test_cn105_minisplitpi_frames.py`); other checksums come from `reference_checksum`.

"""

from __future__ import annotations

import types

import pytest

from ac_control.mitsi import HEADER_LEN, Packet
from tests.mitsi_support import make_frame, reference_checksum

# HeatPump.start_packet, as mitsi.py writes it (and SwiCago's CONNECT).
CONNECT: bytes = bytes.fromhex("fc5a013002ca01a8")
# HeatPump.info_packets, as mitsi.py writes them.
INFO_02: bytes = bytes.fromhex("fc42013010" + "02" + "00" * 15 + "7b")
INFO_03: bytes = bytes.fromhex("fc42013010" + "03" + "00" * 15 + "7a")
# MQMitsi README.md, mqmitsi talking to a real unit: "Sending packet: 0x41 : 01,04,00,00,00,0d,00,...,00 : 0x6c".
README_SENT_18_C: bytes = bytes.fromhex("fc41013010" + "0104000000" + "0d" + "00" * 10 + "6c")
# MQMitsi README.md: "HP Packet: 0x62 : 02,00,00,01,03,0b,00,00,00,00,03,a8,00,00,00,00 : 0xa1".
README_SETTINGS: bytes = bytes.fromhex("fc62013010" + "02000001030b0000000003a800000000" + "a1")


def received(frame: bytes) -> Packet:
    """Return a packet as `HeatPump.loop()` leaves it after receiving `frame` byte by byte.

    Args:
        frame: The frame.

    Returns:
        The packet, with `data_len` taken from header byte 4.

    """
    packet: Packet = Packet()
    packet.bytes = list(frame)
    packet.data_len = frame[4]
    return packet


@pytest.mark.parametrize(
    ("packet_type", "data", "frame"),
    [
        (0x5A, [0xCA, 0x01], CONNECT),
        (0x42, [0x02] + [0x00] * 0x0F, INFO_02),
        (0x42, [0x03] + [0x00] * 0x0F, INFO_03),
        (0x41, [0x01, 0x04, 0x00, 0x00, 0x00, 0x0D] + [0x00] * 10, README_SENT_18_C),
        (0x62, list(README_SETTINGS[5:-1]), README_SETTINGS),
    ],
    ids=["connect", "info 0x02", "info 0x03", "README set 18 C", "README settings reply"],
)
def test_build_makes_the_literal_frames(packet_type: int, data: list[int], frame: bytes) -> None:
    """`build` lays out start byte, type, `0x01 0x30`, length, data and checksum exactly as the literal frames.

    Args:
        packet_type: The type byte.
        data: The data bytes.
        frame: The literal frame.

    """
    packet: Packet = Packet.build(packet_type, data)
    assert packet.bytes == list(frame)
    assert packet.type == packet_type
    assert packet.data == data
    assert packet.checksum == frame[-1]


def test_build_with_no_data() -> None:
    """No data: six bytes, length 0, and the checksum of the five header bytes."""
    packet: Packet = Packet.build(0x7A, [])
    assert packet.bytes == [0xFC, 0x7A, 0x01, 0x30, 0x00, reference_checksum([0xFC, 0x7A, 0x01, 0x30, 0x00])]
    assert packet.bytes[-1] == 0x55
    assert packet.data == []


def test_build_takes_any_sequence_of_ints() -> None:
    """Data given as `bytes` builds the same frame as a list."""
    assert Packet.build(0x5A, b"\xca\x01").bytes == list(CONNECT)


def test_build_leaves_data_len_unset_so_a_built_packet_is_never_complete() -> None:
    """Kept as in the original: `build` does not set `data_len`, so a built packet is neither complete nor valid.

    Nothing in the library asks a built packet either question.
    """
    packet: Packet = Packet.build(0x42, [0x02] + [0x00] * 0x0F)
    assert packet.data_len is None
    assert packet.complete is False
    assert packet.valid is False
    packet.data_len = 0x10
    assert packet.complete is True
    assert packet.valid is True


def test_build_copies_the_class_header() -> None:
    """Changing a built packet's bytes leaves `EXTRA_HEADER` and later packets alone."""
    first: Packet = Packet.build(0x5A, [0xCA, 0x01])
    first.bytes[2] = 0x99
    assert Packet.EXTRA_HEADER == [0x01, 0x30]
    assert Packet.build(0x5A, [0xCA, 0x01]).bytes == list(CONNECT)


def test_class_constants() -> None:
    """The start byte, the two extra header bytes and the five-byte header of the original."""
    assert Packet.START_BYTE == 0xFC
    assert Packet.EXTRA_HEADER == [0x01, 0x30]
    assert HEADER_LEN == 5


@pytest.mark.parametrize(
    ("data", "checksum", "original"),
    [
        ([0x01, 0x7E] + [0x00] * 14, 0xFF, -1),
        ([0x01, 0x7F] + [0x00] * 14, 0xFE, -2),
        ([0x01, 0x80] + [0x00] * 14, 0xFD, -3),
    ],
    ids=["sum ends 0xFD", "sum ends 0xFE", "sum ends 0xFF"],
)
def test_correction_checksum_is_one_byte(data: list[int], checksum: int, original: int) -> None:
    """Correction 1: where the byte sum ends in 0xFD to 0xFF the port writes 0xFF to 0xFD; the original -1 to -3.

    The header `fc 41 01 30 10` sums to 0x17E, so data summing to 0x7F, 0x80 and 0x81 make the three sums. The last
    is the original's `diff()` for a wide-vane change to "NA" alone, which it cannot send
    (`test_mitsi_vs_original.py` runs the original on all three).

    Args:
        data: The data bytes.
        checksum: The one-byte checksum (SwiCago's formula, checked below).
        original: What the original appends: `0xFC - (sum & 0xFF)`.

    """
    packet: Packet = Packet.build(0x41, data)
    assert packet.bytes[-1] == checksum
    assert checksum == reference_checksum(packet.bytes[:-1])
    assert original == 0xFC - (sum(packet.bytes[:-1]) & 0xFF)
    assert original & 0xFF == checksum
    bytearray(packet.bytes)  # the frame can be sent
    with pytest.raises(ValueError, match="byte must be in range"):
        bytearray([*packet.bytes[:-1], original])


def test_correction_checksum_property_accepts_frames_ending_0xfd_to_0xff() -> None:
    """Correction 1 on receipt: a reply whose checksum is 0xFD, 0xFE or 0xFF is valid; the original never matches it.

    The status replies are the synthetic ones of `tests/pi_standalone/test_cn105_minisplitpi_frames.py`.
    """
    status_fd: bytes = bytes.fromhex("fc62013010" + "0600005901" + "00" * 11 + "fd")
    for frame in (status_fd, make_frame(0x41, [0x01, 0x7E] + [0x00] * 14), make_frame(0x41, [0x01, 0x7F] + [0] * 14)):
        packet: Packet = received(frame)
        assert frame[-1] in (0xFD, 0xFE, 0xFF)
        assert packet.checksum == frame[-1]
        assert packet.valid


def test_checksum_covers_every_byte_but_the_last() -> None:
    """The checksum property ignores the byte in the checksum's place, whatever it holds."""
    packet: Packet = received(README_SETTINGS)
    assert packet.checksum == 0xA1
    packet.bytes[-1] = 0x00
    assert packet.checksum == 0xA1
    packet.bytes[6] += 1
    assert packet.checksum == 0xA0


@pytest.mark.parametrize("cut", range(len(README_SETTINGS)))
def test_complete_only_at_the_announced_length(cut: int) -> None:
    """Short of the length header byte 4 announces, a frame is not complete; the length known or not.

    Args:
        cut: How many bytes have arrived.

    """
    packet: Packet = Packet()
    packet.bytes = list(README_SETTINGS[:cut])
    packet.data_len = 0x10 if cut >= HEADER_LEN else None
    assert packet.complete is False
    assert packet.valid is False


def test_complete_and_valid() -> None:
    """Complete at exactly header + data + checksum; one byte more is not complete; a wrong checksum is not valid."""
    packet: Packet = received(README_SETTINGS)
    assert packet.complete is True
    assert packet.valid is True
    packet.bytes.append(0x00)
    assert packet.complete is False
    assert packet.valid is False
    wrong: Packet = received(README_SETTINGS[:-1] + b"\xa2")
    assert wrong.complete is True
    assert wrong.valid is False


def test_type_and_data() -> None:
    """`type` is header byte 1 and `data` the bytes between the header and the checksum."""
    packet: Packet = received(README_SETTINGS)
    assert packet.type == 0x62
    assert packet.data == list(bytes.fromhex("02000001030b0000000003a800000000"))
    assert Packet().data == []


def test_equality_compares_bytes_only() -> None:
    """Packets are equal when their bytes are, whatever `data_len` holds; anything with equal `bytes` is equal too."""
    built: Packet = Packet.build(0x62, list(README_SETTINGS[5:-1]))
    got: Packet = received(README_SETTINGS)
    assert built == got
    assert built.data_len != got.data_len
    assert not built != got
    assert built != Packet.build(0x42, [0x02] + [0x00] * 0x0F)
    assert got == types.SimpleNamespace(bytes=list(README_SETTINGS))
    assert Packet() == Packet()
    wrong_checksum: Packet = received(README_SETTINGS[:-1] + b"\xa2")
    assert got != wrong_checksum
    assert got != received(README_SETTINGS[:-1])


def test_equality_with_something_without_bytes_raises_as_in_the_original() -> None:
    """Kept as in the original: comparing with an object that has no `bytes` attribute raises `AttributeError`."""
    with pytest.raises(AttributeError):
        _ = Packet() == None  # noqa: E711 - the comparison itself is what is tested.
    with pytest.raises(AttributeError):
        _ = Packet() == 0


def test_a_packet_has_no_hash() -> None:
    """As in the original, where defining `__eq__` removes the hash, a packet cannot be a dict key or set member."""
    with pytest.raises(TypeError, match="unhashable"):
        hash(Packet())


def test_string_form() -> None:
    """`str()` gives the bytes as comma-separated `0x..` with two lower-case hex digits."""
    assert str(Packet.build(0x5A, [0xCA, 0x01])) == "0xfc,0x5a,0x01,0x30,0x02,0xca,0x01,0xa8"
    assert str(Packet()) == ""
    odd: Packet = Packet()
    odd.bytes = [0x0A, -3, 0x100]
    assert str(odd) == "0x0a,0x-3,0x100"
