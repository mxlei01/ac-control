# Third-party notices

The MIT License in [`LICENSE`](LICENSE) covers this project's own work: its code, its documents and drawings, and
the printed case. The works listed here are other people's, or are built on theirs. They keep their authors' terms,
which this file names; where a licence asks for its text to travel with the files, this file says where the text is.

## In the package

The wheel and the source archive hold the `ac_control` package, this project's `LICENSE`, this file and the package
metadata, which carries the project's `README.md` as its description. One part of the package is built on other
people's code.

### `ac_control.mitsi` (`src/ac_control/mitsi/`)

A port to Python 3.14 of `mitsi.py` and `mitsi_lookup.py` from Hadley Rich's MQMitsi
(<https://github.com/hadleyrich/MQMitsi>, commit `8fa7017ea50d6539fb9d786842e2958addb217d0`), with the one-line
Python 3 change made in MiniSplitPi's copy (<https://github.com/hobbez/MiniSplitPi>, commit
`19fd532c592ff33cd992d9864b60dcc927978fa1`).

- Copyright 2015-2019 Hadley Rich, BSD 2-Clause License. The copyright notice, the two conditions and the disclaimer
  are in [`src/ac_control/mitsi/LICENSE`](src/ac_control/mitsi/LICENSE), which ships inside the package and is
  named in the package metadata.
- MiniSplitPi's change: Copyright (c) 2021 Robert H'obbes' Zakon, MIT License. Its MIT permission notice is word
  for word the text of this project's `LICENSE`, with the line "Copyright (c) 2021 Robert H'obbes' Zakon" in place
  of this project's copyright line.
- Changed by this project in December 2026: type annotations and docstrings, a port opener, clock and sleep that
  can be passed in, and two corrections (the checksum is reduced to one byte; a `0xFC` byte inside a frame no longer
  restarts the frame). The package's docstring lists every change.

## In the repository only

These files are not in the wheel or the source archive.

### `docs/references/code/MiniSplitPi/`

Unmodified copies of the eight files of MiniSplitPi at commit `19fd532c592ff33cd992d9864b60dcc927978fa1`.

- `MiniSplitPi.py`, `MiniSplitPi.sh`, `MiniSplitPi-install.sh`, `README.md`: Copyright (c) 2021 Robert H'obbes'
  Zakon, MIT License; the text is in `LICENSE` beside them.
- `mitsi.py`, `mitsi_lookup.py`: Hadley Rich's library as MiniSplitPi carries it, BSD 2-Clause License; the text is
  in `mitsi-LICENSE` beside them.

### `docs/references/code/MQMitsi/`

Unmodified copies of `mitsi.py`, `mitsi_lookup.py`, `LICENSE` and `README.md` from MQMitsi at commit
`8fa7017ea50d6539fb9d786842e2958addb217d0`. Copyright 2015-2019 Hadley Rich (the line is in its `README.md`), BSD
2-Clause License (its `LICENSE`).

### Frames from MitsubishiCN105ESPHome's unit tests

`tests/pi_standalone/test_cn105_reference_frames.py`, `tests/pi_standalone/test_cn105_link.py`,
`tests/pi_standalone/test_cn105_pacing.py`, `tests/pi_standalone/test_cn105_minisplitpi_frames.py`,
`tests/test_ac_control.py`, `tests/test_mitsi_heatpump.py`, `tests/test_mitsi_vs_original.py` and
`tests/test_mitsi_vs_agent.py` check this project's code against frames and checksum values typed in the unit tests
of MitsubishiCN105ESPHome (<https://github.com/MitsubishiCN105ESPHome/MitsubishiCN105ESPHome>, formerly
echavet/MitsubishiCN105ESPHome), most of them recorded there from a real indoor unit. They come from four files of
that repository's folder tests/unit: `test_real_frames.cpp`, `test_frame_parser.cpp`, `test_protocol.cpp` and
`test_checksum.cpp`. Every frame and checksum value the tests cite is in those files at commit
`b24e4285d901d0c20ab16b1d112fdf9f2851d7b9` (2026-11-17). This project copies the byte values only, not the test code
around them.

That repository is under the BSD 2-Clause License. Its `LICENSE` at that commit names Geoff Davis; the line for Eric
Chavet and the project's contributors was added on 2026-12-01. This project reads recorded frames as data rather
than as code; the notice is reproduced here, as the repository's `LICENSE` gives it today, in case they count as a
portion of that source:

