# Saved reference code: the MiniSplitPi signal library

This folder keeps unchanged copies of the software that MiniSplitPi, the build this controller
follows, uses to talk to the Mitsubishi indoor unit over CN105: MiniSplitPi itself and Hadley Rich's
`mitsi.py` and `mitsi_lookup.py`, the "mini split signal library" it is built on. They are kept so the
project still has them if the upstream repositories change or disappear.

The copies are the unmodified reference. The tests load `MiniSplitPi/mitsi.py` and
`MiniSplitPi/mitsi_lookup.py` by file path and run them as an oracle (below); nothing else in this
project imports or runs them, and nothing lints, formats, type-checks or ships them: Ruff and Bandit
exclude this folder in `pyproject.toml`, ty checks only `src/`, `tests/` and `deploy/tests/`, pytest
collects only `tests/` and `deploy/tests/`, and the wheel and source archive that `uv build` makes
contain only the `ac_control` package and the project metadata. Do not edit the files here; to follow
upstream, save the newer commit and update this page.

## How our own code relates to it

Three pieces of code speak this protocol, and the tests tie them together:

- **The saved copies** in this folder are the reference, kept as their authors left them.
- **`src/ac_control/mitsi/`** is the maintained port of `mitsi.py` and `mitsi_lookup.py`, the package
  `ac_control.mitsi`. It has the original's public names (`HeatPump`, `Packet`, the lookup tables
  with their two-way lookup) and sends the same bytes and decodes the same values, on Python 3.14
  with type annotations; pyserial is imported only when a port is opened, and the port opener, the
  clock and the sleep can be passed in, so it runs without hardware. It corrects two defects of the
  original, the first two points under "Points noticed in the saved code" below, and keeps every
  other behaviour, the other points included. Its package docstring names the source commits and
  every change, and its `LICENSE` file carries the BSD notice into the wheel.
- **The Pi agent's module**, `src/ac_control/rpi_agent/cn105.py`, is the controller's protocol code
  and stays separate: it must run on the Pi's Python 3.11 with the standard library. It is this
  project's own implementation, first drafted without a reference at hand, then corrected against
  and checked with SwiCago/HeatPump, the mUART group's protocol documentation, MitsubishiCN105ESPHome's
  recorded frames and `mitsi.py`. No source text from any of them is copied into it; where it
  implements the same rule (the i-see subtraction, the half-degree formulas, the wide-vane flag) it
  states that rule in its own code. Since 2026-12-04 it is also compared with SwiCago's library by
  running that library (the last section below).

The tests check each against the others:

- `tests/test_mitsi_vs_original.py` runs the port and the saved original side by side, with a
  stand-in `serial` module and a fake clock (`tests/mitsi_support.py`): the tables, every set packet
  for every combination of the six settings, a corpus of over 5,000 reply frames (the real captures
  and generated frames over every table value and every byte value) and scripted and random sessions
  must give the same bytes, values, writes and log lines, except where one of the two corrections
  applies, which each test names. The clock moves on every reading and every write, so the number
  and order of clock readings are compared too. The same file also loads the saved `mitsi.py` with
  the two corrections typed into its source as text and compares the port with it in random
  sessions where everything is allowed: noise of any byte value, stray `0xFC` bytes, frames cut
  short and corrupted length bytes.
- `tests/test_mitsi_vs_agent.py` compares the port with the agent's module: the connect frame, the
  two info requests the reference sends, and the set packets for power, mode, temperature, fan and
  vertical vane over every value and every combination are byte for byte the same, and the settings
  and room-temperature replies decode to the same values. Each place where the agent's module
  deliberately differs is asserted there as a difference, with its reason.
- `tests/pi_standalone/test_cn105_minisplitpi_frames.py` pins the agent's module to literal frames
  that the saved `MiniSplitPi/mitsi.py` produced. It runs on the Pi's Python, standard library only,
  so it does not load the original itself.

