# ac-control: a CN105 controller for Mitsubishi Electric indoor units

A Wi-Fi controller for **Mitsubishi Electric** mini-split indoor units, and the software that runs it. Each controller is a **Raspberry Pi Zero 2 W** and a small interface board in a printed case. A five-core cable plugs it into the indoor unit's **CN105** connector, which both talks to the unit (a serial line at 2400 baud, or 9600 for indoor-unit families that answer only there) and powers the controller. The circuit adds inline fuse **F1** to MiniSplitPi's red 12 V lead. An Adafruit MPM3610 buck converter makes the Pi's 5 V from CN105's 12 V, a SparkFun bidirectional level converter joins the unit's 5 V serial line to the Pi's 3.3 V UART, and a red status LED shows the power state the agent last read from the unit. There is no USB supply in the installed controller and no physical switch. A single-worker **Django + SQLite** WebUI on an always-on Linux host talks to every Pi over the home network.

This repository is the public, installable package. A separate private repository (**`ac-control-home`**) holds one home's rooms, schedules and service files and depends on it through `pyproject.toml`:

- **`ac-control`** (this repository): the Python package (`src/ac_control/`, with `webui` and `rpi` extras, and a maintained port of the mini-split signal library MiniSplitPi uses), the illustrated build guide, the bill of materials, the printable case, the Pi setup script and a [starter home repository](examples/ac-control-home/).
- **`ac-control-home`** (your private repository): depends on `"ac-control[webui]"`, holds your `units.yaml`, `schedules.yaml` and `.env`, and runs the WebUI on an Ubuntu VM through `systemd` (`cd ~/ac-control-home && make start`).

## The state of things

**Nothing has been built or run on hardware yet.** No controller has been soldered or powered, the case has not been printed, the agent has never run on a Pi, and it has never talked to a real indoor unit. The software is tested only against literal protocol frames, the saved original of the mini-split signal library, a simulated unit and stand-ins for Blender and the Pi.

