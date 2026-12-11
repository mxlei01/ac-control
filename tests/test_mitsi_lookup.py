"""Check the byte maps of `ac_control.mitsi.mitsi_lookup` against the tables typed out from the original file.

Every expectation below was typed from `docs/references/code/MiniSplitPi/mitsi_lookup.py` (identical to MQMitsi's copy),
in the original's order and with its key types: whole set temperatures are ints and half degrees floats.

"""

from __future__ import annotations

import logging
from typing import Any

import pytest

import ac_control.mitsi
from ac_control.mitsi import mitsi_lookup
from ac_control.mitsi.mitsi_lookup import LookupDict

# Table name -> its (key, byte) pairs in the original's order.
EXPECTED: dict[str, list[tuple[str | int | float, int]]] = {
    "POWER": [("OFF", 0x00), ("ON", 0x01)],
    "TEMP": [
        (31, 0x00),
        (30, 0x01),
        (29, 0x02),
        (28, 0x03),
        (27, 0x04),
        (26, 0x05),
        (25, 0x06),
        (24, 0x07),
        (23, 0x08),
        (22, 0x09),
        (21, 0x0A),
        (20, 0x0B),
        (19, 0x0C),
        (18, 0x0D),
        (17, 0x0E),
        (16, 0x0F),
        (16.5, 0x1F),
        (17.5, 0x1E),
        (18.5, 0x1D),
        (19.5, 0x1C),
        (20.5, 0x1B),
        (21.5, 0x1A),
        (22.5, 0x19),
        (23.5, 0x18),
        (24.5, 0x17),
        (25.5, 0x16),
        (26.5, 0x15),
        (27.5, 0x14),
        (28.5, 0x13),
        (29.5, 0x12),
        (30.5, 0x11),
        (31.5, 0x10),
    ],
    "ROOM_TEMP": [
        (10, 0x00),
        (11, 0x01),
        (12, 0x02),
        (13, 0x03),
        (14, 0x04),
        (15, 0x05),
        (16, 0x06),
        (17, 0x07),
        (18, 0x08),
        (19, 0x09),
        (20, 0x0A),
        (21, 0x0B),
        (22, 0x0C),
        (23, 0x0D),
        (24, 0x0E),
        (25, 0x0F),
        (26, 0x10),
        (27, 0x11),
        (28, 0x12),
        (29, 0x13),
        (30, 0x14),
        (31, 0x15),
        (32, 0x16),
        (33, 0x17),
        (34, 0x18),
        (35, 0x19),
        (36, 0x1A),
        (37, 0x1B),
        (38, 0x1C),
        (39, 0x1D),
        (40, 0x1E),
        (41, 0x1F),
    ],
    "MODE": [("HEAT", 0x01), ("DRY", 0x02), ("COOL", 0x03), ("FAN", 0x07), ("AUTO", 0x08)],
    "VANE": [("AUTO", 0x00), ("1", 0x01), ("2", 0x02), ("3", 0x03), ("4", 0x04), ("5", 0x05), ("SWING", 0x07)],
    "DIR": [
        ("NA", 0x00),
        ("<<", 0x01),
        ("<", 0x02),
        ("|", 0x03),
        (">", 0x04),
        (">>", 0x05),
        ("<>", 0x08),
        ("SWING", 0x0C),
    ],
    "FAN": [("AUTO", 0x00), ("QUIET", 0x01), ("1", 0x02), ("2", 0x03), ("3", 0x05), ("4", 0x06)],
    "CONTROL_PACKET_VALUES": [
        ("POWER", 0x01),
        ("MODE", 0x02),
        ("TEMP", 0x04),
        ("FAN", 0x08),
        ("VANE", 0x10),
        ("DIR", 0x80),
    ],
    "CONTROL_PACKET_POSITIONS": [("POWER", 3), ("MODE", 4), ("TEMP", 5), ("FAN", 6), ("VANE", 7), ("DIR", 10)],
}