The agent's module sends the same connect and info-request frames as `mitsi.py`, and the same
set-packet bytes for power, mode, temperature (the one-byte encoding, half degrees included), fan
and vertical vane. Where `mitsi.py` and SwiCago disagree (the wide-vane command and its `0x80`
flag, the 0.5 °C temperature bytes, room temperatures below 0 °C among them, i-see modes, checksum
masking, the `0x06` compressor-status request and framing), the agent's module follows SwiCago, and the tests
above state each difference; on checksum masking and framing the port's corrections now agree with
it. On the wide vane in a settings reply, like SwiCago, ours reads the byte by its low four bits
and, when its high nibble is `0x8`, sets bit `0x80` in its next wide-vane command; `mitsi.py` cannot
decode such a byte. A byte of `0x00` ours reports as not reported, as `mitsi.py` reports "NA";
SwiCago reads it as `<<`, the first entry of its table. Its timing follows both: at least 1 s
between the starts of two packets sent to the unit (both), 2 s after opening the port before the
first one (SwiCago), and the settings asked for 1 s after it sent a command, as `mitsi.py` does
(SwiCago waits 2 s). If that read gets no answer or does not yet show the command, it asks once more,
paced the same way.

### Where the agent's module follows neither

- **After a command.** `mitsi.py`, and SwiCago with its automatic updates on, send a command again,
  at least 1 s apart, until the unit reports the wanted state; SwiCago without them never checks.
  Ours sends it once, reads the settings back (two reads at most) and, if they do not show the
  command, reports it as applied but not confirmed (HTTP 202), never as the new state.
- **Before the first settings reply.** Ours sends no command until it has decoded one settings
  reply: it asks for one first and sends nothing without it (HTTP 503), so a set temperature goes out
  only in the form the unit showed, the 0.5 °C form (data byte 14) or the one-byte form (data byte
  5). Run before any settings reply, SwiCago sends the one-byte form at once (recorded on
  2026-12-04); `mitsi.py` always sends the one-byte form.
- **Response code `0xFF`.** Ours reads the settings back after a `0x61` whose first data byte is
  `0xFF`, as after any answer, and reports an error (HTTP 502) only when the read-back does not show
  the command; when it does, the command counts as applied and the code is logged as a warning. One
  protocol document calls that code an error; neither reference looks at that byte.
- **A reading the unit does not answer.** When a refresh's room-temperature (`0x03`) or
  compressor-status (`0x06`) request gets no valid reply, ours keeps the link up, keeps that reading's
  last value and names it in `state.unanswered`; only the settings request (`0x02`) decides the link.
  That list names each reading whose value is not the unit's answer to the latest request for it,
  both from start-up until the unit answers them, so a starting value is never passed off as an
  answer. SwiCago stops
  asking until it reconnects, and `mitsi.py` keeps no link state.
- **The set temperature's range.** Ours limits it to 16 to 31 °C in 0.5 °C steps, so 31.5 °C is sent
  as 31 °C. `mitsi.py` accepts 31.5 °C; SwiCago takes whole degrees from 16 to 31 °C in its one-byte
  mode and 10 to 31 °C in its 0.5 °C mode.

Replies that no capture shows a unit sending, where `mitsi.py` has an answer and ours gives another
(each asserted in `tests/test_mitsi_vs_agent.py`):

- **Mode byte `0x10`.** Ours takes the i-see bit off every mode byte above `0x08`, so `0x10` reads as
  AUTO; `mitsi.py` gives None. No other mode byte from `0x10` up decodes in either.
- **Wide-vane bytes with a high nibble of 1 to 7 or 9 to F.** Ours reads any wide-vane byte by its low
  four bits, so 98 such bytes (`0x13` among them, read as "|") decode; `mitsi.py` gives None.
- **Room temperature below 0 °C.** Ours takes data byte 6 of a room-temperature reply whenever it is
  not `0x00`, so `0x01` to `0x7F` read as −63.5 to −0.5 °C, as SwiCago reads them; `mitsi.py` reads
  only data byte 3.
