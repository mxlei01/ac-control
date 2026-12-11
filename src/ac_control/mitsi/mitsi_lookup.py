"""Byte maps of the CN105 protocol, ported from Hadley Rich's `mitsi_lookup.py`.

Each table maps a value as the library names it (`"ON"`, `"COOL"`, `22.5`, `"SWING"`) to the byte the indoor unit
uses for it. Indexing a table (`POWER["ON"]`) gives the byte and raises `KeyError` for a name it does not hold;
`LookupDict.lookup` goes the other way, from a byte to its name, and gives None (logged as an error) for a byte it does
not hold. The tables, their keys, their bytes and their order are those of the original file.

"""

from __future__ import annotations

import logging
from collections.abc import Hashable, Mapping

log: logging.Logger = logging.getLogger(__name__)


class LookupDict[K: Hashable, V](dict[K, V]):
    """A dict from names to protocol bytes that can also look a name up by its byte.

    Attributes:
        name: The table's name, used in the error logged by `lookup`.

    """

    def __init__(self, d: Mapping[K, V], name: str = "unknown") -> None:
        """Fill the table and name it.

        `super(self.__class__, self)` is the original's call, kept as it is: it names the instance's class, so in a
        subclass of `LookupDict` it calls this method again and recurses until Python stops it. Neither the original
        nor this package subclasses `LookupDict`.

        Args:
            d: Name to byte.
            name: The table's name for error messages.

        """
        super(self.__class__, self).__init__(d)
        self.name: str = name

    def lookup(self, value: object) -> K | None:
        """Return the first name, in table order, whose byte equals `value`.

        Args:
            value: A byte as the unit sent it.

        Returns:
            The name, or None when no name has that byte; the miss is logged as an error, as in the original.

        """
        try:
            return [k for k, v in self.items() if v == value][0]
        except Exception:
            # The original catches every exception here, not only the IndexError of a miss.
            log.error("Failed to lookup %s from %s", value, self.name)
            return None


POWER: LookupDict[str, int] = LookupDict({"OFF": 0x00, "ON": 0x01}, "POWER")

# Set temperature in degrees Celsius: the whole degrees 31 to 16 count up from 0x00, and the half degrees above them
# repeat that with 0x10 added. Whole degrees are int keys and half degrees float keys, so a decoded 22 is the int 22.
TEMP: LookupDict[float, int] = LookupDict(
    {
        31: 0x00,
        30: 0x01,
        29: 0x02,
        28: 0x03,
        27: 0x04,
        26: 0x05,
        25: 0x06,
        24: 0x07,
        23: 0x08,
        22: 0x09,
        21: 0x0A,
        20: 0x0B,
        19: 0x0C,
        18: 0x0D,
        17: 0x0E,
        16: 0x0F,
        16.5: 0x1F,
        17.5: 0x1E,
        18.5: 0x1D,
        19.5: 0x1C,
        20.5: 0x1B,
        21.5: 0x1A,
        22.5: 0x19,
        23.5: 0x18,
        24.5: 0x17,
        25.5: 0x16,
        26.5: 0x15,
        27.5: 0x14,
        28.5: 0x13,
        29.5: 0x12,
        30.5: 0x11,
        31.5: 0x10,
    },
    "TEMP",
)

# Room temperature in whole degrees Celsius, 10 to 41, as data byte 3 of a room-temperature reply.
ROOM_TEMP: LookupDict[int, int] = LookupDict(
    {
        10: 0x00,
        11: 0x01,
        12: 0x02,
        13: 0x03,
        14: 0x04,
        15: 0x05,
        16: 0x06,
        17: 0x07,
        18: 0x08,
        19: 0x09,
        20: 0x0A,
        21: 0x0B,
        22: 0x0C,
        23: 0x0D,
        24: 0x0E,
        25: 0x0F,
        26: 0x10,
        27: 0x11,
        28: 0x12,
        29: 0x13,
        30: 0x14,
        31: 0x15,
        32: 0x16,
        33: 0x17,
        34: 0x18,
        35: 0x19,
        36: 0x1A,
        37: 0x1B,
        38: 0x1C,
        39: 0x1D,
        40: 0x1E,
        41: 0x1F,
    },
    "ROOM_TEMP",
)

MODE: LookupDict[str, int] = LookupDict({"HEAT": 0x01, "DRY": 0x02, "COOL": 0x03, "FAN": 0x07, "AUTO": 0x08}, "MODE")

# Vertical vane.
VANE: LookupDict[str, int] = LookupDict(
    {
        "AUTO": 0x00,
        "1": 0x01,
        "2": 0x02,
        "3": 0x03,
        "4": 0x04,
        "5": 0x05,
        "SWING": 0x07,
    },
    "VANE",
)

# Wide (horizontal) vane; "NA" is the 0x00 of a unit that does not report it.
DIR: LookupDict[str, int] = LookupDict(
    {
        "NA": 0x00,
        "<<": 0x01,
        "<": 0x02,
        "|": 0x03,
        ">": 0x04,
        ">>": 0x05,
        "<>": 0x08,
        "SWING": 0x0C,
    },
    "DIR",
)

FAN: LookupDict[str, int] = LookupDict({"AUTO": 0x00, "QUIET": 0x01, "1": 0x02, "2": 0x03, "3": 0x05, "4": 0x06}, "FAN")

# The flag each setting adds to data byte 1 of a set packet (0x41) when it is sent.
CONTROL_PACKET_VALUES: LookupDict[str, int] = LookupDict(
    {"POWER": 0x01, "MODE": 0x02, "TEMP": 0x04, "FAN": 0x08, "VANE": 0x10, "DIR": 0x80},
    "CONTROL_PACKET_VALUES",
)

# The data byte that carries each setting, in a set packet (0x41) and in a settings reply (0x62, data byte 0 = 0x02).
CONTROL_PACKET_POSITIONS: LookupDict[str, int] = LookupDict(
    {"POWER": 3, "MODE": 4, "TEMP": 5, "FAN": 6, "VANE": 7, "DIR": 10},
    "CONTROL_PACKET_POSITIONS",
)

__all__: list[str] = [
    "CONTROL_PACKET_POSITIONS",
    "CONTROL_PACKET_VALUES",
    "DIR",
    "FAN",
    "MODE",
    "POWER",
    "ROOM_TEMP",
    "TEMP",
    "VANE",
    "LookupDict",
]