# Every (table, key, byte) of the original.
ENTRIES: list[tuple[str, str | int | float, int]] = [
    (name, key, byte) for name, pairs in EXPECTED.items() for key, byte in pairs
]


def table(name: str) -> LookupDict[str | int | float, int]:
    """Return a table of the port by name.

    Args:
        name: Such as `"POWER"`.

    Returns:
        The table.

    """
    return getattr(mitsi_lookup, name)


def test_the_module_has_exactly_the_original_tables() -> None:
    """The lookup module exports the original's nine tables and `LookupDict`, and nothing else."""
    assert sorted(mitsi_lookup.__all__) == sorted([*EXPECTED, "LookupDict"])
    assert [name for name, value in vars(mitsi_lookup).items() if isinstance(value, LookupDict)] == [
        "POWER",
        "TEMP",
        "ROOM_TEMP",
        "MODE",
        "VANE",
        "DIR",
        "FAN",
        "CONTROL_PACKET_VALUES",
        "CONTROL_PACKET_POSITIONS",
    ]


@pytest.mark.parametrize("name", list(EXPECTED))
def test_table_holds_the_original_pairs_in_order_with_their_key_types(name: str) -> None:
    """Each table has the original's keys, bytes, order, key types and name.

    Args:
        name: The table.

    """
    pairs: list[tuple[str | int | float, int]] = EXPECTED[name]
    assert list(table(name).items()) == pairs
    assert [type(key) for key in table(name)] == [type(key) for key, _ in pairs]
    assert table(name).name == name
    assert isinstance(table(name), dict)


def test_temp_keys_are_ints_for_whole_degrees_and_floats_for_half_degrees() -> None:
    """A decoded whole degree is the int 22, not 22.0, so `to_dict()` and JSON show `22` as the original does."""
    assert [key for key in mitsi_lookup.TEMP if isinstance(key, int)] == list(range(31, 15, -1))
    assert [key for key in mitsi_lookup.TEMP if isinstance(key, float)] == [16.5 + step for step in range(16)]
    assert type(mitsi_lookup.TEMP.lookup(0x09)) is int
    assert type(mitsi_lookup.TEMP.lookup(0x19)) is float


@pytest.mark.parametrize(("name", "key", "byte"), ENTRIES)
def test_indexing_gives_the_byte(name: str, key: str | int | float, byte: int) -> None:
    """Name to byte, for every entry of every table.

    Args:
        name: The table.
        key: The name.
        byte: The original's byte for it.

    """
    assert table(name)[key] == byte


@pytest.mark.parametrize(("name", "key", "byte"), ENTRIES)
def test_lookup_gives_the_name_back(name: str, key: str | int | float, byte: int) -> None:
    """Byte to name, for every entry of every table, with the key's own type.

    Args:
        name: The table.
        key: The original's name for the byte.
        byte: The byte.

    """
    found: str | int | float | None = table(name).lookup(byte)
    assert found == key
    assert type(found) is type(key)


@pytest.mark.parametrize("name", list(EXPECTED))
def test_every_byte_value_looks_up_to_its_name_or_none(name: str, caplog: pytest.LogCaptureFixture) -> None:
    """All 256 byte values: the original's name where it has one, otherwise None with one error logged per miss.

    Args:
        name: The table.
        caplog: Captures the misses.

    """
    names: dict[int, str | int | float] = {byte: key for key, byte in EXPECTED[name]}
    caplog.set_level(logging.ERROR, logger="ac_control.mitsi.mitsi_lookup")
    found: list[str | int | float | None] = [table(name).lookup(byte) for byte in range(256)]
    assert found == [names.get(byte) for byte in range(256)]
    assert [record.getMessage() for record in caplog.records] == [
        f"Failed to lookup {byte} from {name}" for byte in range(256) if byte not in names
    ]


