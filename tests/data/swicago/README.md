# Frames and values recorded from SwiCago/HeatPump

This folder holds data, not code: the frames SwiCago/HeatPump's Arduino library for CN105 wrote, the frames a
simulated indoor unit answered it with, and the values the library's own functions reported, recorded on
2026-12-04 by running the library on a computer. No file of the library, and none of its code, is in this folder or
anywhere else in this repository. Where the code or the tests state the same protocol rule, they state it in their own
code.

[`tests/pi_standalone/test_cn105_swicago_recorded.py`](../../pi_standalone/test_cn105_swicago_recorded.py) drives the
Pi agent's protocol module over the same inputs and checks it against every case here.

## Where the data comes from

- **Library**: SwiCago/HeatPump by Al Betschart and its contributors, <https://github.com/SwiCago/HeatPump>, commit
  `dc898d5ca9579ee50e74a9e334d1a6202aeb0fe8` (2024-09-25). Its two source files, `src/HeatPump.cpp` (sha256
  `189d2de48419ee0e3685841b3ba416be1ddead3a15b6faabb5e63ad94aa5a630`) and `src/HeatPump.h` (sha256
  `171383025c147dac062209efa80d3cc802dbcf64289442a5edc9a1367fbf333d`), were compiled unchanged.
- **Its licence, as its files state it**: the headers of `src/HeatPump.cpp` and `src/HeatPump.h` grant the GNU Lesser
  General Public License "version 2.1 of the License, or (at your option) any later version"; its `README.md` says
  "Licensed under the GNU Lesser General Public License." and links the text of version 3.0; its `LICENSE` file holds
  the text of the GNU General Public License version 3. [`THIRD-PARTY-NOTICES.md`](../../../THIRD-PARTY-NOTICES.md)
  and [`docs/references/code/README.md`](../../../docs/references/code/README.md) say more.
- **What the files hold**: bytes and values the library produced for inputs this project chose, the way a logic
  analyser records what a device sends. This project's reading (not legal advice) is that such recorded output is
  a set of facts about the protocol, not a copy of the library's code; the credit is in the notices file.

## How they were recorded

1. The library's two files were compiled unchanged (Apple clang 21.0.0, macOS, arm64) against a small stand-in for
   the Arduino core, written for the purpose: a clock that moves only when the library waits or the driver advances
   it, and a serial port that delivers each byte when a 2400 or 9600 baud line would. The build is the one for AVR
   and other boards; the ESP8266 build gave byte-identical results, and the ESP32 build the same frames with other
   timings.
2. A driver called the library's public functions the way a sketch does (`connect()`, the setters, `update()`, and
   `sync()` once per simulated millisecond) and recorded every frame the library wrote and every value its getters
   returned. Two values have no getter, the half-degree mode and the wide-vane flag: the driver read them from the
   library's private members without changing them. What the library's packet reader returned for each frame of a
   reply stream (the column of reads in `replies.txt`) came from calling that private reader directly in a second,
   separate run of each stream, whose values were checked to agree with the first run's.
3. The indoor unit on the other end was simulated: a test double that answers each complete frame 50 ms after its
   last byte, with settings, room-temperature and compressor-status replies laid out like the public captures of
   real units.
   In the set-frame cases it reported the settings shown in each case before the command.
4. The whole recording was repeated from a clean build and gave byte-identical results, also when built with
   AddressSanitizer and UndefinedBehaviorSanitizer.
5. A converter turned the recorded JSON into the five text files below, read them back and compared every kept case
   with the JSON, field by field: no difference. Running it twice gives byte-identical files.

The harness (the stand-in, the driver, the simulated unit) is not in this repository, because it is compiled and
linked with SwiCago's library, whose code this project keeps out (the section "Not copied: SwiCago/HeatPump" of
`docs/references/code/README.md`). The converter only reads the harness's JSON; it belongs to the harness and is kept
with it and with the raw JSON, outside the repository.

## The files

All five are UTF-8 text with one case, or one frame, per line. Cells are separated by one tab. Lines that start with
`#` are comments: each file starts with two lines that name the source, then says what its lines hold and names its
columns. A `-` cell means none. Frames and byte streams are lower-case hex without spaces. A frame the library wrote
runs from its `0xFC` start byte to its checksum; a unit's answer or reply stream is the bytes as the unit sent them,
noise before the start byte, cut frames and frames back to back included. `1` and `0` are true and false.
Temperatures are written as the library reported them (`22`, `22.5`). "Data byte N" counts from 0 after a frame's
five header bytes.

| File | Data lines | Bytes | What each line holds |
|---|---:|---:|---|
| `connect.txt` | 13 | 1310 | One CONNECT frame of one of 9 `connect()` cases |
| `info_requests.txt` | 6 | 604 | One of the 6 info requests |
| `set_frames.txt` | 5906 | 942017 | One set-frame case |
| `replies.txt` | 3199 | 406745 | One reply stream and what the library decoded from it |
| `acks.txt` | 9 | 1843 | One answer to a set frame and the library's outcome |

The five files take 1 352 519 bytes in all.

### `connect.txt`

Columns: case, the call (`connect(&Serial)` or `connect(&Serial, 2400)`), whether it returned true, the speed and
framing the port was opened at, the frame written, and the unit's answer. A case that tries a second speed has a line
for each. The 9 cases: the normal answer; no answer; a unit that answers only at 9600 baud; an answer with a wrong
checksum; a settings reply instead; two noise bytes before the answer; an answer with no data; an answer whose data
byte is `0xFF`; and `connect(&Serial, 2400)` with no answer (the library then does not try 9600).

### `info_requests.txt`