```text
BSD 2-Clause License

Copyright (c) 2023-2026, Eric Chavet and MitsubishiCN105ESPHome contributors
Copyright (c) 2020, Geoff Davis

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### `enclosure/output/case/ac_control_case.3mf`

Besides the case's two meshes (this project's work, also in `case_base.stl` and `case_lid.stl`), the Bambu Studio
project holds the settings of Bambu Studio 02.09.02.62's system presets "Bambu Lab H2C 0.4 nozzle", "0.20mm High
Quality @BBL H2C" and "Generic PETG @BBL H2C 0.4 nozzle", among them Bambu Lab's machine G-code templates. Those
presets are published in Bambu Studio's repository (<https://github.com/bambulab/BambuStudio>, under the GNU Affero
General Public License 3.0) and are not covered by this project's licence.

The text of the GNU Affero General Public License 3.0 is in [`enclosure/AGPL-3.0.txt`](enclosure/AGPL-3.0.txt), word
for word as <https://www.gnu.org/licenses/agpl-3.0.txt> gave it on 2026-12-04. It applies only to Bambu Studio's
settings inside the 3MF, not to anything else in this repository.

## Web pages this project relies on

The build draws on the three community pages below (two write-ups and a forum thread) and on the product pages and
datasheets of its parts. No copy of them is in this repository or in the package: the documents link the pages
instead. They are their authors' work. This project's licence does not cover them and grants nothing for them.

- MiniSplitPi's write-up, by Robert H'obbes' Zakon: <https://www.zakon.org/robert/projects/MiniSplitPi/> (archived
  copy: <https://web.archive.org/web/20251001223937/https://www.zakon.org/robert/projects/MiniSplitPi/>).
- Tim Newsome's post "Connecting to Mitsubishi Heat Pump CN105" on casualhacker.net:
  <https://casualhacker.net/post/2017-10-24-CN105_Connector/> (archived copy:
  <https://web.archive.org/web/20260112172819/https://casualhacker.net/post/2017-10-24-CN105_Connector/>).
- The thread "P093 - Mitsubishi Heat Pump plugin" of the Let's Control It forum, posts by its members:
  <https://www.letscontrolit.com/forum/viewtopic.php?t=7678>. The documents cite posts #9 and #10,
  <https://www.letscontrolit.com/forum/viewtopic.php?p=44432#p44432> and
  <https://www.letscontrolit.com/forum/viewtopic.php?p=44538#p44538>. The Internet Archive has no copy of this thread
  (checked on 2026-12-10).

Part data in the documents is quoted from DigiKey's product pages and from the datasheets and drawings that
[`docs/README.md`](docs/README.md#sources) lists under "Sources". Safety and handling statements are quoted from
Mitsubishi Electric's service manual OBH732D and the manuals of its Wireless Interface 2 and MAC-333IF-E
interfaces, and from JST's crimp specification and its precautions for crimping and handling;
[`docs/hardware/cn105-wiring.md`](docs/hardware/cn105-wiring.md) links each one where it is used. They are their
makers' work and are not covered by this project's licence.

## Where the protocol knowledge comes from

No code from the projects below is in this repository, apart from the saved copies and the port named above. Where
this project's code or tests state the same protocol rule as one of them, they state it in their own code. The
protocol facts this project's code uses (byte values, their positions, timings) and the frames its tests check
against come from them, and they are credited here:

- Hadley Rich, who worked out CN105's serial settings and frames with a Raspberry Pi and published them in a post on
  the nicegear blog on 2016-10-11 (archived at
  <https://web.archive.org/web/20171007190023/https://nicegear.co.nz/blog/hacking-a-mitsubishi-heat-pump-air-conditioner/>)
  and in MQMitsi. The tests also use the frames printed in MQMitsi's `README.md`.
- SwiCago/HeatPump by Al Betschart and its contributors (<https://github.com/SwiCago/HeatPump>, commit
  `dc898d5ca9579ee50e74a9e334d1a6202aeb0fe8`), an Arduino library for CN105. The headers of its
  source files grant the GNU Lesser General Public License version 2.1 or any later version. Since 2026-12-04 the
  tests also check the agent against frames and values recorded by running its library, unchanged, outside this
  repository; they are kept as data in `tests/data/swicago/`, whose README names the commit and how they were
  recorded. The section "Not copied: SwiCago/HeatPump" of
  [`docs/references/code/README.md`](docs/references/code/README.md) says how this project's protocol module relates
  to it and how it is compared with it.
- MitsubishiCN105ESPHome (above): the frames the tests check against.
- The mUART group's protocol documentation (<https://muart-group.github.io/>): the checksum, the half-degree
  set-temperature encoding and the meaning of the `0x61` reply.

## Where the hardware knowledge comes from

The circuit, the plug for CN105 and the way the case is fixed to the indoor unit come from these sources:

- MiniSplitPi by Robert H'obbes' Zakon: the circuit this controller copies and the way its case is fixed to the
  indoor unit.
- Tim Newsome (casualhacker.net): the plug housing and contacts for CN105, a cable for them, and CN105's pin table.
- The Let's Control It forum's P093 thread: posts #9 and #10, where one member reports that the cable of a JST-PH lead
  set did not fit the PA housing.

## Trademarks

Mitsubishi Electric, Raspberry Pi, Bambu Lab, Adafruit, SparkFun, ElectroCookie, DigiKey, JST, Tensility and the
other product names in this repository are trademarks of their owners, used here only to name their products. This
project is not affiliated with, endorsed by or sponsored by any of them.