- **Short replies.** A settings reply with 11 data bytes, or a room-temperature reply with 4 to 6,
  is decoded by `mitsi.py` and rejected by ours, which wants data byte 11 and data byte 6. In a
  refresh, such a room-temperature reply counts as a reading the unit did not answer, and the link
  stays up.
- **Settings data in another frame.** `mitsi.py` decodes settings data in a `0x61` or `0x7A` frame, or
  with header bytes other than `0x01 0x30`; ours decodes only a `0x62` reply.

Whether ours should narrow the first two rules (to mode bytes `0x09` to `0x0F`, and to wide-vane
bytes with a high nibble of 0 or 8) is left open: no real unit has been seen to send any of these
bytes.

The wiring reference lists these among the points only a real unit can settle:
[What only a real unit can settle](../../hardware/cn105-wiring.md#what-only-a-real-unit-can-settle).

## `MiniSplitPi/`

| | |
|---|---|
| Source | <https://github.com/hobbez/MiniSplitPi> |
| Commit | `19fd532c592ff33cd992d9864b60dcc927978fa1`, 2021-01-11 09:13:58 −05:00 ("Add files via upload"), the head of the default branch when saved |
| Saved | 2026-11-27: all eight tracked files, byte for byte |
| Licence | MIT, "Copyright (c) 2021 Robert H'obbes' Zakon" (`LICENSE`); `mitsi.py` and `mitsi_lookup.py` stay under MQMitsi's BSD licence (`mitsi-LICENSE`) |
| Build write-up | <https://www.zakon.org/robert/projects/MiniSplitPi/> (archived copy: <https://web.archive.org/web/20251001223937/https://www.zakon.org/robert/projects/MiniSplitPi/>) |

What the files are:

- `MiniSplitPi.py`: the HTTPS web API on port 8043 (UUID in the query string, self-signed
  certificate), the red LED on GPIO17 and the shutdown button on GPIO3. It opens `/dev/ttyAMA0`
  through `mitsi.HeatPump`.
- `mitsi.py`, `mitsi_lookup.py`: Hadley Rich's library from MQMitsi with one line changed for
  Python 3 (see below). `mitsi.py` builds and parses the frames; `mitsi_lookup.py` holds the byte
  maps for power, mode, temperature, room temperature, fan, vane and wide vane (`DIR`).
- `MiniSplitPi.sh`: a SysV init script that starts `MiniSplitPi.py`.
- `MiniSplitPi-install.sh`: makes the UUID and the certificate and installs the init script.
- `README.md`, `LICENSE`, `mitsi-LICENSE`.

```
45654b2bec97ca9f19f7649df41ed321aea467d21ec64127fa7febf0186c2649  MiniSplitPi/LICENSE
5bf851b3d5c3b48242ae9d80ac2d6119a2dec10f099df653409d21448a1c4d24  MiniSplitPi/MiniSplitPi-install.sh
fd8f4d5f921a1d14386e337bbdc00d486ac3c739e324bdb1f57fb007bee67c0b  MiniSplitPi/MiniSplitPi.py
892d5932ce3627456ddebe08256c2c2450cf1b0ca1ad4f346797c3e0a462651e  MiniSplitPi/MiniSplitPi.sh
632ed45cc12a35ecf5c4f73de1ef96600e8aeee4ca5d6c5c09641e1c0c17b717  MiniSplitPi/README.md
e79e401fd3e9028b955579910d8442479d91d1b32dd5f20d40373e81d112efab  MiniSplitPi/mitsi-LICENSE
7966b30658271dc81c87d3dd1e9641cc51171b546a85368a2f3798a9a676775b  MiniSplitPi/mitsi.py
7ef1a3a191e05d448159d2ad1512dca4500ba653fabce4c34c0fc145aaa92bc1  MiniSplitPi/mitsi_lookup.py
```

## `MQMitsi/`

| | |
|---|---|
| Source | <https://github.com/hadleyrich/MQMitsi> |
| Commit | `8fa7017ea50d6539fb9d786842e2958addb217d0`, 2020-01-06 12:39:46 +13:00 ("Merge pull request #2 from nfrankish/lookup-update"), the head of the default branch when saved |
| Saved | 2026-11-27: `mitsi.py`, `mitsi_lookup.py`, `LICENSE` and `README.md`, byte for byte |
| Left out | `mqmitsi` (the MQTT bridge daemon), `pyproject.toml`, `poetry.lock`, `requirements.txt`, `.flake8`, `.gitignore`, `.pre-commit-config.yaml`: the MQTT side and the packaging, not the protocol |
| Licence | BSD two-clause text. `LICENSE` starts at "All rights reserved." without a name; the copyright line, "Copyright 2015-2019 Hadley Rich", is in `README.md`, which is why that file is kept |

`MQMitsi/mitsi.py` is the library as its author left it. Its packaging asks for Python 3.6 or later,
but line 123, `val = ord(c)`, fails on Python 3, where the bytes read from the port are already
integers. MiniSplitPi's copy differs only there (`val = c`, with a comment by MiniSplitPi's author)
and by one blank line removed near the end. `mitsi_lookup.py` and the licence text are identical in
both folders (same checksums). The README's example logs show frames from a real indoor unit;
`tests/pi_standalone/test_cn105_minisplitpi_frames.py` and the port's tests use its five reply frames
and its one logged set packet. `tests/test_mitsi_vs_original.py` also loads this copy once, to show
that given text instead of bytes it decodes like MiniSplitPi's copy and that given bytes it fails at
`ord(c)`.

