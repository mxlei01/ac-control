"""The mini-split signal library MiniSplitPi uses, Hadley Rich's `mitsi.py` and `mitsi_lookup.py`, as a package.

`mitsi_lookup` holds the byte maps (`POWER`, `MODE`, `TEMP`, `ROOM_TEMP`, `FAN`, `VANE`, `DIR` and the set packet's
flags and positions) and `mitsi` the frames (`Packet`) and the unit's state (`HeatPump`). The public names are those
of the original files, and so are the bytes sent and the values decoded, apart from the two corrections below.

Provenance:
    Ported from `mitsi.py` and `mitsi_lookup.py` of hadleyrich/MQMitsi (https://github.com/hadleyrich/MQMitsi),
    commit 8fa7017ea50d6539fb9d786842e2958addb217d0 of 2020-01-06, with the one change hobbez/MiniSplitPi
    (https://github.com/hobbez/MiniSplitPi, commit 19fd532c592ff33cd992d9864b60dcc927978fa1 of 2021-01-11) made
    for Python 3: the bytes read from the port are integers. Both copies are saved unmodified under
    `docs/references/code/` of the ac-control repository, whose README records these commits; the tests load
    MiniSplitPi's copy as the oracle this port is compared with. Copyright 2015-2019 Hadley Rich, BSD two-clause
    licence: see the `LICENSE` file in this package.

Corrections (each has a test showing what the original does and what this port does):
    1. The checksum is reduced to one byte. The original computes `0xFC - (sum & 0xFF)` without a final `& 0xFF`,
       which is -1, -2 or -3 when the byte sum ends in `0xFD`, `0xFE` or `0xFF`: `Packet.build` then makes a frame
       that cannot be sent (`bytearray()` raises `ValueError`; a wide-vane change to `"NA"` alone is one), and
       `Packet.checksum` never matches such a frame from the unit, so it is dropped as invalid.
    2. A `0xFC` byte inside a frame no longer restarts the frame. The original starts a new frame at every `0xFC`,
       so a reply whose data or checksum holds `0xFC` is lost. A frame now runs from its start byte to the length
       its header gives, and a `0xFC` starts a new frame only outside that span: between frames, or after a frame
       whose decoding raised (where the original also starts afresh). The cost: the header's length byte is
       trusted. A frame cut short, a stray `0xFC` between frames (read as the start of a frame whose type is the
       next reply's `0xFC` and whose length is that reply's `0x30`, 48 bytes) or a corrupted length byte (up to
       `0xFF`, a frame of 261 bytes) swallows the frames that follow until that length is reached: from the
       rest of one reply up to about twelve 22-byte replies. When replies are already waiting unread in the
       port's buffer, the swallowed span can end inside a reply: every later 22-byte read then starts inside a
       reply and ends at its first byte ("No packet!"), so the port decodes nothing more until the buffer runs
       dry (the "all at once" case of the test of this cost in `tests/test_mitsi_vs_original.py` loses all 32
       replies). The original loses only the damaged frame.

Changed without changing what the library does:
    - Python 3.14 with type annotations and docstrings. pyserial is imported only when `open_serial` opens a port,
      and `HeatPump` takes the port opener, the clock and the sleep as keywords (`serial_factory`, `clock`,
      `sleep`), so it can run without hardware or waiting. By default they are `open_serial` and `time.time()`
      and `time.sleep()` looked up at each call, as in the original, so patching `time.time` or `time.sleep`
      reaches them too.
    - Log messages are formatted by `logging` (same text and levels), under the loggers `ac_control.mitsi.mitsi`
      and `ac_control.mitsi.mitsi_lookup` instead of `mitsi` and `mitsi_lookup` (`__main__` when the original
      runs as a script), so a logging configuration written for the original's names must be renamed. The
      tables a settings reply is decoded with are named in `SETTINGS_TABLES` instead of being looked up in
      `globals()`, and the `except KeyError` around that lookup, which nothing can trigger, is left out.
    - The script mode is `main()`, run as `python -m ac_control.mitsi <serial port>`.
    - Small rewrites with the same result: `Packet.__hash__ = None` is written out (defining `__eq__` removes the
      hash anyway), `Packet.__eq__` reads `other.bytes` through `getattr` (the same `AttributeError` without one),
      a wanted setting of None is refused with the same `KeyError(None)` the table lookup gives, and `if packet:`
      on a packet, which is always true, is `if packet is not None:`.
    - Two differences no caller should meet: `str()` of a packet holding a byte that is not an integer raises
      `ValueError` (an f-string) where the original raises `TypeError` (a `%` format), and `LookupDict` is a
      generic class, so `typing.Generic` is among its bases.

Kept as the original has them, and pinned by tests:
    - A byte that arrives between frames and is not `0xFC` ends `loop()` at once: the rest of that read is
      discarded and nothing is sent in that call.
    - A frame shorter than its decoding needs (a valid frame with no data, a settings reply with fewer than 11 data
      bytes, a room-temperature reply with fewer than 4) raises `IndexError` out of `loop()`.
    - A wanted value that is not in its table raises `KeyError` (or `ValueError` for a temperature that is not a
      number) out of every `loop()` that is due to send, until the wanted state is cleared by hand.
    - `HeatPump(room_temp=...)` is ignored, `from_dict` skips false values, `Packet.build` leaves `data_len` None
      (so a built packet is never `complete` or `valid`), and `LookupDict` cannot be subclassed.
    - Frames are decoded by data byte 0 whatever their type, the header bytes `0x01 0x30` are not checked, the
      `0x7A` connect reply is never waited for, and a set packet is sent again by every `loop()` more than a second
      after the last send until the unit reports every wanted value.

"""

from ac_control.mitsi.mitsi import (
    HEADER_LEN,
    SETTINGS_TABLES,
    HeatPump,
    Packet,
    SerialFactory,
    SerialPort,
    main,
    open_serial,
)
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

__all__: list[str] = [
    "CONTROL_PACKET_POSITIONS",
    "CONTROL_PACKET_VALUES",
    "DIR",
    "FAN",
    "HEADER_LEN",
    "MODE",
    "POWER",
    "ROOM_TEMP",
    "SETTINGS_TABLES",
    "TEMP",
    "VANE",
    "HeatPump",
    "LookupDict",
    "Packet",
    "SerialFactory",
    "SerialPort",
    "main",
    "open_serial",
]