Columns: the position in the library's polling cycle (0 to 5) and the frame it writes there: the requests `0x02`
(settings), `0x03` (room temperature), `0x06` (compressor status), `0x04`, `0x05` and `0x09`.

### `set_frames.txt`

Columns: case, group, form, wide-vane flag, the six settings the unit reported (power, mode, temperature, fan, vane,
wide vane), the six values the library's setters were given, the unit's settings reply, and the frame `update()`
wrote.

- Form `half`: the settings reply carries the setpoint in data byte 11 as `0x80 + 2 × °C`; `one_byte`: data byte 11
  is `0x00` and the setpoint is only in data byte 5.
- Flag `1`: the settings reply's wide-vane byte (data byte 10) has the high nibble `0x8`.
- Groups: `single:<field>` (3566 cases: every value to every value of one field, in both forms, with and without the
  flag; in the one-byte form the reported temperature is a whole degree only, as the driver skipped half-degree
  starting values there), `pair:<field>+<field>` (840: all 15 pairs of fields over reduced sets of values from two
  starting settings, both fields always changed) and `random` (1500: each value kept or drawn by a splitmix64
  generator seeded with `0x5EED20261204`).

### `replies.txt`

Columns: case, group, the info request the library sent (its data byte 0), the bytes the unit answered with, what the
library's packet reader returned for each frame it found (`fail`, `connect`, `settings`, `room`, `set_ack`, `status`,
`timers`, `functions`, in order), then the library's power, mode, temperature, fan, vane, wide vane, i-see flag,
half-degree mode and wide-vane flag, its room temperature and its operating flag, and a note that says what the
stream is.

- The nine settings cells are `-` when the library decoded no settings frame (its getters then returned nothing set:
  no power, mode, fan, vane or wide vane, temperature 0, every flag false; checked in every such case); the room
  temperature is `-` when it read no room-temperature frame (it was 0), and operating is `-` when it read no
  compressor-status frame (it was false).
- Groups: `sweep:<position>` (256 each: every byte value in one position of a settings, room-temperature or
  compressor-status reply, and every value of data byte 0), `table:setpoint_both_forms` (31), `length:<reply>` (50:
  settings replies with 1 to 21 data bytes but not the usual 16, room-temperature and compressor-status replies with
  1 to 15), `malformed` (24: bad checksums and headers, truncations, noise, stray `0xFC` bytes, frames back to back,
  no answer), `other_type` (12: settings data in frames of other types, and `0x61` or `0x7A` frames in answer to an
  info request), `functions` (5) and `timers` (5).

### `acks.txt`

Columns: case, the frame written, the unit's answer to it, whether `update()` returned true, whether the library
still counted itself connected, the library's settings afterwards (power, mode, temperature, fan, vane, wide vane,
i-see flag), and a note. In every case the library was asked for power OFF on a unit that had reported ON, COOL,
22.0 °C, fan AUTO, vane AUTO, wide vane `|` in the half-degree form without the flag; the unit answered the set frame
as shown and did not apply it. The 9 answers: `0x61` with response code `0x00`, `0xFF` and `0x01`; `0x61` with no
data; `0x61` with a wrong checksum; no answer; a settings reply; a `0x7A`; and two noise bytes before a `0x61`.

## What was left out

The converter left out what depends on the harness's clock and what the agent has no counterpart for:

- every time stamp, and the 12 cases of `connect()` that vary only how late the unit answers (their outcome depends
  on the harness's timing; their frames and speed are those of the normal case);
- the library's two 70-second polling schedules (the agent does not poll on its own);
- the library's compressor frequency, timer values and function codes, the time of its last valid frame, its next
  polling position after a set frame, its remote-temperature frames and its whole timed conversations;
- the five public constants by which a sketch can ask the library for one of its requests (numbers, not frames).

It also left out fields that repeat others in every case, after checking that they do: in the `connect()` cases
the library's connected flag (the same as whether `connect()` returned true); in the set-frame cases the
library's half-degree mode (the same as the form), its wide-vane flag (the same as the flag), its getters before and
after the setters (the same as the reported and wanted values, i-see false) and its success flags (true); in the
reply streams its connected flag (true), the agreement of its two reading methods (they agreed) and the bytes left
unread (none).

## The raw files

Recorded from the AVR build. The sha256 of each JSON file the converter read:

| File | sha256 |
|---|---|
| `connect.json` | `33b7c23f94d120859e07d8ea0bc75e003cd9221029685c0b71cd1e467a6c7038` |
| `info.json` | `ea02fb515bf60afa55a191dde26b7e8620f4ba9dadc34fb089f3336e65b5c1ac` |
| `set_frames.json` | `86c71bcac9b0eee990e695f5b46f44283953ee89c86b9ec3fc7f10fbce749e11` |
| `decode.json` | `5af0487bc373feb8c4519c96de878ca6e2d7ef454ee3d6ab63d66fdbb1dae247` |
| `other_frames.json` | `decd8b5094c3853d8f8f7dc6cbd19be1bec612c6e9565afec9c70e5de827b79e` |
| `conversations.json` | `3048d067189d03cf9792c9c010adabcd0ef98cc6ecd458eefc51450bce816dc9` |

The last two were read only for their checksums: nothing from them is kept here.

## What the data does not show

No indoor unit was involved. The unit in the recording is a test double: its 50 ms answer time, the layout of its
replies (taken from public captures) and the way it applies a set frame are assumptions of the harness, and the
decoding cases are generated, not captured. The data shows what SwiCago's library writes and decodes for these
inputs; it does not show what a Mitsubishi indoor unit accepts or sends. That the agent writes the same bytes as the
library is evidence about the agent, not about any particular unit.