```
e79e401fd3e9028b955579910d8442479d91d1b32dd5f20d40373e81d112efab  MQMitsi/LICENSE
16192eaf810ce6661e84d33ce92c7b1022901c6ffcda987d0daa3b3b87271b40  MQMitsi/README.md
cf5b26a0a01b630f4b4f1ae8b936efc969e3a5797446dc53622ab2705a69d4b2  MQMitsi/mitsi.py
7ef1a3a191e05d448159d2ad1512dca4500ba653fabce4c34c0fc145aaa92bc1  MQMitsi/mitsi_lookup.py
```

To check the copies, run `shasum -a 256 -c` in this folder and paste the lines above into it (or
save them to a file and pass its name).

## What the licences ask of us

- MIT (MiniSplitPi): keep the copyright and permission notice with every copy. `MiniSplitPi/LICENSE`
  stays next to the files.
- BSD two-clause (MQMitsi, and MiniSplitPi's copy of it): keep the copyright notice, the two
  conditions and the disclaimer with every copy of the source, and reproduce them in the
  documentation of any binary distribution. `MQMitsi/LICENSE`, `MQMitsi/README.md` (the copyright
  line) and `MiniSplitPi/mitsi-LICENSE` stay with the files. The copies are not in the wheel; the
  port in `src/ac_control/mitsi/` is, and its `LICENSE` file, which holds the copyright line, the two
  conditions and the disclaimer, goes into the wheel and the source archive inside the package.
- Neither licence grants any right to the authors' names. This project credits them, but does not use
  their names to promote itself.

## Points noticed in the saved code

They are left as they are, since the copies are unchanged. The agent's module shares none of them.
The port, `src/ac_control/mitsi/`, corrects the first two, with tests that show what the original
does and what the port does, and keeps all the others, each pinned by a test.

- `mitsi.py` computes the checksum as `0xFC - (sum & 0xFF)` with no final `& 0xFF`. For a frame whose
  byte sum ends in `0xFD`, `0xFE` or `0xFF` the result is negative: such a frame cannot be sent
  (`bytearray()` raises `ValueError`) and a valid reply of that kind is rejected.
- `mitsi.py` starts a new frame at every `0xFC` byte, so a reply that carries `0xFC` after its start
  byte (for example as its checksum) is dropped. The port's correction has a cost: it trusts the
  header's length byte. A frame cut short, a stray `0xFC` between frames (read as a frame whose type
  is the next reply's `0xFC` and whose length is that reply's `0x30`, 48 bytes) or a corrupted length
  byte (up to `0xFF`, 261 bytes) swallows the frames that follow until that length is reached, from
  the rest of one reply up to about twelve 22-byte replies. When replies are already waiting unread
  in the port's buffer, the swallowed span can end inside a reply: every later 22-byte read then
  starts inside a reply and ends at its first byte ("No packet!"), so the port decodes nothing more
  until the buffer runs dry (the "all at once" case of
  `test_the_cost_of_correction_2_damaged_frames_swallow_the_replies_after_them` in
  `tests/test_mitsi_vs_original.py`, which loses all 32 replies). The original loses only the
  damaged frame.