def test_indexing_an_unknown_name_raises_key_error() -> None:
    """Names are exact: lower case, numbers for names, and temperatures outside the table are not found."""
    misses: list[tuple[str, Any]] = [
        ("POWER", "on"),
        ("FAN", 1),
        ("MODE", None),
        ("TEMP", 15),
        ("TEMP", 32.0),
        ("DIR", ""),
    ]
    for name, key in misses:
        with pytest.raises(KeyError):
            table(name)[key]


def test_a_float_whole_degree_finds_the_int_key() -> None:
    """`diff()` indexes TEMP with `float(...)`: 22.0 finds the key 22 because equal numbers hash alike."""
    assert mitsi_lookup.TEMP[22.0] == 0x09
    assert mitsi_lookup.TEMP[float("31")] == 0x00


def test_lookup_miss_logs_the_originals_message(caplog: pytest.LogCaptureFixture) -> None:
    """A miss logs `Failed to lookup <value> from <table>` at ERROR on the lookup module's logger, and gives None.

    Args:
        caplog: Captures the log.

    """
    with caplog.at_level(logging.ERROR, logger="ac_control.mitsi.mitsi_lookup"):
        assert mitsi_lookup.MODE.lookup(0x09) is None
    assert [(record.name, record.levelno, record.getMessage()) for record in caplog.records] == [
        ("ac_control.mitsi.mitsi_lookup", logging.ERROR, "Failed to lookup 9 from MODE")
    ]


def test_lookup_compares_by_equality_and_catches_any_error(caplog: pytest.LogCaptureFixture) -> None:
    """`lookup` finds a byte by `==` (so `True` and `1.0` find 0x01) and turns any error into a logged miss.

    Args:
        caplog: Captures the log.

    """

    class Unequal:
        """A value whose comparison fails."""

        def __eq__(self, other: object) -> bool:
            """Fail.

            Args:
                other: Anything.

            Raises:
                RuntimeError: Always.

            """
            raise RuntimeError("cannot compare")

        __hash__ = object.__hash__

    assert mitsi_lookup.POWER.lookup(True) == "ON"
    assert mitsi_lookup.POWER.lookup(1.0) == "ON"
    assert mitsi_lookup.POWER.lookup("1") is None
    with caplog.at_level(logging.ERROR, logger="ac_control.mitsi.mitsi_lookup"):
        assert mitsi_lookup.POWER.lookup(Unequal()) is None
    assert caplog.records[-1].getMessage().startswith("Failed to lookup <")
    assert caplog.records[-1].getMessage().endswith(" from POWER")


def test_lookup_gives_the_first_of_two_names_with_one_byte() -> None:
    """With two names on one byte the first in table order wins (no table of the original has such a pair)."""
    shared: LookupDict[str, int] = LookupDict({"A": 1, "B": 1, "C": 2}, "SHARED")
    assert shared.lookup(1) == "A"
    assert shared.lookup(2) == "C"


def test_a_new_lookup_dict_is_named_unknown_by_default() -> None:
    """The name defaults to `unknown`, and the table compares equal to a plain dict with the same items."""
    plain: LookupDict[str, int] = LookupDict({"X": 7})
    assert plain.name == "unknown"
    assert plain == {"X": 7}
    assert plain.lookup(8) is None


def test_a_subclass_recurses_as_in_the_original() -> None:
    """Kept defect: `super(self.__class__, self)` in `__init__` calls itself again in a subclass until Python stops it.

    No table is a subclass, so the library never meets it; the port keeps the call rather than changing what a
    subclass does.
    """

    class Named(LookupDict[str, int]):
        """A subclass, as nothing in either library makes."""

    with pytest.raises(RecursionError):
        Named({"A": 1}, "NAMED")


def test_the_package_exports_the_same_table_objects() -> None:
    """`ac_control.mitsi` re-exports the lookup module's tables themselves, not copies."""
    for name in EXPECTED:
        assert getattr(ac_control.mitsi, name) is table(name)
    assert ac_control.mitsi.LookupDict is LookupDict