- **Proven by others**: MiniSplitPi ran the original circuit without F1 with a Pi Zero W on five MSZ-GE indoor units. Mitsubishi's own CN105 interfaces (the MAC-5xx, and the PAC-USWHS002-WF-2, whose submittal lists the MSZ-GL family as compatible) take "DC 12.7 V, max 2 W" from the same connector: that is what those accessories draw, not a published rating of the connector.
- **Calculated, not measured**: a Zero 2 W limited to one core (the setup script does this) should draw about 0.8 W idle and about 1.7 W with its processor busy from CN105 (the buck converter's datasheet shows about 75 to 80 % efficiency at these loads). Wi-Fi bursts may briefly take more than 2 W.
- **Checked, not printed**: both printed parts are checked to print on a Bambu Lab H2C with its 0.4 mm nozzle, in PETG, without supports: from their geometry (no face flatter than 45° but a 0.4 mm bridge, no wall or gap thinner than one line of the nozzle, inside the build volume) and with Bambu Studio's slicer, which adds no support material when automatic supports are switched on with the H2C preset's threshold. [The figures and how they were checked](enclosure/README.md#printing-on-a-bambu-lab-h2c). That is geometry and the slicer's word: nothing has been printed yet.
- **Not proven**: nobody has reported a Zero 2 W on CN105, or this circuit on an MSZ-GL06NA-U2, the target unit. The WF-2 submittal's chart for the WF-2 together with a thermostat receiver names only the `MSZ-GL**NA-U1`, and the service manual says the -U2 has a different indoor control board and power board from the -U1, so what holds for other MSZ-GL units may not hold for it. The ElectroCookie board and the two modules have not been measured against the drawing values.

[The evidence, with sources](docs/hardware/cn105-wiring.md#powering-the-pi-from-cn105-evidence-and-what-is-unproven)

> [!NOTE]
> Schedules are listed but not executed yet. The WebUI stores the entries from `schedules.yaml` and lists them on the dashboard with their enabled flag, but no schedule runner exists, so nothing switches a unit at the scheduled times.

> [!CAUTION]
> The guide's six safety rules, as it prints them on page 1. USB power is used only on the desk, to set the bare Pi up before it is wired.
>
> 1. Mains voltage inside the indoor unit can kill. Switch off the breaker that feeds it (often the outdoor unit's) and wait five minutes before you open the unit, plug the cable in or pull it out.
> 2. Never power the Pi from USB while its pin-4 wire is connected. The buck converter can push current backwards. If the Pi ever needs USB power again (on the desk after re-flashing, say), first unplug the cable as rule 1 says and pull the wire off Pi pin 4.
> 3. While the controller is plugged into the unit, connect nothing else to the Pi: no USB, no HDMI, no keyboard. Whether CN105's ground is isolated from the mains is not documented: while the unit has power, touch the board, the cable and the Pi only with the meter's probes.
> 4. Do every meter check on page 13 before the first power, and the first power without the Pi.
> 5. 12 V on the Pi's 5 V pin destroys the Pi; a short from CN105's 12 V to ground has blown a fusible resistor inside an indoor unit (one documented case, an MSZ-GE). Keep bare wire ends apart.
> 6. Work on the unit is at your own risk and may void its warranty; if you are not comfortable opening it, do not.
>
> Nothing has been built or run on hardware yet, and the design comes with no warranty ([LICENSE](LICENSE)). Mitsubishi's manual for its own CN105 interface says that users should not install even that interface themselves ([Wireless Interface 2 manual, page 2](https://s3.amazonaws.com/enter.mehvac.com/DAMRoot/Original/10006/PAC-USWHS002-WF-2_Install_Manual.pdf#page=2)), and that Mitsubishi Electric is not responsible for a fault of, or loss or damage to, any system or product that arises from connecting or using a third-party wireless interface with its equipment ([page 5](https://s3.amazonaws.com/enter.mehvac.com/DAMRoot/Original/10006/PAC-USWHS002-WF-2_Install_Manual.pdf#page=5)); this controller is such an interface. Where you live, opening the indoor unit and plugging anything into CN105 may be reserved for a qualified person. Keep children and pets away while the unit is open, and while the board has power with the case's lid off.
>
> [The rules with their sources](docs/hardware/cn105-wiring.md#safety-rules)

## Try the software without hardware

The WebUI runs on your own computer with the two sample units of the [starter home repository](examples/ac-control-home/), which a simulator answers: no Pi and no indoor unit are needed. You need Git, Make and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/mxlei01/ac-control.git
cd ac-control
uv sync
make dev
```

Open <http://127.0.0.1:8000> and press **Refresh Status**: both cards show **Simulated: not a real AC**, and a card's **POWER** button switches its unit on and off. In a second terminal, in the same folder, `make smoke` checks the dashboard, its JavaScript and the overview API. Stop the server with Ctrl+C. `make all` formats and lints the code, checks its types and runs the tests.

---

## Building a controller

[**Interactive build guide**](https://mxlei01.github.io/ac-control/): opens in the browser of a phone or computer. Rotate the board, switch to the mirrored underside to check solder joints, and select any panel to enlarge it. Use **Check log** to start a record for each controller and export the readings. Use **PDF** for the printable guide and print the two size checks at 100%.

The check log stays in the browser you write it in: a phone does not show what you ticked on a computer. Export it when you stop: Safari deletes it after seven days without a visit. To work without a network, use a computer: open the [guide's file](https://github.com/mxlei01/ac-control/blob/master/docs/hardware/ac-control-soldering-and-setup-guide.html), press **Download raw file** and open the saved file in a browser. The saved file keeps a log of its own.

> [!IMPORTANT]
> **F1 rating unverified.** Before connecting to CN105, measure the controller on a current-limited bench supply and verify that F1 can clear a downstream fault before it damages the cable or indoor board. The accessory wattage alone cannot determine the fuse rating. If the source or protection data are missing, stop before installation. [Fuse selection and checks](docs/hardware/cn105-wiring.md#protecting-the-indoor-board)

The [illustrated guide](docs/hardware/ac-control-soldering-and-setup-guide.pdf) has twenty-two pages, one job each, laid out in strict page-by-page order so you never have to flip ahead or back mid-step:

1. Read [What you are building](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=1) (page 1), [The circuit](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=2) (page 2) and [Step 1: Parts and how to tell them apart](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=3) (page 3).
2. [Step 2: Set the Pi up on the desk](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=4) (page 4), on USB power, before it is wired. Then unplug USB. The bench test and installed controller both use the buck converter. [Pi setup guide](docs/hardware/rpi-zero-setup-guide.md)
3. Lay a bare board on the actual-size drawing of [Step 3: Check the bare board and its holes](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=5) (page 5), printed at 100 %; then [Step 4: Print and prepare the case](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=6) (page 6). A board that differs from the drawing means a changed case, so check it first. The lid is closed but for one 8 mm opening over the status LED and seven vents over the Pi. [Print files](enclosure/README.md)
4. Prepare and solder the board one stage at a time: [Step 5: Cut and tin the link and Pi wires](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=7) (page 7), [Step 6: Solder the parts onto the board](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=8) (page 8) for joints 1 to 22, with the LED low, its rim 2 mm above the board, straight under the lid's opening, and [Step 7: Solder the seven Pi wires](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=9) (page 9) for joints 23 to 29, taping their female ends.
5. Build and attach the CN105 cable in order: [Step 8: Measure the run and mark cavity 1](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=10) (page 10) at the dead indoor unit, [Step 9: Crimp and seat the CN105 plug](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=11) (page 11) on the bench, and [Step 10: Solder the five cable cores](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=12) (page 12) for joints 30 to 34.
6. Do all twelve checks of [Step 11: Meter checks before any power](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=13) (page 13), with the cable unplugged and the seven wires off the Pi.
7. [Step 12: Assemble the case](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=14) (page 14). The seven wires stay taped off the Pi for now, and the lid and its four screws stay aside.
8. With USB and the indoor unit disconnected, [Step 13: Test the buck on the bench](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=15) and [Step 14: Measure the Pi load](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=16). Keep the startup and Wi-Fi traces.
9. [Step 15: Verify and fit the inline fuse](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=17) near CN105 pin 1, then [Step 16: Verify the fused cable](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=18). Leave the Pi disconnected after the bench test.
10. Install and commission in page order, with the lid off until the end: [Step 17: Plug in and test first power](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=19) (page 19) without the Pi, each probe placed and moved while the breaker is off and a helper at the breaker; [Step 18: Plug the wires onto the Pi and check three pins](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=20) (page 20) with the breaker off; [Step 19: Commission, then close the lid and fix the case](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=21) (page 21): the WebUI host and its `units.yaml` first, with the breaker still off, then the checks over Wi-Fi and two readings with the Pi running, each with the probes placed while the breaker is off and a helper doing the WebUI, the shutdown and the breaker while you hold them, then shut the Pi down, switch the breaker off, screw the lid on (vents over the Pi, opening over the LED, the face printed on the plate outside), stick the case to the unit's side with its cable slot facing down and switch the breaker on; and [Troubleshooting and check log](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=22) (page 22). The lid goes on last: once it is on, it covers every hole the readings use.

The written circuit reference, with the netlist, the hole table, the wire colours and lengths, crimping and the open protocol points, is [`docs/hardware/cn105-wiring.md`](docs/hardware/cn105-wiring.md). Every part, fastener, printed part and tool for one controller is in the [bill of materials](docs/bom/bill-of-materials.pdf). [All hardware documents](docs/README.md)

The circuit, and the way the case is fixed to the outside of the indoor unit, follow [MiniSplitPi](https://www.zakon.org/robert/projects/MiniSplitPi/) by Robert H'obbes' Zakon ([archived copy](https://web.archive.org/web/20251001223937/https://www.zakon.org/robert/projects/MiniSplitPi/)). The case's closed lid is why the case may go outside: once it is on, no adult's finger can reach the powered board and nothing can drop onto it, and the only openings left are the 8 mm one over the LED, the vents over the Pi and the 5.4 mm cable slot above the cable. Push nothing through those openings and keep the case out of children's reach: whether CN105 is isolated from the mains is not documented (safety rule 3). The Pi agent's protocol module is this project's own, and its frames are checked against Hadley Rich's [MQMitsi](https://github.com/hadleyrich/MQMitsi) `mitsi.py`, the signal library MiniSplitPi uses, and against [SwiCago/HeatPump](https://github.com/SwiCago/HeatPump)'s library (below). Unchanged copies of MiniSplitPi's code and that library are kept in [`docs/references/code/`](docs/references/code/README.md), and the tests run the saved library as an oracle; a maintained port of it is part of the package (below).

## The software

- **Installable Python package (`src/ac_control/`)**, built with `uv_build`, with these command-line entry points:
  - `ac-control-webui`: runs `migrate --noinput`, `sync_home_config`, and single-worker Gunicorn (`--workers 1 --worker-class gthread --threads 8`) with WhiteNoise serving static assets. The threads wait for browsers; the application handles one request at a time. Its worker timeout (`--timeout` or `WEBUI_TIMEOUT`, 30 s by default) replaces a worker process that hangs; it does not end a request that takes long. Refresh Status, Sync and OTA Update All limit themselves to about 25 s.
  - `ac-control-manage`: runs Django management commands (`sync_home_config`, `poll_units`, `push_ota`, and the others).
  - `ac-control-agent`: the Pi agent, which speaks CN105 at `2400 8E1` on `/dev/serial0` (9600 for indoor-unit families that answer only there: `--baud 9600` or `RPI_AGENT_BAUD=9600`), drives the status LED on GPIO17 and serves an HTTP API with OTA updates on port 8081. It needs only the standard library plus `pyserial` and `gpiozero`, and also runs standalone at `/opt/ac-control/rpi_agent` without Django.
  - `ac-control-smoke`: checks the dashboard HTML, the static JavaScript and `/api/overview`.
- **Dashboard**: each unit card shows one of five states: **Online: AC responding**, **Simulated: not a real AC**, **Pi reachable, AC not responding** (the agent answers but the indoor unit does not reply on CN105; the card shows the agent's reason and keeps the last settings the indoor unit confirmed), **Offline: Pi not reachable** or **Not checked yet** (the WebUI has not asked that Pi yet; press **Refresh Status**). The page reloads the stored state every `poll_interval_seconds` (at least 5) and shows how long ago the indoor unit last confirmed the settings shown. The Pis are asked only when someone presses **Refresh Status**, sends a command or syncs the configuration. Refresh Status and a sync ask up to eight Pis at once, so they take about as long as the slowest one. The WebUI has no login and is meant for a trusted LAN or VPN. Its POST endpoints require Django's CSRF token, so other web pages cannot operate it.
- **The mini-split signal library (`src/ac_control/mitsi/`)**: a maintained port of Hadley Rich's `mitsi.py` and `mitsi_lookup.py`, the library MiniSplitPi runs on, to Python 3.14, with type annotations and its own pytest tests under this project's quality rules, and under the original's BSD two-clause licence (Copyright 2015-2019 Hadley Rich), whose text it carries into the wheel as `src/ac_control/mitsi/LICENSE`. Its modules are `ac_control.mitsi.mitsi` and `ac_control.mitsi.mitsi_lookup`, as in the original. It keeps the original's public names (`HeatPump`, `Packet` and the lookup tables), sends the same bytes and decodes the same values; where it corrects a fault of the original (the checksum is reduced to one byte, and a 0xFC inside a frame no longer restarts the frame), its package documentation and a test say so. `python -m ac_control.mitsi /dev/serial0` logs what an indoor unit sends, as the original's script mode does; it needs pyserial (the `[rpi]` extra). It is the reference library in living, tested form. The tests run it side by side with the unmodified original saved under [`docs/references/code/`](docs/references/code/README.md), and check that the Pi agent's own protocol module agrees with it wherever the reference has an answer. The Pi agent does not use it: its module, `rpi_agent/cn105.py`, must run on the Pi's Python 3.11 and 3.13 with the standard library only. [How the three relate](docs/references/code/README.md#how-our-own-code-relates-to-it)
- **How the agent's signalling was checked**: the Pi agent's protocol module, `rpi_agent/cn105.py`, is this project's own code, checked against both reference libraries: the saved `mitsi.py` (and its port above), and [SwiCago/HeatPump](https://github.com/SwiCago/HeatPump), whose library was compiled unchanged and run outside this repository on 2026-12-04 with the same inputs as the agent; the frames and values recorded from it are kept as test data in `tests/data/swicago/`. The agent sends the same bytes as SwiCago's library for the handshake, the info requests and every command that changes a setting, except a half-degree temperature on a unit that works in whole degrees, which it sends as `mitsi.py` does. SwiCago's code is not in this repository: it would be copied in only if the signalling did not work without it, and the comparison found that the agent already sends SwiCago's bytes, so nothing calls for SwiCago's code yet. Nothing has yet talked to a real indoor unit; commissioning is the first real proof. This holds until commissioning: if the unit does not answer the agent there, after the wiring checks and the 9600 setting, report it in an issue at <https://github.com/mxlei01/ac-control/issues>: that is when this project copies SwiCago's library into the repository, builds it there and ships it with its releases. The reference code's README, [Not copied: SwiCago/HeatPump](docs/references/code/README.md#not-copied-swicagoheatpump), says what that takes and what it would and would not change. Nothing more is tried at the bench. Copying SwiCago's code in would not by itself change the bytes the agent sends for the dashboard's commands, apart from the few differences the wiring reference lists, so look at those first, the serial speed above all. [The comparison and what still differs](docs/hardware/cn105-wiring.md#how-the-signalling-was-checked)
- **Remote updates over Wi-Fi**: push `rpi_agent/*.py` updates from the WebUI (**Push OTA** / **OTA Update All RPi**), with `make ota-update` on the VM, or over SSH, so the Pi stays on the indoor unit with its case closed. The Pi checks each file with `compile()` and installs the bundle all-or-nothing, keeping the previous files in `.ota-prev`. If the new agent cannot be imported, the service restores them before it starts. A watchdog timer checks the Wi-Fi gateway every 2 minutes and restarts Wi-Fi after three failed checks in a row. [Updates and recovery](docs/hardware/rpi-zero-setup-guide.md#7-remote-updates)

---

## Repository layout

```text
ac-control/
├── LICENSE                        # MIT, for this project's own work (see Licence below)
├── THIRD-PARTY-NOTICES.md         # other people's work in the package and the repository, and credits
├── Makefile                       # quality gate, PDFs, case, Pi setup and deploy targets (list below)
├── pyproject.toml                 # uv_build package ("ac-control"), [webui]/[rpi] extras, ruff/ty/bandit/pytest config
├── uv.lock                        # the locked versions of every dependency, for development and CI
├── requirements-rpi.txt           # reference list of the agent's two packages (the setup script installs them with apt)
├── .gitattributes                 # LF line ends for text files on every system; PDFs, STLs, the 3MF, .blend and JPEGs are binary
├── .gitignore                     # environments, caches, build output, local notes, and copies of web pages kept for reference
├── .github/
│   ├── ISSUE_TEMPLATE/            # bug report and feature request forms
│   └── workflows/
│       ├── ci.yml                 # lint, format check, ty, bandit, pytest, build, home service install; agent tests on Python 3.11 and 3.13
│       ├── commit-convention.yml  # "Issue #N:" gate for PR titles and commit subjects
│       └── pages.yml              # publishes the interactive build guide at mxlei01.github.io/ac-control
├── src/ac_control/
│   ├── cli.py                     # ac-control-webui, ac-control-manage, ac-control-agent, ac-control-smoke
│   ├── smoke_check.py
│   ├── rpi_agent/                 # the Pi agent: cn105.py (protocol), gpio_controller.py (LED), server.py (HTTP API), ota.py
│   ├── mitsi/                     # maintained port of the mini-split signal library (mitsi.py); not used by the Pi agent
│   ├── webui/                     # Django settings (finds the home folder by its units.yaml), wsgi, asgi, urls
│   └── ac_manager/                # models, YAML sync, the Pi HTTP/OTA client, views, templates and static assets
├── tests/
│   ├── pi_standalone/             # agent and protocol tests, standard library only (also run on Python 3.11 and 3.13)
│   ├── data/swicago/              # frames and values recorded by running SwiCago/HeatPump's library (data, not its code)
│   ├── test_guide_pdf.py          # the guide's data model and netlist, its pages and the committed PDF
│   ├── test_guide_model.py, test_guide_drawings.py, test_guide_lid.py, test_guide_document.py   # the model's added facts, the drawings, the lid, every string in its card
│   ├── test_guide_pages_*.py      # one file per group of guide pages (a to d)
│   ├── guide_support.py           # tools for testing one guide page
│   ├── pdf_support.py             # compares two PDFs once their streams are decoded
│   ├── test_bom.py                # the bill of materials and its PDF
│   ├── test_case.py               # the case generator, the printability checker and their outputs, without Blender
│   ├── test_documents_agree.py    # the Markdown documents and the bill of materials against the guide's model
│   ├── test_guide_markdown_refs.py   # every guide page the documents point to is the right one
│   ├── test_mitsi_*.py            # the signal library's port, against the saved original and the agent's module
│   ├── mitsi_support.py           # tools for the signal library's tests
│   ├── test_licence.py            # the licence files, the package metadata and what the wheel and sdist carry
│   ├── test_sources.py            # other people's web pages are linked, not kept; checks every link and every address
│   └── test_ac_control.py, test_webui_*.py   # agent, CLI, WebUI and end-to-end tests
├── docs/
│   ├── README.md                  # index of the hardware documents
│   ├── hardware/
│   │   ├── ac-control-soldering-and-setup-guide.pdf   # the illustrated guide, twenty-two pages, step by step
│   │   ├── ac-control-soldering-and-setup-guide.html  # standalone interactive guide and printable PDF
│   │   ├── generate_web_guide.py  # builds the offline guide (make web-guide)
│   │   ├── generate_guide_pdf.py  # its generator (make pdf-guide)
│   │   ├── cn105-wiring.md        # the written circuit reference
│   │   └── rpi-zero-setup-guide.md               # Pi setup on the desk, commissioning, remote updates
│   ├── bom/
│   │   ├── bill-of-materials.csv  # every part and tool for one controller (edited by hand)
│   │   ├── bill-of-materials.pdf  # the same, printable (make pdf-bom)
│   │   ├── generate_bom_pdf.py    # checks the CSV and writes the PDF
│   │   └── materials.csv          # the purchase record, in order quantities
│   └── references/
│       └── code/                  # unchanged copies of MiniSplitPi's code and the mitsi.py library (the tests run it as an oracle)
├── enclosure/
│   ├── README.md                  # what to print, the case's numbers, assembly, fixing it to the unit
│   ├── AGPL-3.0.txt               # the licence of Bambu Studio's presets inside the case's 3MF, and of nothing else
│   ├── generate_case.py           # Blender generator of the case (make case)
│   ├── export_bambu_project.py    # writes the Bambu Studio project (make bambu-project)
│   ├── check_printability.py      # checks both parts' geometry for printing without supports (make printability)
│   ├── slice_project.py           # slices the project with Bambu Studio's command line (make slice-check)
│   ├── render_pictures.py         # renders the README's two pictures (make case-pictures)
│   ├── generate_shell.py          # the Blender mesh helpers the case scripts import
│   └── output/case/               # case_base.stl, case_lid.stl, ac_control_case.3mf, case.blend, case-assembled.jpg, case-plate.jpg
├── deploy/                        # rpi-bootstrap.sh (Pi setup), systemd units, their tests and the Ubuntu VM guide
└── examples/ac-control-home/      # copy this to start your private ac-control-home repository
```

## Building the documents and the case

```bash
make web-guide       # regenerate the PDF, then the standalone HTML with the same illustrations
make pdf-guide       # regenerate docs/hardware/ac-control-soldering-and-setup-guide.pdf from generate_guide_pdf.py
make pdf-bom         # check docs/bom/bill-of-materials.csv and regenerate docs/bom/bill-of-materials.pdf
make case            # rebuild enclosure/output/case/case_base.stl, case_lid.stl and case.blend with headless Blender
make bambu-project   # run make case, then rebuild enclosure/output/case/ac_control_case.3mf
make case-pictures   # render enclosure/output/case/case-assembled.jpg and case-plate.jpg from the committed files
make printability    # check both parts' geometry: overhangs, bridges, walls, gaps and the H2C's build volume
make slice-check     # slice the project with Bambu Studio's command line, supports off and on, and read the G-code
```

- Run `make web-guide` after changing the guide, its web assets or the parts list. Commit the rebuilt HTML together with the sources and PDF.
- Both PDFs rebuild byte for byte, and the tests compare the committed PDFs with a fresh build, so commit a PDF together with the change that made it. A stale `__pycache__` folder under `docs/hardware/` or `docs/bom/` can make that comparison fail for no visible reason: delete it.
- `make case` and `make case-pictures` need Blender; set `BLENDER_BIN` if it is not at `/Applications/Blender.app/Contents/MacOS/Blender`. `make bambu-project` and `make slice-check` also need the Bambu Studio application at `/Applications/BambuStudio.app` (macOS). `make printability` needs only Python.
- Both STLs and both pictures rebuild byte for byte. `case.blend` and the 3MF change on every run (dates and identifiers), so commit them only when the geometry changed. Bambu Studio's command line leaves a `result.json` behind, so slice from a scratch folder.

More on the case, including the caliper checks to make on a real board before printing, is in [`enclosure/README.md`](enclosure/README.md).

---

## Using `ac-control` from your private `ac-control-home` repository

Both projects use Python 3.14, a `pyproject.toml`, and a project-local `.venv` managed by uv. Run `uv sync` and `make dev` in either project for development. `make dev` listens on `127.0.0.1:8000` and answers loopback sample units from a simulator. If uv chose a free-threaded 3.14 build for `.venv` (`uv run python -VV` shows `free-threading build`), rebuild it with `UV_PYTHON=3.14+gil uv sync --locked`; keep `.python-version` at `3.14`. The public project's `uv.lock` covers package development. The private project locks `ac-control[webui]` and its dependencies for deployment.

1. For a new home project, copy [the starter](examples/ac-control-home/) into a separate private repository. Its `pyproject.toml` installs `ac-control` from this repository's Git address. To run a build of your own instead (a fork, or changes not yet pushed), build a wheel with `uv build --wheel`, put it under `vendor/` in the private project and set its uv source to that relative wheel path.
2. In the private project, run `uv lock` and commit `uv.lock` alongside `pyproject.toml`, your service files, and your home YAML. Copy `.env.example` to `.env` on each host and set its secret key, allowed hosts, and SQLite path.
3. On Ubuntu, install Git, Make and uv, clone the private repo, configure `.env`, and run `make install-service` once as the deployment user. systemd runs `make start` from that checkout on each boot. The [Ubuntu setup guide](deploy/README.md) includes the commands.
4. Run `make update` on the VM to pull the private repo, restart the service, and check the dashboard. To deploy a newer `ac-control` from its Git address, run `uv lock --upgrade-package ac-control` in the private development checkout and commit and push `uv.lock`; when you use a wheel of your own, bump the version, rebuild the wheel into `vendor/`, update its path in `pyproject.toml`, run `uv lock`, and commit and push those files together.

---

## Common `Makefile` commands (`ac-control`)

```bash
make all              # ruff format, ruff check, ty and pytest
make bandit           # Bandit security scanner
make build            # build dist/ac_control-*.whl and the source archive
make pdf-guide        # regenerate the illustrated guide
make pdf-bom          # check the bill of materials and regenerate its PDF
make case             # rebuild the case's two STLs and its Blender scene
make bambu-project    # rebuild the case, then its Bambu Studio project
make printability     # check that both printed parts print without supports
make slice-check      # slice the case project with Bambu Studio's command line
make dev              # preview the WebUI on 127.0.0.1:8000 with examples/ac-control-home/ (simulated units)
make smoke            # check a running WebUI's dashboard, JavaScript and overview API (SMOKE_URL, 127.0.0.1:8000 by default)
make bootstrap-rpi RPI_HOST=pi@ac-living-room.lan   # set a freshly flashed Pi up, on the desk, on USB power
make deploy-rpi RPI_HOST=pi@ac-living-room.lan      # push the agent to a Pi over SSH and restart it
```

---

## Contributing

- Open an issue first. Every commit subject and pull-request title starts with `Issue #N: ` and that issue's number; [`commit-convention.yml`](.github/workflows/commit-convention.yml) fails the check otherwise.
- Run `make all && make bandit` before you push. CI runs the same checks, builds the package, installs the starter home service on Ubuntu and runs the Pi agent's tests on Python 3.11 and 3.13.
- The two PDFs and the case files are generated. Change `generate_guide_pdf.py`, `bill-of-materials.csv` or the scripts in `enclosure/`, rebuild with the `make` targets listed above and commit the output with the change; the tests compare each committed PDF with a fresh build.
- Tests type the values they expect as literals; never work an expected value out with the code under test.
- Notes for coding agents (`AGENTS.md`, `CLAUDE.md`) are ignored on purpose; keep them out of commits.

---

## Licence

Licensed under the MIT License — see the [LICENSE](LICENSE) file. That covers this project's own work: the code, the
documents and drawings, and the printed case.

Some files are other people's work and keep their own terms. The `ac_control.mitsi` package is a port of Hadley Rich's
`mitsi.py` and stays under its BSD 2-Clause License, whose text ships with it
([`src/ac_control/mitsi/LICENSE`](src/ac_control/mitsi/LICENSE)); the package metadata therefore states
`MIT AND BSD-2-Clause`. [`docs/references/`](docs/references/) holds saved copies of other projects' code (MIT and
BSD 2-Clause, with their licence files beside them); the web pages this build draws on are linked, not copied
([`docs/README.md`](docs/README.md#sources)); the case's Bambu Studio project carries Bambu Studio's printer, process
and filament presets, under the GNU Affero General Public License 3.0, whose text is in
[`enclosure/AGPL-3.0.txt`](enclosure/AGPL-3.0.txt) and covers those presets only; and the protocol tests check against
frames recorded by MitsubishiCN105ESPHome (BSD 2-Clause) and by running SwiCago/HeatPump's library.
[`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md) lists each of them and credits the projects the protocol knowledge
comes from.

Mitsubishi Electric, Raspberry Pi and the other product names here are trademarks of their owners. This project is
not affiliated with or endorsed by any of them.