- `mitsi.py` sends the wide vane (`dir`) with flag `0x80` in data byte 1 and the value in data byte
  10; SwiCago sends it with flag `0x01` in data byte 2 and the value in data byte 13. MQMitsi's
  README says the horizontal-vane codes were never worked out, and `MiniSplitPi.py` tests `dir`
  against `DIR`, which it does not import, so a request with `dir` raises `NameError`: MiniSplitPi
  never sent a wide-vane command.
- `mitsi.py` reads only the one-byte temperatures (setpoint in data byte 5, room temperature in data
  byte 3), requests only the `0x02` settings and `0x03` room-temperature replies, never checks for
  the `0x7A` connect reply and never reconnects.
- A byte that arrives between frames and is not `0xFC` ends `loop()` at once: the rest of that read
  is lost, and nothing is sent in that call even when a request is due.
- A valid frame too short for its decoding (no data at all, a settings reply with fewer than 11 data
  bytes, a room-temperature reply with fewer than 4) raises `IndexError` out of `loop()`.
- A wanted value that is not in its table (`set({"mode": "cool"})`, or a temperature such as 15 or
  `"warm"`) raises `KeyError` or `ValueError` out of every `loop()` that is due to send, so no info
  request goes out until the wanted state is cleared by hand.
- `HeatPump(room_temp=...)` is ignored (`__init__` sets `room_temp` to None after reading the
  keywords), `from_dict` skips false values, `Packet.build` leaves `data_len` unset (so a built packet
  is never `complete` or `valid`), and `LookupDict.__init__` calls `super(self.__class__, self)`, which
  recurses without end in a subclass.
- Frames are decoded by data byte 0 whatever their type (a `0x61` frame whose data byte 0 is `0x02`
  is read as settings), and the header bytes `0x01 0x30` are not checked.

## Not copied: SwiCago/HeatPump

SwiCago/HeatPump (<https://github.com/SwiCago/HeatPump>, commit `dc898d5`, 2024-09-25), an Arduino
library for CN105 by Al Betschart and its contributors, is one of the references the agent's module
is checked against: `src/HeatPump.cpp` and `src/HeatPump.h`. No file of SwiCago's, and none of its
code, is in this repository. Where the code or the tests state the same protocol rule, they state it
in their own code.

How the agent's module, `src/ac_control/rpi_agent/cn105.py`, came about: it is this project's own
implementation. Its first version was drafted on 2026-11-14 without a reference at hand. It was then
corrected against, and checked with, SwiCago/HeatPump, the mUART group's protocol documentation
(<https://muart-group.github.io/>), the frames MitsubishiCN105ESPHome's unit tests record from real
units (named in [`THIRD-PARTY-NOTICES.md`](../../../THIRD-PARTY-NOTICES.md)) and `mitsi.py`. What it
took from them are facts of the protocol (byte values, their positions, timings), written in this
project's own code and words. No source text from any of them is copied into it; where it implements
the same rule (the i-see subtraction, the half-degree formulas, the wide-vane flag) it states that rule
in its own code. Since
2026-12-04 it is also compared with SwiCago's library by running that library: the library, at
commit `dc898d5` and unchanged, was compiled and run outside this repository against a stand-in for
Arduino and a simulated indoor unit, and the agent was given the same inputs (5906 set-frame cases,
3199 reply streams, 9 acknowledgement cases, 21 connect cases and 6 info requests). The frames and
values recorded from the library are kept as test data in `tests/data/swicago/`, all but the 12
connect cases that differ only in how late the unit answers; its README says how they were recorded,
and `tests/pi_standalone/test_cn105_swicago_recorded.py` drives the agent
over them on every test run. The harness that ran the library is not in this repository.

SwiCago/HeatPump states its licence three ways that do not agree:

- The headers of `src/HeatPump.cpp` and `src/HeatPump.h` say "Copyright (c) 2017 Al Betschart" and
  grant the GNU Lesser General Public License "version 2.1 of the License, or (at your option) any
  later version".
- Its `README.md` says "Licensed under the GNU Lesser General Public License." and links the text of
  version 3.0 (<https://www.gnu.org/licenses/lgpl-3.0.txt>).
- Its `LICENSE` file holds the text of the GNU General Public License version 3, which is why GitHub
  lists the repository as GPL-3.0.

The two source files carry their own grant, so this project reads them as LGPL-2.1-or-later. The
other files (its examples, its integrations and its build files) carry no header; the repository's
README says LGPL (linking the 3.0 text) and its `LICENSE` file is the GPL version 3, so their terms
are unclear.

This project's rule, set on 2026-12-04, is that SwiCago's library is to be copied into this
repository, built here and shipped with the releases only if the signalling does not work without
it. The comparison by running the library (above) found that the agent puts the same bytes on the
wire as SwiCago's library for the handshake, every info request, every power, mode, fan and vane
command, every temperature on a unit that reports half degrees, every whole-degree temperature on a
unit that reports only the one-byte form, and the wide vane on a unit with or without the `0x80`
flag, and that both decode every table value alike. It also found six places where the library did
something the agent did not, or where the agent was stricter than it needed to be. The agent closes
five of them in this project's own code, from the facts of the protocol (the wide-vane flag, no
command before the unit has shown its settings, response code `0xFF` judged by the read-back, a
refresh that goes on when a reading is not answered, and room temperatures below 0 °C), and makes
the sixth, the serial speed, a setting: SwiCago tries 9600 by itself; the agent must be set to it.
The comparison found that the agent already sends SwiCago's bytes, so nothing calls for SwiCago's
code yet, and it stays out. What still differs, and whether each difference can matter on a real
unit, is listed in the wiring reference:
[Where the agent still differs from SwiCago's library](../../hardware/cn105-wiring.md#where-the-agent-still-differs-from-swicagos-library).
The comparison used a simulated unit, not a real one: the first real proof is commissioning on the
target unit.

This holds until commissioning. If the unit does not answer the agent there, after the wiring checks
and the 9600 setting, report it in an issue at <https://github.com/mxlei01/ac-control/issues>: that
is when this project copies SwiCago's library into the repository, builds it there and ships it with
its releases. The rest of this section says what that takes and what it would and would not change.
Nothing more is tried at the bench. Copying SwiCago's code in would not by itself change the bytes
the agent sends for the dashboard's commands, apart from the few differences the wiring reference
lists, so look at those first, the serial speed above all.

Copying it in would ask for this (this project's reading, not legal advice):

- Its two source files, unchanged, in a folder of their own that keeps their LGPL notice, with the
  LGPL's text beside them. Any change made to them must be marked as a change, and it stays under the
  LGPL.
- They do not build outside Arduino: they include `Arduino.h` and use its `HardwareSerial`. Building
  them here needs a stand-in for the Arduino core, as the harness that ran the comparison has.
- The program that uses the library may keep its own licence, so the project's own code could stay
  under the MIT License. But the LGPL asks that the library can be replaced: it would be built as a
  separate shared library, or each release would carry what is needed to relink the agent with a
  changed library. Every release that carries the built library must carry its complete source, with
  the scripts that build it, the LGPL's text and a prominent notice that the library is used and is
  under the LGPL. The package's licence expression would gain `LGPL-2.1-or-later`.
- The one pure-Python wheel would become a wheel for each Pi architecture, the agent would no longer
  run on the standard library alone, and it could no longer be updated by pushing `.py` files over
  the air.
- The memory-safety faults the comparison found in the library (listed in the wiring reference) would
  come with it.
