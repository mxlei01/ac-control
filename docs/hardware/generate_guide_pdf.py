"""Generate the illustrated build guide of the ac-control controller, which is powered from the indoor unit's CN105.

The guide has 22 pages in linear bench order, one physical step per page without cross-page jumps. This file has three
parts, in this order:

1. The data model: every hole, pin, colour, voltage, length, check, command and page title the pages print, as
   named data. No page types one of these into a sentence by hand; cross-references come from `GUIDE_PAGES`.
2. The shared drawing helpers: page frame, cards, text with wrapping and fit checks, notes, numbered steps, tables,
   the interface board from the top and from below, the two modules, the case plan and the enlarged Pi header.
3. One block per page, in page order: the page's own helpers, named `_pageN_...`, directly above its
   `_draw_page_N`.

`tests/test_guide_pdf.py` checks the model against the build specification and the case generator;
`tests/guide_support.py` has the tools to test one page. The build specification is the design brief this guide was
first written from, with its review rounds; it is not published, and the SPEC_* literals in the tests are its record.

"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import NamedTuple, TypeAlias

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

Point: TypeAlias = tuple[float, float]
Box: TypeAlias = tuple[float, float, float, float]

PAGE_W: float = letter[0]  # 612 pt
PAGE_H: float = letter[1]  # 792 pt
MARGIN: float = 32.0
HEADER_H: float = 64.0
# The first card starts 14 pt under the header band and the last ends 14 pt above the footer rule.
CONTENT_TOP: float = PAGE_H - HEADER_H - 14.0
CONTENT_BOTTOM: float = 42.0
CARD_TITLE_H: float = 22.0
INCH: float = 25.4
# Body text is never smaller than 7.5 pt. Labels inside drawings may be smaller, but never below LABEL_SIZE_MIN.
MIN_BODY_SIZE: float = 7.5
BODY_SIZE: float = 7.6
LABEL_SIZE: float = 6.6
LABEL_SIZE_MIN: float = 6.0

INK: str = "#0f172a"
MUTED: str = "#475569"
RULE: str = "#cbd5e1"
TEAL: str = "#0f766e"
STOP: str = "#b91c1c"
CARD_FILL: str = "#f8fafc"
BOARD_FILL: str = "#1f2937"
PAD_FILL: str = "#d6c27a"
HOLE_FILL: str = "#0b1220"
CASING: str = "#0f172a"
LINK_COLOUR: str = "#6b7280"
RESISTOR_COLOUR: str = "#92400e"
LED_COLOUR: str = "#dc2626"
# Fills of the posts in the case plan; the pages' legends draw their posts with the same fills.
LID_BOSS_FILL: str = "#cbd5e1"
PI_POST_FILL: str = "#99f6e4"
BOARD_POST_FILL: str = "#fde68a"
REST_FILL: str = "#e5e7eb"


class MiniBoard(NamedTuple):
    """ElectroCookie mini solderable breadboard, in mm, from ElectroCookie's dimension drawing.

    Nobody has measured a real board for this project yet. `enclosure/generate_case.py` copies the same values into
    its `MINI_*` constants and `tests/test_guide_pdf.py` ties the two together.

    Attributes:
        length: Outline along the numbered rows (X in the case).
        width: Outline across columns A to J (Y in the case).
        thickness: Board thickness, assumed because ElectroCookie states none.
        pitch: Hole pitch along a row and across a half.
        rows: Number of numbered rows.
        gap: Centre distance between columns E and F.
        hole_diameter: Plated hole diameter.
        center_hole_span: Centre distance of the two screw holes level with rows 1 and 17.
        center_hole_diameter: Diameter of those two holes.
        corner_hole_span_x: Corner-hole centre distance along the rows.
        corner_hole_span_y: Corner-hole centre distance across the board.
        corner_hole_diameter: Diameter of the four corner holes.
        post_diameter: Diameter of the case's two screw posts and four rests under the board.

    """

    length: float
    width: float
    thickness: float
    pitch: float
    rows: int
    gap: float
    hole_diameter: float
    center_hole_span: float
    center_hole_diameter: float
    corner_hole_span_x: float
    corner_hole_span_y: float
    corner_hole_diameter: float
    post_diameter: float


MINI_BOARD: MiniBoard = MiniBoard(
    length=2.0 * INCH,
    width=1.5 * INCH,
    thickness=1.6,
    pitch=0.1 * INCH,
    rows=17,
    gap=0.3 * INCH,
    hole_diameter=1.2,
    center_hole_span=1.6 * INCH,
    center_hole_diameter=3.2,
    corner_hole_span_x=1.75 * INCH,
    corner_hole_span_y=1.25 * INCH,
    corner_hole_diameter=2.2,
    post_diameter=5.5,
)
# How far a real board's holes may be from the drawing's: about what the clearance of an M2.5 screw in the board's
# 3.2 mm hole takes up. Further out, the case's posts do not meet the board's holes.
BOARD_TOLERANCE: float = 0.3
BOARD_COLUMNS: str = "ABCDEFGHIJ"
# Rows 1 and 17 lie beside the two board screws and row 2 is not needed: these three rows carry nothing.
EMPTY_ROWS: tuple[int, ...] = (1, 2, 17)


def split_hole(hole: str) -> tuple[str, int]:
    """Split a hole name into its column letter and row number.

    Args:
        hole: Hole name such as `E12`.

    Returns:
        The column letter and the row number.

    Raises:
        ValueError: If the name is not a column A-J followed by a row 1-17.

    """
    column, row = hole[:1], hole[1:]
    if column not in BOARD_COLUMNS or not row.isdigit() or not 1 <= int(row) <= MINI_BOARD.rows:
        raise ValueError(f"Not a hole of the mini board: {hole!r}")
    return column, int(row)


def row_x(row: int) -> float:
    """Give the position of a row along the board.

    Args:
        row: Row number, 1 to 17.

    Returns:
        Millimetres from the board centre, row 1 at -X.

    """
    return (row - (MINI_BOARD.rows + 1) / 2) * MINI_BOARD.pitch


def hole_mm(hole: str) -> Point:
    """Locate a hole in board millimetres: component side up, row 1 at -X, column A at -Y.

    Args:
        hole: Hole name such as `E12`.

    Returns:
        X along the rows and Y across them, from the board centre.

    """
    column, row = split_hole(hole)
    index: int = BOARD_COLUMNS.index(column)
    # Columns step by one pitch within a half; E and F are one gap apart across the centre line.
    half_gap: float = (MINI_BOARD.gap - MINI_BOARD.pitch) / 2
    across: float = (index - 4.5) * MINI_BOARD.pitch + (half_gap if index >= 5 else -half_gap)
    return row_x(row), across


def strip_of(hole: str) -> tuple[int, str]:
    """Name the copper strip a hole belongs to: each row joins A-E and, separately, F-J.

    Args:
        hole: Hole name.

    Returns:
        The row and `A-E` or `F-J`.

    """
    column, row = split_hole(hole)
    return row, "F-J" if BOARD_COLUMNS.index(column) >= 5 else "A-E"


class Pad(NamedTuple):
    """One pad of a module, in the module's own top view (labels up, x right, y up, mm from its lower left corner).

    Attributes:
        key: Unique name, used in terminal names such as `LLC.GND_LV`.
        label: What the module's silkscreen prints beside it.
        x: X in mm.
        y: Y in mm.

    """

    key: str
    label: str
    x: float
    y: float


class Module(NamedTuple):
    """A breakout board that sits on pin headers on the interface board.

    The pad positions come from the makers' Eagle board files (SparkFun BOB-12009, Adafruit MPM3610).

    Attributes:
        key: Prefix of its terminal names, `LLC` or `BUCK`.
        name: What the guide calls it.
        product: Maker and part number.
        length: Outline along its own x in mm.
        width: Outline along its own y in mm.
        height: Height of its top above the interface board when it sits on its header, in mm.
        colour: Board colour in the drawings.
        pads: Every pad.
        facts: Short facts page 3 prints, as format strings: `module_facts` fills in `{length}` and `{width}` from
            these fields and `{pitch}` (the pad pitch) and `{rows}` (from the first row of pads to the last) from
            the pads.

    """

    key: str
    name: str
    product: str
    length: float
    width: float
    height: float
    colour: str
    pads: tuple[Pad, ...]
    facts: tuple[str, ...]


def _pad_row(keys: tuple[str, ...], labels: tuple[str, ...], y: float) -> tuple[Pad, ...]:
    """Build a row of pads 2.54 mm apart, the first 1.27 mm in from the module's left edge.

    Args:
        keys: Pad keys, left to right.
        labels: Printed labels, left to right.
        y: Y of the row in the module's own view.

    Returns:
        The pads.

    """
    return tuple(
        Pad(key, label, 1.27 + index * MINI_BOARD.pitch, y)
        for index, (key, label) in enumerate(zip(keys, labels, strict=True))
    )


LEVEL_CONVERTER: Module = Module(
    key="LLC",
    name="level converter",
    product="SparkFun BOB-12009",
    length=15.24,
    width=12.70,
    height=5.3,
    colour="#b91c1c",
    pads=(
        *_pad_row(("LV1", "LV2", "LV", "GND_LV", "LV3", "LV4"), ("LV1", "LV2", "LV", "GND", "LV3", "LV4"), 1.27),
        *_pad_row(("HV1", "HV2", "HV", "GND_HV", "HV3", "HV4"), ("HV1", "HV2", "HV", "GND", "HV3", "HV4"), 11.43),
    ),
    facts=(
        "Bidirectional, four channels; two are used (TX and RX).",
        "About {length:.1f} x {width:.1f} mm; the layout also clears the product page's 16.05 x 13.33 mm.",
        "Rows of six pads {rows:g} mm apart; the two GND pads are joined on the board.",
        "No header included: it needs two 6-pin pieces of {pitch:g} mm male header strip.",
    ),
)
BUCK_CONVERTER: Module = Module(
    key="BUCK",
    name="buck converter",
    product="Adafruit 4739 (MPM3610, 5 V)",
    length=10.16,
    width=17.145,
    height=5.7,
    colour="#4c1d95",
    pads=_pad_row(("GND", "5V", "Vin", "En"), ("GND", "5V", "Vin", "En"), 2.54),
    facts=(
        "6 to 21 V in, 5.07 V out (calculated from its feedback resistors), 1.2 A.",
        "{length:g} x {width:g} mm; four pads in a row at one short edge, {pitch:g} mm apart.",
        "En is pulled up on the board, so the converter is on: solder its pin for support and join nothing to it.",
        "Adafruit includes a pin header strip, not soldered.",
    ),
)


def module_facts(module: Module) -> tuple[str, ...]:
    """Write a module's facts, with its outline, pad pitch and row distance worked out from its fields.

    Args:
        module: The module.

    Returns:
        The facts, in order.

    """
    xs: list[float] = sorted({pad.x for pad in module.pads})
    ys: list[float] = sorted({pad.y for pad in module.pads})
    values: dict[str, float] = {
        "length": module.length,
        "width": module.width,
        "pitch": round(xs[1] - xs[0], 3),
        "rows": round(ys[-1] - ys[0], 3),
    }
    return tuple(fact.format(**values) for fact in module.facts)


class ModulePlacement(NamedTuple):
    """Where a module's pads go on the interface board.

    Attributes:
        module: The module.
        holes: `(pad key, hole)` for every pad.

    """

    module: Module
    holes: tuple[tuple[str, str], ...]


class PiWire(NamedTuple):
    """One of the wires from the board to the Pi header, cut to its length from one end of a female-to-female jumper.

    The female end plugs onto the Pi pin and the cut end is soldered into the board; the rest of the jumper is left
    over.

    Attributes:
        pin: Physical Pi header pin its female end plugs onto.
        signal: What that pin carries.
        hole: Board hole its cut end is soldered into.
        colour: Jumper colour; none is red, yellow or white, the cable's colours.
        colour_hex: That colour in the drawings.
        cut_length: Millimetres from the end of the female housing to the cut end.
        via: Board-mm points the wire passes on the board before it runs straight to the column-A edge.

    """

    pin: int
    signal: str
    hole: str
    colour: str
    colour_hex: str
    cut_length: float
    via: tuple[Point, ...]


class CableCore(NamedTuple):
    """One core of the CN105 cable, from the jacket end to its board hole.

    The route, in board mm: from the hole to `lane`, along the lane to `turn_x`, along `turn_x` to `exit_y` and
    along `exit_y` to the jacket end beyond the row-17 end of the board.

    Attributes:
        pin: CN105 pin, which is also its cavity in the PA plug.
        hole: Board hole the core is soldered into.
        free_length: Core length out of the jacket, in mm.
        exit_y: Board-mm Y where it leaves the jacket's end.
        turn_x: Board-mm X where it turns at the row-17 end.
        lane: Board-mm Y of the run along the board to its hole's row.

    """

    pin: int
    hole: str
    free_length: float
    exit_y: float
    turn_x: float
    lane: float


class BoardLayout(NamedTuple):
    """Everything on the interface board, by hole.

    Attributes:
        level_converter: The level converter's pads.
        buck: The buck converter's pads.
        resistor: R1's two holes; the first is on the Pi pin 11 strip.
        led_anode: The LED's anode hole (round side of the rim).
        led_cathode: The LED's cathode hole (flat side of the rim).
        link: The insulated link's two holes.
        pi_wires: The seven wires to the Pi, in soldering order.
        cores: The five cable cores, in soldering order.

    """

    level_converter: ModulePlacement
    buck: ModulePlacement
    resistor: tuple[str, str]
    led_anode: str
    led_cathode: str
    link: tuple[str, str]
    pi_wires: tuple[PiWire, ...]
    cores: tuple[CableCore, ...]


BOARD_LAYOUT: BoardLayout = BoardLayout(
    level_converter=ModulePlacement(
        LEVEL_CONVERTER,
        (
            ("LV1", "D3"),
            ("LV2", "D4"),
            ("LV", "D5"),
            ("GND_LV", "D6"),
            ("LV3", "D7"),
            ("LV4", "D8"),
            ("HV1", "F3"),
            ("HV2", "F4"),
            ("HV", "F5"),
            ("GND_HV", "F6"),
            ("HV3", "F7"),
            ("HV4", "F8"),
        ),
    ),
    buck=ModulePlacement(BUCK_CONVERTER, (("GND", "E10"), ("5V", "E11"), ("Vin", "E12"), ("En", "E13"))),
    resistor=("J9", "J15"),
    led_anode="H15",
    led_cathode="H16",
    link=("B6", "B10"),
    # Cuts include the female housing and the stripped end that goes through the board.
    # No wire to the Pi is red, yellow or white: those colours belong to the cable's cores, and the red +12 V core
    # lands one row from the Pi's 5 V wire.
    pi_wires=(
        PiWire(8, "GPIO14 (TXD)", "A3", "blue", "#2563eb", 65.0, ()),
        PiWire(10, "GPIO15 (RXD)", "A4", "green", "#16a34a", 65.0, ()),
        PiWire(1, "3.3 V", "A5", "purple", "#7c3aed", 75.0, ()),
        PiWire(6, "GND", "A10", "black", "#111827", 85.0, ()),
        PiWire(4, "5 V", "A11", "orange", "#f97316", 85.0, ()),
        PiWire(11, "GPIO17", "I9", "grey", "#6b7280", 100.0, ()),
        # Pin 9's wire crosses from J16 to row 14, between the buck and the LED, and runs down it.
        PiWire(9, "GND", "J16", "brown", "#854d0e", 125.0, ((row_x(14), 16.4),)),
    ),
    # Black and red run on the board between columns B and C and between C and D; yellow, white and blue go round
    # the row-17 end and along the column-J edge, off the board, so they never cross the +12 V strip.
    cores=(
        CableCore(2, "C10", 55.0, -14.2, 24.2, -10.16),
        CableCore(1, "C12", 55.0, -13.6, 24.8, -7.62),
        CableCore(3, "J5", 105.0, -13.0, 25.9, 19.6),
        CableCore(4, "H4", 105.0, -12.4, 26.6, 20.3),
        CableCore(5, "J3", 105.0, -11.8, 27.3, 21.0),
    ),
)


class Cn105Pin(NamedTuple):
    """One pin of CN105, the indoor unit's red five-pin connector, and the cable core on it.

    Attributes:
        pin: Pin number, also the cavity of the PA plug.
        signal: Short name, such as `+12 V`.
        meaning: What it is.
        core: Colour of the cable core (Tensility 30-01283).
        core_hex: That colour in the drawings.
        net: Net at the board end of this core (downstream of F1 for pin 1).

    """

    pin: int
    signal: str
    meaning: str
    core: str
    core_hex: str
    net: str


CN105_PINS: tuple[Cn105Pin, ...] = (
    Cn105Pin(1, "+12 V", "12 V supply", "red", "#dc2626", "VIN"),
    Cn105Pin(2, "GND", "ground", "black", "#111827", "GND"),
    Cn105Pin(3, "+5 V", "5 V supply", "yellow", "#eab308", "5V_HV"),
    Cn105Pin(4, "TX", "data from the unit", "white", "#ffffff", "UNIT_TX"),
    Cn105Pin(5, "RX", "data into the unit", "blue", "#2563eb", "UNIT_RX"),
)


class Net(NamedTuple):
    """One net of the installed circuit with the inline fuse.

    Attributes:
        name: Net name.
        terminals: Its terminals, such as `CN105.1` or `BUCK.Vin`.
        colour: The colour of the real wire that carries it, which the schematic uses too.
        description: What it carries.

    """

    name: str
    terminals: tuple[str, ...]
    colour: str
    description: str


# Every net has the colour of the real wire that carries it, so the schematic, the board drawings and the parts
# on the table agree: the cable's cores (red, black, yellow, white, blue) and the wires to the Pi (orange, purple,
# green, blue, grey, brown, black). MiniSplitPi's drawing differs in three places: it draws the unit's TX line green
# on both sides of the level converter (this cable has no green core, so that core is white), 3.3 V pink, and the
# LED's lines pink (pin 11) and black (pin 9).
FUSE_NAME: str = "F1"
FUSE_INPUT: str = f"{FUSE_NAME}.in"
FUSE_OUTPUT: str = f"{FUSE_NAME}.out"
NETLIST: tuple[Net, ...] = (
    Net("12V_IN", ("CN105.1", FUSE_INPUT), "#dc2626", "Short unfused lead at the plug"),
    Net("VIN", (FUSE_OUTPUT, "BUCK.Vin"), "#dc2626", "Fused 12 V feed to the buck converter"),
    Net("5V_PI", ("BUCK.5V", "PI.4"), "#f97316", "5 V from the buck converter to the Pi"),
    Net("GND", ("CN105.2", "BUCK.GND", "LLC.GND_LV", "LLC.GND_HV", "PI.6"), "#111827", "ground"),
    Net("5V_HV", ("CN105.3", "LLC.HV"), "#eab308", "the unit's 5 V, the level converter's high side"),
    Net("3V3", ("PI.1", "LLC.LV"), "#7c3aed", "the Pi's 3.3 V, the level converter's low side"),
    Net("UNIT_TX", ("CN105.4", "LLC.HV2"), "#ffffff", "data from the unit, 5 V side"),
    Net("PI_RX", ("LLC.LV2", "PI.10"), "#16a34a", "data from the unit, 3.3 V side"),
    Net("PI_TX", ("PI.8", "LLC.LV1"), "#2563eb", "data into the unit, 3.3 V side"),
    Net("UNIT_RX", ("LLC.HV1", "CN105.5"), "#2563eb", "data into the unit, 5 V side"),
    Net("LED_DRIVE", ("PI.11", "R1.a"), "#6b7280", "GPIO17 to R1"),
    Net("LED_MID", ("R1.b", "LED.A"), "#6b7280", "R1 to the LED's anode"),
    Net("LED_RETURN", ("LED.K", "PI.9"), "#854d0e", "the LED's cathode to ground at Pi pin 9"),
)
# Pads left unconnected on purpose: the buck's En (pulled up on the board) and the two spare channels.
UNCONNECTED: tuple[str, ...] = ("BUCK.En", "LLC.HV3", "LLC.HV4", "LLC.LV3", "LLC.LV4")
UART_SHORT: str = "2400 8E1"
UART_SETTINGS: str = "2400 baud, 8 data bits, even parity, 1 stop bit"
UART_DEVICE: str = "/dev/serial0"
# The agent's serial speed (src/ac_control/rpi_agent/server.py, --baud): 2400 by default, set in its systemd unit; 9600
# only for an indoor unit that answers only there. Public reports put the MSZ-GL family at 2400.
UART_SPEED_VARIABLE: str = "RPI_AGENT_BAUD"
UART_DEFAULT_SPEED: int = 2400
UART_OTHER_SPEED: int = 9600
# The file the agent's systemd unit reads at each start when it exists (EnvironmentFile=-/etc/default/ac-rpi-agent).
# A speed written there overrides the unit's own 2400 without an editor, a drop-in or a daemon-reload, and it is kept
# on the Pi's card, so a re-flashed or replacement Pi starts at 2400 again.
AGENT_SETTINGS_FILE: str = "/etc/default/ac-rpi-agent"
# The agent answers HTTP only once it has opened the port and tried the handshake (a few seconds after a restart).
AGENT_START_WAIT: float = 10.0


class LedPart(NamedTuple):
    """The status LED.

    Attributes:
        product: Maker and part number.
        description: What it is.
        rim_diameter: Rim diameter in mm.
        lead_spacing: Lead spacing in mm.
        diode_reading: The meter's diode-test reading across it, low and high, in V.
        height: Height from the underside of its rim to its tip, at most, in mm.
        viewing_angle: Its viewing angle in degrees: the full width of the cone inside which it is at least half as
            bright as straight on. A diffused LED also gives some light outside it.

    """

    product: str
    description: str
    rim_diameter: float
    lead_spacing: float
    diode_reading: tuple[float, float]
    height: float
    viewing_angle: float


# The rim (".230 (5.84)"), the lead spacing (".100 (2.54)") and the height, at most 8.89 mm (".350 (8.89)") from the
# underside of the rim to the tip, are from the drawing in the datasheet DigiKey links for this part,
# https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/2654/MVxx53%2C4A%2C_MV6x53%280%29%281%2CA%29.pdf
# (the case generator uses the same height), and the viewing angle, 24°, is from its table. DigiKey's page of the part,
# https://www.digikey.com/en/products/detail/everlight-electronics-co-ltd/MV5754A/2675612, gives the same height and
# angle ("Height (Max) 8.89mm", "Viewing Angle 24°") and does not say where the height is measured from.
LED_PART: LedPart = LedPart("Everlight MV5754A", "5 mm red diffused LED", 5.84, 2.54, (1.6, 1.9), 8.89, 24.0)
# The datasheet DigiKey links for this part: "All devices are available with cathode long as MV5X5X, or with anode
# long as MV6X5X". On the MV5754A the longer lead is the cathode, so the guide goes by the flat, never by lead length.
LED_FLAT: str = "The flat on the rim marks the cathode (-)."
LED_LEAD_LENGTH: str = "Do not go by lead length: on this LED the longer lead is the cathode."
LED_POLARITY: str = (
    f"{LED_FLAT} Go by the flat and confirm with the meter's diode test before soldering. {LED_LEAD_LENGTH}"
)
# Where the long-cathode claim comes from, for the page that explains the LED. That datasheet is a Fairchild
# Semiconductor document, not one of Everlight's, so the page names it by where a reader finds it.
LED_LEAD_SOURCE: str = 'The datasheet DigiKey links: "cathode long as MV5X5X".'
# If the meter's diode test cannot light a red LED it reads open both ways; then the flat decides. A reversed LED
# sees at most the Pi's 3.3 V backwards through R1, so it only stays dark in the LED test.
LED_NO_READING: str = (
    "Open both ways: the meter cannot light it; go by the flat. A reversed LED is unharmed, only dark in the LED test."
)
# The LED sits low: the underside of its rim stands this far above the board (the case generator's
# LED_RIM_ABOVE_BOARD), so that the joints' heat stays off its body and its short bare legs stay well clear of the
# buck. The 2 mm is ordinary practice, not a figure from the datasheet DigiKey links, which gives only a solder-dip
# rating (260 °C for 5 s, no closer than 1.6 mm to the body). Its tip is then about 12 mm under the lid
# (`led_tip_gap`), and the brightest part of its narrow beam passes through the lid's opening (`led_beam_radius`), so
# it is seen by looking straight into the opening (`led_seen`).
LED_RIM_ABOVE_BOARD: float = 2.0
# How the LED is seen once the lid is on, in the words of every page that says so. It is not promised from the side.
LED_LOOK: str = "look straight into the opening"
# Which way up the buck goes: its parts and pad labels are on one side (specification section 1.4: component side up,
# pads nearest you, GND 5V Vin En from left to right).
BUCK_FACE: str = "component side (the converter chip) up"
# The link is one core of a piece cut off the end of the cable as bought (page 8 measures the run later), or any
# insulated hook-up wire. Its holes are four rows (10.16 mm) apart: about this much insulation lies flat between them,
# and the bare ends go down through the holes and are trimmed once soldered.
LINK_OFFCUT: float = 25.0
# What the link is made of. It is soldered on page 8, before page 10 measures and cuts the cable, so a core for it
# comes off the cable as bought (the cold read of round 3).
LINK_WIRE: str = "insulated hook-up wire, or a core cut off the cable as bought"
LINK_INSULATION: float = 9.0
# Each bare end of the link before it is soldered and trimmed: (25 - 9) / 2 = 8 mm.
LINK_BARE_END: float = (LINK_OFFCUT - LINK_INSULATION) / 2
# How to solder, for every joint: ordinary practice for 0.5 to 0.8 mm rosin-core solder, not a figure from the LED's
# datasheet (the one DigiKey links), which gives only a solder-dip rating: 260 °C for 5 s, no closer than 1.6 mm to
# the body.
SOLDERING_CARE: str = "Wear eye protection; iron at 330 to 370 °C, 2 to 3 s a joint; desoldering braid clears a bridge."


class ResistorPart(NamedTuple):
    """R1, the LED's series resistor.

    Attributes:
        product: Maker and part number.
        value: Its value as printed.
        bands: Colour bands, `(name, hex)`, from the end nearest a band.
        body_length: Body length in mm.
        body_diameter: Largest body diameter in mm.

    """

    product: str
    value: str
    bands: tuple[tuple[str, str], ...]
    body_length: float
    body_diameter: float


RESISTOR_PART: ResistorPart = ResistorPart(
    "YAGEO CFR-25JB-52-1K, 1/4 W",
    "1 kOhm",
    (("brown", "#854d0e"), ("black", "#171717"), ("red", "#b91c1c"), ("gold", "#ad8430")),
    6.3,
    2.6,
)


class CableFacts(NamedTuple):
    """The CN105 cable and its plug.

    Attributes:
        product: Cable maker and part number.
        cores: Number of cores.
        awg: Core gauge.
        jacket: Jacket diameter in mm.
        jacket_tolerance: Jacket tolerance in mm.
        spare_length: Length added to the measured run from CN105 to the case, in mm.
        housing: PA plug housing.
        contact: Crimp socket contact.
        test_header: Mating header for probing the plug.
        jacket_strip: Jacket stripped back at the board end, in mm.
        core_strip: Insulation stripped at the board end of each core and Pi wire, in mm.
        crimp_strip: Core insulation stripped for a crimp contact, low and high, in mm.
        crimp_height: JST crimp height in mm.
        crimp_height_tolerance: Its tolerance in mm.
        pull_force: JST's minimum pull-out force in N.
        fallback: Factory-crimped leads if crimping fails.

    """

    product: str
    cores: int
    awg: int
    jacket: float
    jacket_tolerance: float
    spare_length: float
    housing: str
    contact: str
    test_header: str
    jacket_strip: float
    core_strip: float
    crimp_strip: tuple[float, float]
    crimp_height: float
    crimp_height_tolerance: float
    pull_force: float
    fallback: str


CABLE: CableFacts = CableFacts(
    product="Tensility 30-01283",
    cores=5,
    awg=26,
    jacket=4.8,
    jacket_tolerance=0.3,
    spare_length=150.0,
    housing="JST PAP-05V-S",
    contact="JST SPHD-002T-P0.5",
    test_header="JST B05B-PASK",
    jacket_strip=110.0,
    core_strip=3.0,
    crimp_strip=(2.0, 2.1),
    crimp_height=0.60,
    crimp_height_tolerance=0.05,
    pull_force=20.0,
    fallback="JST APAPA22K305 factory-crimped PA leads (DigiKey 455-3086-ND): three cut in half give six pigtails",
)
# A scrap piece of the cable, cut with it on page 10, for the practice crimps and pull tests of page 11: five cores
# give room for several tries each.
PRACTICE_SCRAP: float = 150.0


def pull_test_kg() -> float:
    """Give the mass to hang for the pull test: JST's minimum force, rounded up to the next 0.1 kg.

    Rounding up keeps the test at or above the minimum: 2.0 kg would pull with only 19.6 N against 20 N.

    Returns:
        Kilograms, such as 2.1.

    """
    return math.ceil(CABLE.pull_force / 9.81 * 10) / 10


def pull_test_mass() -> str:
    """Say what to hang for the pull test so that it pulls at least JST's minimum force.

    Returns:
        The mass, such as `2.1 kg`.

    """
    return f"{pull_test_kg():g} kg"


class PiBoard(NamedTuple):
    """The Raspberry Pi as the case holds it.

    Attributes:
        model: Model name.
        length: Board length in mm.
        width: Board width in mm.
        header_inset: Distance from the header's centre line to the board's long edge, in mm.
        pcb: Board thickness in mm.
        header_base: Height of the header's plastic base above the board, in mm.

    """

    model: str
    length: float
    width: float
    header_inset: float
    pcb: float
    header_base: float


PI_BOARD: PiBoard = PiBoard("Raspberry Pi Zero 2 W", 65.0, 30.0, 3.5, 1.6, 2.5)
# The Pi's header: 40 pins in two rows of 20.
PI_HEADER_PINS: int = 40
PI_HEADER: str = f"2x{PI_HEADER_PINS // 2}"
HEADER_PITCH: float = 0.1 * INCH
# Assumed for the wire runs, not measured: a DuPont female housing is about 14 mm long, and a jumper wire bends
# over the top of its housing with about a 3 mm radius on its way down to the board.
JUMPER_HOUSING: float = 14.0
WIRE_BEND: float = 3.0
# Minimum slack between the board and the female housing or cable jacket, excluding both terminations.
WIRE_MARGIN: float = 15.0
CORE_MARGIN: float = 10.0


class CaseGeometry(NamedTuple):
    """The printed case, in mm, copied from `enclosure/generate_case.py` (which needs Blender, so it is not imported).

    Coordinates are from the case centre, seen from above: the cable slot in the +X wall, the Pi at -Y and the board
    at +Y, row 1 at -X. Heights are from the print bed. `tests/test_guide_pdf.py` compares every field with the
    case generator.

    Attributes:
        length: Outside length in X.
        width: Outside width in Y.
        corner: Setback of the outer corner chamfers.
        inner_corner: Setback of the cavity's corner chamfers.
        wall: Wall thickness.
        floor: Floor thickness.
        tray_height: Height of the base.
        lid: Thickness of the lid.
        lid_screw_x: X offset of the four lid screws.
        lid_screw_y: Y offset of the four lid screws.
        lid_boss_diameter: Diameter of the four lid-screw bosses.
        screw_clearance_radius: Radius of the lid's screw clearance holes.
        pilot_diameter: Diameter of the printed pilot holes to tap M2.5.
        pi_y: Y of the Pi's centre.
        pi_post_x: X offset of the four Pi posts.
        pi_post_dy: Y offset of the Pi posts from `pi_y`.
        pi_post_diameter: Diameter of the Pi posts.
        pi_post_top: Height of the Pi posts' tops.
        board_y: Y of the interface board's centre.
        board_post_top: Height of the board's posts and rests.
        led_opening: Diameter of the lid's one round opening, straight above the LED (`led_opening_centre`). The lid
            is otherwise closed.
        vent_xs: X of the lid's vents over the Pi.
        vent_width: Vent width in X.
        vent_length: Vent length in Y.
        tie_x: X of the floor tie's two slots.
        tie_y: Y of the cable's centre line through the tie.
        tie_span: Centre distance of the two slots across the cable, in Y.
        tie_slot: Size of each slot, along the cable (X) and across it (Y).
        tie_groove_side: Height of the straight sides of the groove under the floor that joins the slots; above them
            its sides slope in at 45 degrees.
        tie_groove_top: Width of the groove's flat top.
        tie_groove_depth: Height of the groove's flat top above the bed.
        cable_slot_width: Width of the cable slot in the +X wall.
        cable_slot_y: Y of the cable slot's centre.
        cable_slot_bottom: Height of the slot's round bottom.

    """

    length: float
    width: float
    corner: float
    inner_corner: float
    wall: float
    floor: float
    tray_height: float
    lid: float
    lid_screw_x: float
    lid_screw_y: float
    lid_boss_diameter: float
    screw_clearance_radius: float
    pilot_diameter: float
    pi_y: float
    pi_post_x: float
    pi_post_dy: float
    pi_post_diameter: float
    pi_post_top: float
    board_y: float
    board_post_top: float
    led_opening: float
    vent_xs: tuple[float, ...]
    vent_width: float
    vent_length: float
    tie_x: float
    tie_y: float
    tie_span: float
    tie_slot: tuple[float, float]
    tie_groove_side: float
    tie_groove_top: float
    tie_groove_depth: float
    cable_slot_width: float
    cable_slot_y: float
    cable_slot_bottom: float


CASE: CaseGeometry = CaseGeometry(
    length=84.0,
    width=82.0,
    corner=3.6,
    inner_corner=2.2,
    wall=2.4,
    floor=3.2,
    tray_height=35.6,
    lid=2.4,
    lid_screw_x=37.0,
    lid_screw_y=36.4,
    lid_boss_diameter=7.0,
    screw_clearance_radius=1.5,
    pilot_diameter=2.1,
    pi_y=-21.5,
    pi_post_x=29.0,
    pi_post_dy=11.5,
    pi_post_diameter=5.5,
    pi_post_top=7.8,
    board_y=17.0,
    board_post_top=11.0,
    led_opening=8.0,
    vent_xs=(-18.0, -12.0, -6.0, 0.0, 6.0, 12.0, 18.0),
    vent_width=2.3,
    vent_length=19.0,
    tie_x=30.7,
    tie_y=4.0,
    tie_span=8.4,
    tie_slot=(3.6, 2.8),
    tie_groove_side=0.75,
    tie_groove_top=0.4,
    tie_groove_depth=2.35,
    cable_slot_width=5.4,
    cable_slot_y=4.0,
    cable_slot_bottom=3.6,
)
# Specification section 6: the floor tie takes a cable tie up to this wide, closed round the jacket. Pulled up into the
# groove under the floor, a tie this wide and thick rests with its edges on the groove's slopes and stays inside the
# bottom face (`tie_clearance`); its loop round the jacket takes about 25 mm, so any tie this long or longer has
# plenty to pull on.
CABLE_TIE_WIDTH: float = 2.5
CABLE_TIE_THICKNESS: float = 1.1
CABLE_TIE_MIN_LENGTH: float = 100.0
# Which way round the lid goes: its four screw holes also fit it turned half a turn or turned over, but only this way
# puts the opening over the LED. Every page that puts the lid on prints this.
LID_WAY_ROUND: str = "vents over the Pi, opening over the LED"
# The lid is printed outer face down, so the face that lay on the textured plate is its outside. The four screw holes
# also take it turned over, which puts the opening over the board's other end.
LID_OUTER_FACE: str = "the face printed on the plate outside"
# With the lid on, the readings' probe holes are covered, so the lid goes on last, after the readings with the Pi
# running (specification 2.1), and any later reading takes it off again with the power off.
LID_LAST: str = "The lid goes on last: once it is on, it covers every hole the readings use."
# Which way the case is fixed to the side of the unit: the cable then hangs from the slot, and drips run off it
# before they reach the case.
CASE_SLOT_DOWN: str = "with its cable slot facing down, so that the cable hangs below the case"
# Every reading on a powered board, after the lid is on as before it: the probes go in and move only while the board
# is dead, and a helper works the breaker while the reader holds them (the final safety review of round 3). The board
# counts as dead once the meter, across its probes, reads under this.
DEAD_READING: float = 1.0
PROBES_DEAD: str = (
    "Place the probes while the breaker is off; a helper takes the note off and switches it on while you hold them "
    "still, and shuts the Pi down and switches the breaker off again before a tip moves."
)
# The note taped over the breaker goes on with it whenever it is off and nobody stands at it, and comes off only as it
# is switched on again: so too for a later reading and for every fix.
LID_REOPEN: str = (
    "Any reading after the lid is on: shut the Pi down, switch the breaker off, tape the note over it, wait five "
    f"minutes and take the lid off. {PROBES_DEAD} Only the probes touch the board (safety rule 3). To close up: Pi "
    f"shut down, breaker off, note back on it; screw the lid on ({LID_WAY_ROUND}), then take the note off and switch "
    "the breaker on."
)


class SliceEstimate(NamedTuple):
    """One of Bambu Studio's estimates for the case's project, as enclosure/README.md gives them.

    Attributes:
        what: What was sliced.
        grams: Filament in grams.
        metres: Filament length in metres.
        time: The total time estimate, the printer's own start and end sequence included.

    """

    what: str
    grams: float
    metres: float
    time: str


CASE_SLICER: str = "Bambu Studio 02.09.02.62"
CASE_SLICES: tuple[SliceEstimate, ...] = (
    SliceEstimate("Base and lid, one plate", 64.99, 21.27, "2 h 29 min"),
    SliceEstimate("Base alone", 47.65, 15.60, "1 h 57 min"),
    SliceEstimate("Lid alone", 17.37, 5.69, "38 min"),
)


class PrintCheck(NamedTuple):
    """What the case's geometry check found for the Bambu Lab H2C (`make printability`, enclosure/README.md).

    Attributes:
        overhang: The flattest angle from the horizontal that prints without support, in degrees.
        bridge: The longest unsupported span over air, in mm: the tie groove's flat top.
        wall: The thinnest wall, in mm: the floor above the groove's top.
        gap: The smallest gap, in mm: a printed pilot hole.
        line: The width of one line from the 0.4 mm nozzle, in mm.

    """

    overhang: float
    bridge: float
    wall: float
    gap: float
    line: float


H2C_CHECK: PrintCheck = PrintCheck(45.0, 0.4, 0.85, 2.1, 0.42)


class Screw(NamedTuple):
    """One kind of screw the case takes.

    Attributes:
        size: Thread and length.
        count: How many.
        holds: What they hold.

    """

    size: str
    count: int
    holds: str


CASE_SCREWS: tuple[Screw, ...] = (
    Screw("M2.5 x 6 mm", 4, "the Pi on its four posts"),
    Screw("M2.5 x 6 mm", 2, "the interface board on its two posts"),
    Screw("M2.5 x 8 mm", 4, "the lid"),
)
# Every printed pilot hole is tapped M2.5: four lid, four Pi and two board holes.
TAPPED_HOLES: int = sum(screw.count for screw in CASE_SCREWS)


def board_top() -> float:
    """Give the height of the interface board's top above the print bed.

    Returns:
        Millimetres.

    """
    return CASE.board_post_top + MINI_BOARD.thickness


def led_opening_centre(layout: BoardLayout = BOARD_LAYOUT) -> Point:
    """Place the lid's opening straight above the LED: half way between its anode and cathode holes.

    Args:
        layout: The board layout.

    Returns:
        Case mm, such as `(16.51, 25.89)`.

    """
    (x1, y1), (x2, y2) = hole_mm(layout.led_anode), hole_mm(layout.led_cathode)
    return board_to_case(((x1 + x2) / 2, (y1 + y2) / 2))


def led_rim_height() -> float:
    """Give the height of the underside of the LED's rim above the print bed, as it is soldered.

    Returns:
        Millimetres.

    """
    return board_top() + LED_RIM_ABOVE_BOARD


def led_tip_gap() -> float:
    """Give the gap between the LED's tip, at its tallest, and the underside of the closed lid.

    Returns:
        Millimetres, such as 12.11.

    """
    return CASE.tray_height - (led_rim_height() + LED_PART.height)


def led_tip_depth() -> float:
    """Give how far the LED's tip, at its tallest, lies under the lid's outer face.

    Returns:
        Millimetres, such as 14.51.

    """
    return led_tip_gap() + CASE.lid


def led_view_angle() -> float:
    """Give how far off the lid's normal the LED's tip can be seen: to the opening's far edge, from the tip's middle.

    Returns:
        Degrees, such as 15.4.

    """
    return math.degrees(math.atan2(CASE.led_opening / 2, led_tip_depth()))


def led_beam_radius() -> float:
    """Give the radius of the LED's own beam where it leaves the opening, at the lid's outer face.

    The beam is taken from the middle of the tip, as wide as the LED's viewing angle: its brightest part, inside which
    the LED is at least half as bright as straight on. It does not bound all of the diffused LED's light.

    Returns:
        Millimetres, such as 3.08, against the opening's 4.0.

    """
    return led_tip_depth() * math.tan(math.radians(LED_PART.viewing_angle / 2))


def led_seen() -> str:
    """Say how the LED is seen once the lid is on, and within what angle.

    Returns:
        The sentence, with `led_view_angle` rounded to whole degrees.

    """
    return f"the LED is seen if you {LED_LOOK}, within about {led_view_angle():.0f} degrees of straight on"


def lid_openings() -> str:
    """Name the openings the case still has once the lid is on.

    Returns:
        Such as `the 8 mm one over the LED, the vents over the Pi and the 5.4 mm cable slot above the cable`.

    """
    return (
        f"the {CASE.led_opening:g} mm one over the LED, the vents over the Pi and the {CASE.cable_slot_width:g} mm "
        "cable slot above the cable"
    )


def cn105_pinout() -> str:
    """List CN105's pins and signals, for checking a service manual's pinout on the page that needs it.

    Returns:
        Such as `1 +12 V, 2 GND, 3 +5 V, 4 TX, 5 RX`.

    """
    return ", ".join(f"{pin.pin} {pin.signal}" for pin in CN105_PINS)


def tie_clearance() -> float:
    """Give how far inside the base's bottom face a cable tie pulled up into the groove under the floor stays.

    The groove's sides rise straight, then slope in at 45 degrees, so the tie's two top edges rest on the slopes where
    the groove is as wide as the tie.

    Returns:
        Millimetres from the bed to the tie's underside, such as 0.2.

    """
    rest: float = CASE.tie_groove_side + (CASE.tie_slot[0] - CABLE_TIE_WIDTH) / 2
    return rest - CABLE_TIE_THICKNESS


def check_case_fit() -> None:
    """Refuse a model in which the LED, the lid's opening or the cable tie no longer fit the case.

    Raises:
        ValueError: If the LED's tip reaches the lid, the opening is narrower than the LED's rim, the lid would cut
            into the LED's own beam, the opening runs into the walls, or the cable tie sticks out under the base.

    """
    if led_tip_gap() <= 0:
        raise ValueError(f"The LED's tip reaches the lid: LED_RIM_ABOVE_BOARD {LED_RIM_ABOVE_BOARD:g} mm is too tall")
    if CASE.led_opening <= LED_PART.rim_diameter:
        raise ValueError("The lid's opening must be wider than the LED's rim")
    if led_beam_radius() >= CASE.led_opening / 2:
        raise ValueError(
            f"The LED's own beam is {2 * led_beam_radius():.1f} mm wide at the lid's outer face, wider than the "
            f"{CASE.led_opening:g} mm opening: the lid would hide part of it"
        )
    x, y = led_opening_centre(BOARD_LAYOUT)
    reach: float = CASE.led_opening / 2
    if abs(x) + reach > CASE.length / 2 - CASE.wall or abs(y) + reach > CASE.width / 2 - CASE.wall:
        raise ValueError("The lid's opening runs into the case's walls")
    if tie_clearance() <= 0:
        raise ValueError("A cable tie in the floor groove would stick out under the base")


def j_edge_gap() -> float:
    """Give the gap between the board's column-J edge and the case's inner wall, where three cores run.

    Returns:
        Millimetres.

    """
    return CASE.width / 2 - CASE.wall - (CASE.board_y + MINI_BOARD.width / 2)


def terminal_holes(layout: BoardLayout = BOARD_LAYOUT) -> dict[str, str]:
    """Map every terminal on the interface board to its hole.

    Args:
        layout: The board layout.

    Returns:
        Terminal names such as `LLC.LV1`, `BUCK.Vin`, `R1.a`, `LED.K`, `LINK.a`, `PI.8` and `F1.out`, to holes.

    """
    holes: dict[str, str] = {}
    for placement in (layout.level_converter, layout.buck):
        for pad, hole in placement.holes:
            holes[f"{placement.module.key}.{pad}"] = hole
    holes["R1.a"], holes["R1.b"] = layout.resistor
    holes["LED.A"], holes["LED.K"] = layout.led_anode, layout.led_cathode
    holes["LINK.a"], holes["LINK.b"] = layout.link
    for wire in layout.pi_wires:
        holes[f"PI.{wire.pin}"] = wire.hole
    for core in layout.cores:
        holes[FUSE_OUTPUT if core.pin == 1 else f"CN105.{core.pin}"] = core.hole
    return holes


def hole_of(terminal: str, layout: BoardLayout = BOARD_LAYOUT) -> str:
    """Give the hole of one terminal.

    Args:
        terminal: Terminal name, such as `BUCK.Vin`.
        layout: The board layout.

    Returns:
        The hole.

    Raises:
        KeyError: If the board has no such terminal.

    """
    holes: dict[str, str] = terminal_holes(layout)
    if terminal not in holes:
        raise KeyError(f"No terminal {terminal!r} on the interface board")
    return holes[terminal]


def net_of(terminal: str) -> str | None:
    """Name the net a terminal belongs to.

    Args:
        terminal: Terminal name.

    Returns:
        The net name, or None for a terminal left unconnected.

    """
    for net in NETLIST:
        if terminal in net.terminals:
            return net.name
    return None


def pi_wire(pin: int, layout: BoardLayout = BOARD_LAYOUT) -> PiWire:
    """Give the wire on one Pi header pin.

    Args:
        pin: Physical pin number.
        layout: The board layout.

    Returns:
        The wire.

    Raises:
        KeyError: If no wire goes to that pin.

    """
    for wire in layout.pi_wires:
        if wire.pin == pin:
            return wire
    raise KeyError(f"No wire goes to Pi pin {pin}")


def wire_for_net(net: str, layout: BoardLayout = BOARD_LAYOUT) -> PiWire:
    """Give the Pi wire that carries a net.

    Args:
        net: Net name.
        layout: The board layout.

    Returns:
        The wire.

    Raises:
        KeyError: If no Pi wire carries that net.

    """
    for wire in layout.pi_wires:
        if net_of(f"PI.{wire.pin}") == net:
            return wire
    raise KeyError(f"No Pi wire carries {net}")


def cn105_pin(pin: int) -> Cn105Pin:
    """Give one CN105 pin.

    Args:
        pin: Pin number, 1 to 5.

    Returns:
        The pin.

    Raises:
        KeyError: If CN105 has no such pin.

    """
    for item in CN105_PINS:
        if item.pin == pin:
            return item
    raise KeyError(f"CN105 has no pin {pin}")


def cable_core(pin: int, layout: BoardLayout = BOARD_LAYOUT) -> CableCore:
    """Give the cable core on one CN105 pin.

    Args:
        pin: CN105 pin.
        layout: The board layout.

    Returns:
        The core.

    Raises:
        KeyError: If no core is on that pin.

    """
    for core in layout.cores:
        if core.pin == pin:
            return core
    raise KeyError(f"No cable core on CN105 pin {pin}")


def core_for_net(net: str, layout: BoardLayout = BOARD_LAYOUT) -> CableCore:
    """Give the cable core that carries a net.

    Args:
        net: Net name.
        layout: The board layout.

    Returns:
        The core.

    Raises:
        KeyError: If no core carries that net.

    """
    for core in layout.cores:
        if cn105_pin(core.pin).net == net:
            return core
    raise KeyError(f"No cable core carries {net}")


def terminal_label(terminal: str) -> str:
    """Name a terminal the way the guide's sentences do.

    Args:
        terminal: Terminal name, such as `LLC.GND_HV`.

    Returns:
        Words such as `level converter GND (HV row)`, `buck Vin`, `Pi pin 8` or `CN105 pin 1`.

    Raises:
        KeyError: If the terminal is unknown.

    """
    part, _, name = terminal.partition(".")
    if part in (LEVEL_CONVERTER.key, BUCK_CONVERTER.key):
        module: Module = LEVEL_CONVERTER if part == LEVEL_CONVERTER.key else BUCK_CONVERTER
        pad: Pad = next(pad for pad in module.pads if pad.key == name)
        row: str = f" ({name.split('_')[1]} row)" if "_" in name else ""
        return f"{'buck' if module is BUCK_CONVERTER else module.name} {pad.label}{row}"
    labels: dict[str, str] = {"R1": "R1", "LED.A": "LED anode", "LED.K": "LED cathode", "LINK": "link"}
    if terminal in (FUSE_INPUT, FUSE_OUTPUT):
        return f"{part} {name}"
    if part == "PI":
        return f"Pi pin {name}"
    if part == "CN105":
        return f"CN105 pin {name}"
    if terminal in labels:
        return labels[terminal]
    if part in labels:
        return labels[part]
    raise KeyError(f"Unknown terminal {terminal!r}")


def labelled_pin_beside(hole: str, layout: BoardLayout = BOARD_LAYOUT) -> str | None:
    """Name the module pin that shares a hole's strip, which a reader finds by its printed label.

    Args:
        hole: Board hole.
        layout: The board layout.

    Returns:
        Words such as `the buck's Vin pin`, or None when no module pin is on that strip.

    """
    for placement in (layout.buck, layout.level_converter):
        for pad_key, pad_hole in placement.holes:
            if strip_of(pad_hole) == strip_of(hole):
                pad: Pad = next(pad for pad in placement.module.pads if pad.key == pad_key)
                owner: str = "the buck's" if placement.module is BUCK_CONVERTER else "the level converter's"
                return f"{owner} {pad.label} pin"
    return None


def probe_text(hole: str, layout: BoardLayout = BOARD_LAYOUT) -> str:
    """Name a hole for the meter, with the labelled module pin beside it when there is one.

    Args:
        hole: Board hole.
        layout: The board layout.

    Returns:
        Words such as `C12 (or the buck's Vin pin)`, or the hole alone.

    """
    beside: str | None = labelled_pin_beside(hole, layout)
    return f"{hole} (or {beside})" if beside and beside != _own_pin(hole, layout) else hole


def _own_pin(hole: str, layout: BoardLayout) -> str | None:
    """Name the module pin that is in a hole itself.

    Args:
        hole: Board hole.
        layout: The board layout.

    Returns:
        Words such as `the buck's GND pin`, or None when no module pin is in that hole.

    """
    for placement in (layout.buck, layout.level_converter):
        for pad_key, pad_hole in placement.holes:
            if pad_hole == hole:
                pad: Pad = next(pad for pad in placement.module.pads if pad.key == pad_key)
                owner: str = "the buck's" if placement.module is BUCK_CONVERTER else "the level converter's"
                return f"{owner} {pad.label} pin"
    return None


class ModuleFrame(NamedTuple):
    """How a module's own top view maps onto the board: a rigid turn, never a mirror (labels up).

    Attributes:
        origin: Board mm of the module's own (0, 0).
        turns: Quarter turns counterclockwise.

    """

    origin: Point
    turns: int


def _turn(point: Point, turns: int) -> Point:
    """Turn a point about the origin by whole quarter turns, counterclockwise.

    Args:
        point: The point.
        turns: Quarter turns.

    Returns:
        The turned point.

    """
    cos_t, sin_t = ((1, 0), (0, 1), (-1, 0), (0, -1))[turns % 4]
    return point[0] * cos_t - point[1] * sin_t, point[0] * sin_t + point[1] * cos_t


def module_frame(placement: ModulePlacement) -> ModuleFrame:
    """Work out where a module lies from its pad holes, and check that every pad lands on its hole.

    Args:
        placement: The module and its pad holes.

    Returns:
        The module's frame on the board.

    Raises:
        ValueError: If the pads listed are not exactly the module's, or no rigid quarter turn puts every pad on its
            hole.

    """
    pads: dict[str, Pad] = {pad.key: pad for pad in placement.module.pads}
    holes: dict[str, str] = dict(placement.holes)
    if sorted(holes) != sorted(pads) or len(holes) != len(placement.holes):
        raise ValueError(f"{placement.module.name}: list every pad exactly once")
    for turns in range(4):
        first_key: str = placement.holes[0][0]
        turned: Point = _turn((pads[first_key].x, pads[first_key].y), turns)
        target: Point = hole_mm(holes[first_key])
        origin: Point = (target[0] - turned[0], target[1] - turned[1])
        frame: ModuleFrame = ModuleFrame(origin, turns)
        if all(
            math.dist(module_point(frame, pads[key].x, pads[key].y), hole_mm(hole)) < 0.01
            for key, hole in holes.items()
        ):
            return frame
    raise ValueError(f"{placement.module.name}: its pads do not land on the holes given")


def module_point(frame: ModuleFrame, x: float, y: float) -> Point:
    """Map a point of a module's own top view onto the board.

    Args:
        frame: The module's frame.
        x: X in the module's view, mm.
        y: Y in the module's view, mm.

    Returns:
        Board mm.

    """
    turned: Point = _turn((x, y), frame.turns)
    return frame.origin[0] + turned[0], frame.origin[1] + turned[1]


def module_outline(placement: ModulePlacement) -> Box:
    """Give a module's outline on the board.

    Args:
        placement: The module and its pad holes.

    Returns:
        `(x0, y0, x1, y1)` in board mm.

    """
    frame: ModuleFrame = module_frame(placement)
    module: Module = placement.module
    corners: list[Point] = [module_point(frame, x, y) for x in (0.0, module.length) for y in (0.0, module.width)]
    return (
        min(p[0] for p in corners),
        min(p[1] for p in corners),
        max(p[0] for p in corners),
        max(p[1] for p in corners),
    )


def header_pin_mm(pin: int) -> Point:
    """Locate a Pi header pin in case mm.

    The Pi lies with its header along the edge that faces the board (+Y), pin 1 at the -X end. Pin `p` is in pair
    `(p + 1) // 2` from pin 1; odd pins are in the row nearer the Pi's centre, even pins in the row at its edge.

    Args:
        pin: Physical pin number, 1 to 40.

    Returns:
        X and Y from the case centre.

    """
    header_y: float = CASE.pi_y + PI_BOARD.width / 2 - PI_BOARD.header_inset
    x: float = ((pin + 1) // 2 - 10.5) * HEADER_PITCH
    return x, header_y + (HEADER_PITCH / 2 if pin % 2 == 0 else -HEADER_PITCH / 2)


def board_to_case(point: Point) -> Point:
    """Convert board mm to case mm: the board's centre is at (0, `CASE.board_y`), row 1 at -X.

    Args:
        point: Board mm.

    Returns:
        Case mm.

    """
    return point[0], point[1] + CASE.board_y


def jacket_end() -> Point:
    """Locate the end of the cable's jacket, just inside the floor tie, in board mm.

    Returns:
        X and Y from the board centre.

    """
    return CASE.tie_x - CASE.tie_slot[0] / 2 - 1.0, CASE.tie_y - CASE.board_y


def polyline_length(points: tuple[Point, ...]) -> float:
    """Measure a polyline.

    Args:
        points: Its points.

    Returns:
        Its length.

    """
    return sum(math.dist(a, b) for a, b in zip(points, points[1:], strict=False))


def pi_wire_board_route(wire: PiWire) -> tuple[Point, ...]:
    """Give a Pi wire's route on the board, in board mm: from its hole to just past the column-A edge.

    Args:
        wire: The wire.

    Returns:
        The hole, the `via` points, then the point 1 mm past the edge.

    """
    points: tuple[Point, ...] = (hole_mm(wire.hole), *wire.via)
    return (*points, (points[-1][0], -MINI_BOARD.width / 2 - 1.0))


def pi_wire_route(wire: PiWire) -> tuple[Point, ...]:
    """Give a Pi wire's route in the case seen from above, in case mm: from its hole to its header pin.

    Args:
        wire: The wire.

    Returns:
        The board route, then the header pin.

    """
    return (*(board_to_case(point) for point in pi_wire_board_route(wire)), header_pin_mm(wire.pin))


def wire_rise() -> float:
    """Give the height a Pi wire climbs and drops between its hole and the top of its female housing.

    Returns:
        Millimetres: housing top minus board top, plus the bend over the housing.

    """
    housing_top: float = CASE.pi_post_top + PI_BOARD.pcb + PI_BOARD.header_base + JUMPER_HOUSING
    return housing_top - board_top() + 2 * WIRE_BEND


def pi_wire_run(wire: PiWire) -> float:
    """Estimate a Pi wire's run from its female housing to its hole.

    Args:
        wire: The wire.

    Returns:
        Millimetres: the route seen from above plus the rise.

    """
    return polyline_length(pi_wire_route(wire)) + wire_rise()


def core_route(core: CableCore) -> tuple[Point, ...]:
    """Give a cable core's route in board mm: from its hole to the jacket end.

    Args:
        core: The core.

    Returns:
        The hole, the lane, the turn at the row-17 end, the exit row and the jacket end.

    """
    hole: Point = hole_mm(core.hole)
    end: Point = jacket_end()
    return (
        hole,
        (hole[0], core.lane),
        (core.turn_x, core.lane),
        (core.turn_x, core.exit_y),
        (end[0], core.exit_y),
    )


def core_rise() -> float:
    """Give the height a core climbs from the jacket on the floor to the board's top.

    Returns:
        Millimetres.

    """
    return board_top() - (CASE.floor + CABLE.jacket / 2)


def core_run(core: CableCore) -> float:
    """Estimate a core's run from the jacket end to its hole.

    Args:
        core: The core.

    Returns:
        Millimetres: the route seen from above plus the rise.

    """
    return polyline_length(core_route(core)) + core_rise()


def check_lengths(layout: BoardLayout = BOARD_LAYOUT) -> None:
    """Refuse wire and core lengths that do not cover their routes with the margins the build uses.

    Args:
        layout: The board layout.

    Raises:
        ValueError: If a wire or core lacks slack after allowing for the stripped end and any housing,
            a core leaves the jacket outside its diameter, or the jacket is stripped back less than the longest core.

    """
    # The route ends at the top of the housing. Its height sets the rise, but the housing itself
    # still occupies part of the cut length. Both wires and cores lose the bare end through the board.
    wire_allowance: float = JUMPER_HOUSING + CABLE.core_strip + WIRE_MARGIN
    core_allowance: float = CABLE.core_strip + CORE_MARGIN
    problems: list[str] = [
        f"Pi pin {wire.pin} wire: {wire.cut_length:g} mm < run {pi_wire_run(wire):.1f} + {wire_allowance:g} mm"
        for wire in layout.pi_wires
        if wire.cut_length < pi_wire_run(wire) + wire_allowance
    ]
    problems += [
        f"core {cn105_pin(core.pin).core}: {core.free_length:g} mm < run {core_run(core):.1f} + {core_allowance:g} mm"
        for core in layout.cores
        if core.free_length < core_run(core) + core_allowance
    ]
    problems += [
        f"core {cn105_pin(core.pin).core} leaves the jacket outside its diameter"
        for core in layout.cores
        if abs(core.exit_y - jacket_end()[1]) > CABLE.jacket / 2
    ]
    if CABLE.jacket_strip < max(core.free_length for core in layout.cores):
        problems.append("the jacket is stripped back less than the longest core")
    if problems:
        raise ValueError("Wire and core lengths: " + "; ".join(problems))


def hole_range(holes: tuple[str, ...]) -> str:
    """Write a run of holes in one column or one row as `D3 to D8`, or list them.

    Args:
        holes: Holes in order.

    Returns:
        `D3 to D8` for a contiguous run of three or more, otherwise `A3, A4 and J16`.

    """
    columns: set[str] = {split_hole(hole)[0] for hole in holes}
    rows: list[int] = [split_hole(hole)[1] for hole in holes]
    contiguous: bool = len(columns) == 1 and rows == list(range(rows[0], rows[0] + len(rows)))
    return f"{holes[0]} to {holes[-1]}" if contiguous and len(holes) >= 3 else join_words(list(holes))


def join_words(items: list[str]) -> str:
    """Join items the way a sentence lists them.

    Args:
        items: One or more items.

    Returns:
        `a`, `a and b` or `a, b and c`.

    Raises:
        ValueError: If there are no items.

    """
    if not items:
        raise ValueError("Nothing to list")
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" and {items[-1]}"


NUMBER_WORDS: tuple[str, ...] = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
)


def number_word(number: int) -> str:
    """Write a count in words up to twelve, and in digits above.

    Args:
        number: A count from 0.

    Returns:
        Such as `seven` or `34`.

    Raises:
        ValueError: If the count is negative.

    """
    if number < 0:
        raise ValueError(f"No word for {number}")
    return NUMBER_WORDS[number] if number < len(NUMBER_WORDS) else str(number)


def capitalized(text: str) -> str:
    """Capitalize the first letter only, keeping names such as LED intact.

    Args:
        text: Text.

    Returns:
        The text with its first letter in upper case.

    """
    return text[:1].upper() + text[1:]


def stray_strand_holes(layout: BoardLayout = BOARD_LAYOUT) -> str:
    """Say where to look for a stray strand of the red core: the holes of the rows beside its own.

    A strand from the red core's joint matters only where it reaches the next strips (the Pi's 5 V on one side, the
    buck's En on the other): beside the joint in its own column and on the diagonals. Holes of its own strip do no
    harm, so they are not named.

    Args:
        layout: The board layout.

    Returns:
        Such as `rows 11 and 13: C11 and C13, and B11, D11, B13 and D13`.

    """
    column, row = split_hole(core_for_net("VIN", layout).hole)
    index: int = BOARD_COLUMNS.index(column)
    diagonal: list[str] = [f"{BOARD_COLUMNS[index + step]}{row + rows}" for rows in (-1, 1) for step in (-1, 1)]
    return f"rows {row - 1} and {row + 1}: {column}{row - 1} and {column}{row + 1}, and {join_words(diagonal)}"


class SolderStep(NamedTuple):
    """One step of the soldering order.

    Attributes:
        number: Step number from 1.
        title: Short title.
        text: What to do.
        top_pads: Module pads soldered on top first, as their holes.
        holes: Holes soldered underneath, in order.

    """

    number: int
    title: str
    text: str
    top_pads: tuple[str, ...]
    holes: tuple[str, ...]


def _pad_row_holes(placement: ModulePlacement) -> tuple[tuple[str, ...], ...]:
    """Group a module's pad holes by the module's own pad rows, lowest row first, each row left to right.

    Args:
        placement: The module and its pad holes.

    Returns:
        One tuple of holes per pad row; for the level converter, the LV row and then the HV row.

    """
    holes: dict[str, str] = dict(placement.holes)
    rows: list[float] = sorted({pad.y for pad in placement.module.pads})
    return tuple(
        tuple(holes[pad.key] for pad in sorted(placement.module.pads, key=lambda pad: pad.x) if pad.y == row)
        for row in rows
    )


def _solder_steps(layout: BoardLayout) -> tuple[SolderStep, ...]:
    """Write the soldering order of the specification's section 3 from the layout.

    Args:
        layout: The board layout.

    Returns:
        The seven steps.

    """
    link_column: str = split_hole(layout.link[0])[0]
    resistor_column: str = split_hole(layout.resistor[0])[0]
    buck: tuple[str, ...] = tuple(hole for _, hole in layout.buck.holes)
    buck_pads: dict[str, str] = dict(layout.buck.holes)
    lv, hv = _pad_row_holes(layout.level_converter)
    llc_pads: dict[str, str] = dict(layout.level_converter.holes)
    lv_column: str = split_hole(lv[0])[0]
    body_column: str = BOARD_COLUMNS[-1]
    anode, cathode = layout.led_anode, layout.led_cathode
    flat_row: int = MINI_BOARD.rows if split_hole(cathode)[1] > split_hole(anode)[1] else 1
    wires: tuple[str, ...] = tuple(wire.hole for wire in layout.pi_wires)
    cores: tuple[CableCore, ...] = layout.cores
    neighbours: str = stray_strand_holes(layout)
    resistor_rows: list[int] = sorted(split_hole(hole)[1] for hole in layout.resistor)
    lead_holes: tuple[str, ...] = tuple(
        f"{resistor_column}{row}" for row in range(resistor_rows[0] + 1, resistor_rows[1])
    )
    core_list: str = ", ".join(f"{cn105_pin(core.pin).core} {core.hole}" for core in cores)
    diode_low, diode_high = LED_PART.diode_reading
    return (
        SolderStep(
            1,
            "Link",
            f"Link {layout.link[0]} to {layout.link[1]}, lying flat along column {link_column}: hook-up wire, or a "
            f"core from {LINK_OFFCUT:g} mm cut off the cable as bought, stripped to leave about {LINK_INSULATION:g} mm "
            "of insulation and tinned.",
            (),
            layout.link,
        ),
        SolderStep(
            2,
            "R1",
            f"R1 ({RESISTOR_PART.value}) in {layout.resistor[0]} and {layout.resistor[1]}, lying flat along column "
            f"{resistor_column}, either way round. Its bare leads may touch {hole_range(lead_holes)}: no harm, as "
            "nothing else uses those strips.",
            (),
            layout.resistor,
        ),
        SolderStep(
            3,
            "Buck converter",
            f"Snap a {number_word(len(buck))}-pin piece off the buck's header. Push its long pins down into "
            f"{hole_range(buck)}, put the buck on the short ends {BUCK_FACE}, so that GND is at row "
            f"{split_hole(buck_pads['GND'])[1]} and En at row {split_hole(buck_pads['En'])[1]} and the body points "
            f"to column {body_column}. Solder the {number_word(len(buck))} pads on top, turn the board over and "
            f"solder the {number_word(len(buck))} pins. Then look under a magnifier: no solder may join the 5V, Vin "
            f"and En pads on top, or {buck_pads['5V']}, {buck_pads['Vin']} and {buck_pads['En']} underneath.",
            buck,
            buck,
        ),
        SolderStep(
            4,
            "Level converter",
            f"Two {number_word(len(lv))}-pin header pieces, long pins down, into {hole_range(lv)} and "
            f"{hole_range(hv)}. Converter on top, labels up, LV1 over {llc_pads['LV1']} and HV1 over "
            f"{llc_pads['HV1']} (the LV row in column {lv_column}, towards {BOARD_COLUMNS[0]}). Solder the "
            f"{number_word(len(lv) + len(hv))} pads on top, then the {number_word(len(lv) + len(hv))} pins.",
            lv + hv,
            lv + hv,
        ),
        SolderStep(
            5,
            "LED",
            f"LED in {anode} and {cathode}, the flat side of the rim towards row {flat_row} ({cathode}). Check it "
            f"with the meter's diode test before soldering: red probe on the {anode} lead, black on the {cathode} "
            f"lead; it glows faintly or reads about {diode_low:g} to {diode_high:g} V. Leave "
            f"{LED_RIM_ABOVE_BOARD:g} mm under its rim.",
            (),
            (anode, cathode),
        ),
        SolderStep(
            6,
            "Pi wires",
            f"The {number_word(len(wires))} Pi wires: {join_words(list(wires))}.",
            (),
            wires,
        ),
        SolderStep(
            7,
            "Cable cores",
            f"The {number_word(len(cores))} cable cores, each tinned first: {core_list}. After red, look under a "
            f"magnifier for stray strands reaching {neighbours}.",
            (),
            tuple(core.hole for core in cores),
        ),
    )


SOLDER_STEPS: tuple[SolderStep, ...] = _solder_steps(BOARD_LAYOUT)


class Joint(NamedTuple):
    """One joint under the board, in soldering order.

    Attributes:
        number: Position in the soldering order, from 1.
        hole: Hole.
        step: Soldering step it belongs to.
        what: What is soldered there.

    """

    number: int
    hole: str
    step: int
    what: str


def solder_joints(layout: BoardLayout = BOARD_LAYOUT) -> tuple[Joint, ...]:
    """Give every joint under the board its number in soldering order.

    Args:
        layout: The board layout.

    Returns:
        One joint per soldered hole.

    """
    owners: dict[str, str] = {hole: terminal_label(terminal) for terminal, hole in terminal_holes(layout).items()}
    joints: list[Joint] = []
    for step in _solder_steps(layout):
        for hole in step.holes:
            joints.append(Joint(len(joints) + 1, hole, step.number, owners[hole]))
    return tuple(joints)


def top_pad_count(layout: BoardLayout = BOARD_LAYOUT) -> int:
    """Count the module pads soldered on top of the modules.

    Args:
        layout: The board layout.

    Returns:
        The count.

    """
    return sum(len(step.top_pads) for step in _solder_steps(layout))


class MeterCheck(NamedTuple):
    """One meter check before any power (cable unplugged, the Pi wires off the Pi).

    Attributes:
        key: `K1` to `K12`, from the check's place in the order.
        name: What the pages look the check up by, so that no page types a key.
        check: What to measure.
        expect: The reading that passes.
        catches: The fault it finds.
        worked_out: The reading is worked out from the module schematics, not measured.

    """

    key: str
    name: str
    check: str
    expect: str
    catches: str
    worked_out: bool


def _meter_checks(layout: BoardLayout) -> tuple[MeterCheck, ...]:
    """Write the meter checks of the specification's section 4 from the layout, keyed K1 onwards in their order.

    Args:
        layout: The board layout.

    Returns:
        K1 to K12.

    """
    vin: str = core_for_net("VIN", layout).hole
    ground: str = core_for_net("GND", layout).hole
    unit_5v: str = core_for_net("5V_HV", layout).hole
    pi_5v: str = wire_for_net("5V_PI", layout).hole
    pi_gnd: str = wire_for_net("GND", layout).hole
    pi_3v3: str = wire_for_net("3V3", layout).hole
    pi_tx: PiWire = wire_for_net("PI_TX", layout)
    pi_rx: PiWire = wire_for_net("PI_RX", layout)
    enable: str = hole_of("BUCK.En", layout)
    unit_rx: int = core_for_net("UNIT_RX", layout).pin
    unit_tx: int = core_for_net("UNIT_TX", layout).pin
    hv_pin: int = core_for_net("5V_HV", layout).pin
    supply: int = core_for_net("VIN", layout).pin
    ground_pin: int = core_for_net("GND", layout).pin
    cores: list[CableCore] = sorted(layout.cores, key=lambda core: core.pin)
    contacts: str = ", ".join(
        f"{'plug contact ' if index == 0 else ''}{core.pin} to {core.hole}" for index, core in enumerate(cores)
    )
    wire_holes: str = ", ".join(f"{wire.pin} {wire.hole}" for wire in sorted(layout.pi_wires, key=lambda w: w.pin))
    llc_gnd: list[str] = [hole_of("LLC.GND_LV", layout), hole_of("LLC.GND_HV", layout)]
    llc_lv1: str = f"B{split_hole(hole_of('LLC.LV1', layout))[1]}"
    llc_lv: str = f"B{split_hole(hole_of('LLC.LV', layout))[1]}"
    wires: str = number_word(len(layout.pi_wires))
    # (name, check, expect, catches, worked out): the order is the specification's, and it gives the keys.
    checks: tuple[tuple[str, str, str, str, bool], ...] = (
        ("cable", f"Continuity: {contacts}", "each beeps", "a core in the wrong cavity or hole, a bad crimp", False),
        (
            "contact-pairs",
            "Continuity between every pair of plug contacts, red on the lower number",
            f"none beeps, though {supply}-{ground_pin} may chirp for a moment as a capacitor charges (resistance "
            f"mode: {hv_pin}-{unit_tx} and {hv_pin}-{unit_rx} about 10 kOhm, {unit_tx}-{unit_rx} about 20 kOhm, "
            f"{supply}-{ground_pin} rising)",
            "a bridge between cores",
            True,
        ),
        (
            "12v-to-5v",
            # Red on +12 V reverse-biases the buck's body diode (the path K5 shows), as K9's red on the plug does.
            f"Continuity, +12 V to the Pi's 5 V, red on +12 V: {probe_text(vin, layout)} to "
            f"{probe_text(pi_5v, layout)}",
            "no beep",
            "the bridge between the +12 V and 5 V strips that would put 12 V on the Pi",
            False,
        ),
        (
            "12v-to-en",
            f"Continuity, +12 V to the buck's En: {probe_text(vin, layout)} to {enable} ({_own_pin(enable, layout)})",
            "no beep (resistance mode: about 100 kOhm, the module's own pull-up)",
            f"a bridge between rows {split_hole(vin)[1]} and {split_hole(enable)[1]}, or between the Vin and En pads "
            "on top of the buck: it puts 12 V straight onto En, which destroys the buck and can short the unit's 12 V "
            "supply",
            True,
        ),
        (
            "buck-way-round",
            f"Diode test: red probe on {pi_5v} (the buck's 5V), black on {vin} (the buck's Vin); then swap the probes",
            f"red on {pi_5v}: a drop of a few tenths of a volt. Probes swapped: open (the reading may count up for a "
            "moment)",
            "a buck fitted the wrong way round or upside down (the two readings are then the other way about: "
            "powered, it would put about 11 V on the Pi), or one row towards row 1 (both open)",
            True,
        ),
        (
            "pi-supply",
            f"Continuity: {pi_5v} (5 V) to {pi_gnd} (GND); {pi_3v3} (3.3 V) to {pi_gnd}",
            f"no beep (resistance mode, red on {pi_5v}: {pi_5v}-{pi_gnd} climbs to roughly 100 kOhm or more)",
            "a short on the Pi's supply",
            True,
        ),
        (
            "logic-isolation",
            f"Continuity: {pi_3v3} to {probe_text(unit_5v, layout)}, {pi_tx.hole} to {pi_rx.hole}, "
            f"{pi_rx.hole} to {pi_3v3}",
            "no beep on any",
            "5 V on 3.3 V, TX shorted to RX or RX shorted to 3.3 V",
            False,
        ),
        (
            "level-converter-way-round",
            f"Diode test: red on {pi_tx.hole}, black on plug contact {unit_rx}; then red on {pi_rx.hole}, black on "
            f"plug contact {unit_tx}; then swap the probes for each",
            f"red on {pi_tx.hole} or {pi_rx.hole}: a drop of about 0.5 to 0.7 V. Probes swapped: open",
            "a level converter with its HV row towards the Pi: the readings are then the other way about, and the "
            "unit's 5 V would reach the Pi's pins",
            True,
        ),
        (
            "plug-to-wire-ends",
            f"Continuity from the plug to the wire ends, red probe on the plug: plug contact {supply} (+12 V), then "
            f"plug contact {hv_pin} (the unit's 5 V), to the female end of each of the {wires} wires",
            f"no beep on any (contact {supply} to the {wire_for_net('GND', layout).colour} wire may chirp for a "
            "moment as a capacitor charges)",
            "12 V or the unit's 5 V wired straight to any wire that goes to the Pi, wherever the mistake is; this "
            "check does not depend on counting holes",
            False,
        ),
        (
            "resistor",
            # Red on LV1: the other way round the channel's transistor may conduct and lower the reading.
            f"Resistance {layout.resistor[0]} to {layout.resistor[1]}; then red in hole {llc_lv1}, black in hole "
            f"{llc_lv} (the holes, not the module's pins)",
            f"about {RESISTOR_PART.value}; then about 10 kOhm, the module's own pull-up",
            f"a wrong resistor; if {llc_lv1} to {llc_lv} is open, an open LV or LV1 joint: the unit never answers",
            True,
        ),
        (
            "ground",
            f"Continuity: {ground} to {pi_gnd}, to the buck's GND joint on top and to {join_words(llc_gnd)} (the "
            "level converter's GND pins)",
            "each beeps",
            "an open ground, a missing link, or the buck one row off",
            False,
        ),
        (
            "wire-holes",
            f"Each wire's female end to its hole: pin {wire_holes}",
            "each beeps",
            "a wire in the wrong hole",
            False,
        ),
    )
    return tuple(
        MeterCheck(f"K{index}", name, check, expect, catches, worked)
        for index, (name, check, expect, catches, worked) in enumerate(checks, 1)
    )


METER_CHECKS: tuple[MeterCheck, ...] = _meter_checks(BOARD_LAYOUT)


def meter_check(name: str) -> MeterCheck:
    """Give one meter check by its name.

    Args:
        name: Its name, such as `12v-to-en`.

    Returns:
        The check.

    Raises:
        KeyError: If there is no such check.

    """
    for check in METER_CHECKS:
        if check.name == name:
            return check
    raise KeyError(f"No meter check {name!r}")


# How "plug contact n" is reached: the socket contact in cavity n of the cable's PA plug.
PLUG_CONTACT_NOTE: str = (
    f'"Plug contact n" means the socket contact in cavity n of the cable\'s PA plug: probe it only through the '
    f"{CABLE.test_header} test header."
)


# A hole whose centre lies this close to a module's outline, or inside it, is under the module: its pad cannot be
# reached once the module is on.
PART_MARGIN: float = 0.8


def covered_holes(layout: BoardLayout = BOARD_LAYOUT) -> frozenset[str]:
    """List the holes a part lies over: under a module, under R1's body or the link, or under the LED's rim.

    Args:
        layout: The board layout.

    Returns:
        The holes; none of them is used.

    """
    used: set[str] = set(terminal_holes(layout).values())
    outlines: list[Box] = [module_outline(placement) for placement in (layout.level_converter, layout.buck)]
    anode, cathode = hole_mm(layout.led_anode), hole_mm(layout.led_cathode)
    led_centre: Point = ((anode[0] + cathode[0]) / 2, (anode[1] + cathode[1]) / 2)
    # R1 and the link lie flat along their column, over the holes between their two ends.
    lying_flat: list[tuple[str, int, int]] = []
    for first, second in (layout.resistor, layout.link):
        (column, low), (_, high) = split_hole(first), split_hole(second)
        lying_flat.append((column, min(low, high), max(low, high)))
    covered: set[str] = set()
    for row in range(1, MINI_BOARD.rows + 1):
        for column in BOARD_COLUMNS:
            hole: str = f"{column}{row}"
            x, y = hole_mm(hole)
            under_module: bool = any(
                x0 - PART_MARGIN < x < x1 + PART_MARGIN and y0 - PART_MARGIN < y < y1 + PART_MARGIN
                for x0, y0, x1, y1 in outlines
            )
            under_lead: bool = any(column == name and low < row < high for name, low, high in lying_flat)
            under_led: bool = math.dist((x, y), led_centre) < LED_PART.rim_diameter / 2
            if hole not in used and (under_module or under_lead or under_led):
                covered.add(hole)
    return frozenset(covered)


def seat_holes(terminal: str, layout: BoardLayout = BOARD_LAYOUT) -> tuple[str, ...]:
    """List the empty holes on a terminal's strip, where a probe's tip can rest while the board is powered.

    A tip resting in a hole cannot slip onto the next strip, as a tip pressed on a joint can (specification section
    4: probing a powered board).

    Args:
        terminal: A terminal on the strip, such as `BUCK.Vin`.
        layout: The board layout.

    Returns:
        The holes that carry nothing and lie under no part, in column order.

    Raises:
        ValueError: If the strip has no such hole.

    """
    row, half = strip_of(hole_of(terminal, layout))
    columns: str = BOARD_COLUMNS[:5] if half == "A-E" else BOARD_COLUMNS[5:]
    blocked: set[str] = set(terminal_holes(layout).values()) | covered_holes(layout)
    holes: tuple[str, ...] = tuple(f"{column}{row}" for column in columns if f"{column}{row}" not in blocked)
    if not holes:
        raise ValueError(f"The strip of {terminal} has no empty hole to rest a probe in")
    return holes


def either(items: tuple[str, ...]) -> str:
    """Join alternatives the way a sentence offers them.

    Args:
        items: One or more alternatives.

    Returns:
        `a`, `a or b` or `a, b or c`.

    """
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" or {items[-1]}"


# What each net is called where a sentence names the strip that carries it.
NET_WORDS: dict[str, str] = {
    "VIN": "+12 V",
    "5V_PI": "the Pi's 5 V",
    "GND": "ground",
    "5V_HV": "the unit's 5 V",
    "3V3": "the Pi's 3.3 V",
    "UNIT_TX": "the unit's TX",
    "UNIT_RX": "the unit's RX",
    "PI_TX": "the Pi's TX",
    "PI_RX": "the Pi's RX",
    "LED_DRIVE": "the LED's GPIO",
    "LED_MID": "R1 to the LED",
    "LED_RETURN": "the LED's return",
}


def strip_carries(row: int, half: str, layout: BoardLayout = BOARD_LAYOUT) -> str:
    """Say what one strip carries, from the terminals soldered on it.

    Args:
        row: The strip's row.
        half: `A-E` or `F-J`.
        layout: The board layout.

    Returns:
        Words such as `+12 V` or `the buck's En`, or `nothing` for a strip that carries no net.

    """
    terminals: list[str] = [name for name, hole in terminal_holes(layout).items() if strip_of(hole) == (row, half)]
    nets: list[str] = [net.name for net in NETLIST if any(net_of(name) == net.name for name in terminals)]
    if nets:
        return join_words([NET_WORDS[net] for net in nets])
    if "BUCK.En" in terminals:
        return "the buck's En"
    return "nothing"


def strip_neighbours(hole: str, layout: BoardLayout = BOARD_LAYOUT) -> str:
    """Name the strips on either side of a hole's strip, which a probe that slips out of the hole would touch.

    Args:
        hole: A hole on the strip.
        layout: The board layout.

    Returns:
        Such as `row 11 (the Pi's 5 V) and row 13 (the buck's En)`.

    """
    row, half = strip_of(hole)
    sides: list[str] = [
        f"row {side} ({strip_carries(side, half, layout)})"
        for side in (row - 1, row + 1)
        if 1 <= side <= MINI_BOARD.rows
    ]
    return join_words(sides)


class Reading(NamedTuple):
    """One voltage reading taken with the board powered, the red tip resting in an empty hole of the strip.

    Attributes:
        strip: What the strip carries, in words.
        terminal: The labelled module pin on that strip, which names it.
        expect: The reading that passes.

    """

    strip: str
    terminal: str
    expect: str


# The black tip rests in an empty hole of this ground strip for every reading with power on.
PROBE_GROUND: str = "LLC.GND_LV"
# Specification section 8, step 4: the four readings at the first power, without the Pi. Each gives one band that
# passes. The unit's 5 V has no documented range: its band only tells a right pin from a wrong one (12 V or 0 V).
FIRST_POWER_READINGS: tuple[Reading, ...] = (
    Reading(
        "+12 V",
        "BUCK.Vin",
        "9 to 13 V, the service manual's band; 12 to 13 V is usual, and anything in the band passes",
    ),
    Reading("the Pi's 5 V", "BUCK.5V", "4.9 to 5.25 V (the buck gives about 5.07 V)"),
    Reading("the unit's 5 V", "LLC.HV", "4.5 to 5.5 V (a rough band: no document gives one)"),
    Reading("the Pi's 3.3 V", "LLC.LV", "under 0.5 V (no Pi connected yet)"),
)
# Specification section 8, step 7: with the Pi running, while the WebUI is used and the vanes move. The Pi's 5 V
# may sag a little under load, so its band starts lower than at the first power.
RUNNING_READINGS: tuple[Reading, ...] = (
    Reading("+12 V", "BUCK.Vin", "9 to 13 V"),
    Reading("the Pi's 5 V", "BUCK.5V", "4.8 to 5.25 V"),
)
# The power pins of the Pi's header (Raspberry Pi's GPIO pinout): each pin of a kind is joined to the others on the Pi.
PI_POWER_PINS: dict[str, tuple[int, ...]] = {
    "5 V": (2, 4),
    "3.3 V": (1, 17),
    "ground": (6, 9, 14, 20, 25, 30, 34, 39),
}


class PinCheck(NamedTuple):
    """A continuity check, made once the wires are on the Pi, that a power wire sits on a pin of its kind.

    Attributes:
        hole: The hole of the wire's strip on the board.
        pin: The Pi pin the wire should be on.
        twin: A pin of the same kind with no wire on it, which the probe can reach.
        supply: What the two pins carry.

    """

    hole: str
    pin: int
    twin: int
    supply: str


def pi_pin_checks(layout: BoardLayout = BOARD_LAYOUT) -> tuple[PinCheck, ...]:
    """Write the three continuity checks of specification section 8, step 5: the 5 V, 3.3 V and ground wires.

    Args:
        layout: The board layout.

    Returns:
        One check per power wire.

    Raises:
        ValueError: If a power wire goes to a pin of another kind.

    """
    used: set[int] = {wire.pin for wire in layout.pi_wires}
    checks: list[PinCheck] = []
    for net, supply in (("5V_PI", "5 V"), ("3V3", "3.3 V"), ("GND", "ground")):
        wire: PiWire = wire_for_net(net, layout)
        if wire.pin not in PI_POWER_PINS[supply]:
            raise ValueError(f"The {net} wire goes to Pi pin {wire.pin}, which is not a {supply} pin")
        twin: int = next(pin for pin in PI_POWER_PINS[supply] if pin not in used)
        checks.append(PinCheck(wire.hole, wire.pin, twin, supply))
    return tuple(checks)


# What the status LED means (specification section 8); every page that describes it prints this.
LED_MEANING: str = (
    "The status LED shows the power state the agent last read from the unit: at start-up, at each Refresh Status and "
    "after each command. The agent does not poll in the background, so after a change made with the unit's own remote "
    "the LED (and the WebUI) catch up at the next refresh."
)
# The steps of installing (specification section 8), in order. Page 11 writes them; other pages refer to them by key.
# The lid goes on after the readings with the Pi running and before the case is fixed to the unit (round 3, 2.1).
INSTALL_STEPS: tuple[str, ...] = (
    "breaker-off",
    "open",
    "plug-in",
    "first-power",
    "wires-on",
    "power-on",
    "commission",
    "close-lid",
    "mount",
    "first-day",
)


def install_step(key: str) -> int:
    """Give the number of one step of installing.

    Args:
        key: Its key, such as `open`.

    Returns:
        Its number, from 1.

    """
    return INSTALL_STEPS.index(key) + 1


class Command(NamedTuple):
    """A command the guide prints.

    Attributes:
        key: Name the pages look it up by.
        text: The command.
        where: Where it is typed.
        expect: What it should print or do.

    """

    key: str
    text: str
    where: str
    expect: str


LED_TEST_BLINKS: int = 3
BOOTSTRAP_STEPS: int = 8
ONE_CORE_SETTING: str = "maxcpus=1"
ALL_CORES_OPT_OUT: str = "AC_PI_ALL_CORES=1"
# The account Raspberry Pi Imager creates, the script `make bootstrap-rpi` runs on the Pi, the only Wi-Fi band the
# Pi has, and the ports of the agent (src/ac_control/rpi_agent/server.py) and of the WebUI (src/ac_control/cli.py).
PI_USER: str = "pi"
BOOTSTRAP_SCRIPT: str = "deploy/rpi-bootstrap.sh"
WIFI_BAND: str = "2.4 GHz"
AGENT_PORT: int = 8081
WEBUI_PORT: int = 8000
AGENT_SERVICE: str = "ac-rpi-agent.service"
COMMANDS: tuple[Command, ...] = (
    Command(
        "bootstrap",
        f"make bootstrap-rpi RPI_HOST={PI_USER}@<pi>",
        "on your computer, in the ac-control folder",
        f"{BOOTSTRAP_SCRIPT} runs on the Pi and prints [1/{BOOTSTRAP_STEPS}] to [{BOOTSTRAP_STEPS}/{BOOTSTRAP_STEPS}]",
    ),
    Command(
        "reboot", f"ssh -t {PI_USER}@<pi> 'sudo reboot'", "on your computer", "the Pi restarts with the new settings"
    ),
    Command("cores", "nproc", "on the Pi, over SSH", "prints 1"),
    Command(
        "health",
        f"curl http://<pi>:{AGENT_PORT}/api/health",
        "on your computer",
        '"mock_mode": false, and under "gpio" "mock_mode": false',
    ),
    Command(
        "led-test",
        f"curl -fsS -X POST http://127.0.0.1:{AGENT_PORT}/api/led/test",
        "on the Pi, over SSH",
        f'the LED blinks {number_word(LED_TEST_BLINKS)} times and the reply says "driven": true',
    ),
    Command("poweroff", "sudo poweroff", "on the Pi, over SSH", "wait for the green light to stop, then unplug USB"),
    Command("shutdown", f"ssh -t {PI_USER}@<pi> 'sudo poweroff'", "on your computer", "the Pi shuts down"),
    # The Pi's own start time: the agent's "uptime_seconds" also starts again after an update or an agent restart.
    Command("uptime", "uptime -s", "on the Pi, over SSH", "the date and time the Pi last started"),
    # The agent's state read with `?refresh=1`, which polls the unit at once and sends the handshake again if the link
    # is down (src/ac_control/rpi_agent/server.py, `GET /api/state`).
    # "unanswered" lists each reading whose value is not the unit's answer to the agent's latest request for it (both
    # from start-up, until answered), so the room temperature counts only with that list empty.
    Command(
        "state",
        f'curl "http://<pi>:{AGENT_PORT}/api/state?refresh=1"',
        "on your computer",
        'under "state", "connected": true, "room_temp" (the room in °C) and "unanswered": []',
    ),
    # The serial speed: one file on the Pi that the agent's unit reads at each start (AGENT_SETTINGS_FILE), written or
    # removed and the agent restarted, in one command each, as deploy/systemd/ac-rpi-agent.service gives them.
    Command(
        "speed-9600",
        f"ssh -t {PI_USER}@<pi> 'echo {UART_SPEED_VARIABLE}={UART_OTHER_SPEED} | sudo tee {AGENT_SETTINGS_FILE} && "
        f"sudo systemctl restart {AGENT_SERVICE}'",
        "on your computer",
        f'after about {AGENT_START_WAIT:g} s the health reply shows "baudrate": {UART_OTHER_SPEED}',
    ),
    Command(
        "speed-2400",
        f"ssh -t {PI_USER}@<pi> 'sudo rm {AGENT_SETTINGS_FILE} && sudo systemctl restart {AGENT_SERVICE}'",
        "on your computer",
        f'after about {AGENT_START_WAIT:g} s the health reply shows "baudrate": {UART_DEFAULT_SPEED}',
    ),
)


def command(key: str) -> Command:
    """Give one command.

    Args:
        key: Its key, such as `led-test`.

    Returns:
        The command.

    Raises:
        KeyError: If there is no such command.

    """
    for item in COMMANDS:
        if item.key == key:
            return item
    raise KeyError(f"No command {key!r}")


class Part(NamedTuple):
    """One part of one controller.

    Attributes:
        name: What the guide calls it.
        product: Maker, part number or description.
        quantity: How many, in words or with a unit.

    """

    name: str
    product: str
    quantity: str


PARTS: tuple[Part, ...] = (
    Part("Raspberry Pi", f"{PI_BOARD.model} with a {PI_HEADER} male header", "1"),
    Part("microSD card", "for Raspberry Pi OS Lite", "1"),
    Part(
        "Interface board",
        f"ElectroCookie mini solderable breadboard, {MINI_BOARD.length:g} x {MINI_BOARD.width:g} mm",
        "1",
    ),
    Part("Buck converter", BUCK_CONVERTER.product, "1"),
    Part("Level converter", LEVEL_CONVERTER.product, "1"),
    Part(
        "Male header strip", "2.54 mm, two 6-pin pieces for the level converter; the buck comes with its own", "12 pins"
    ),
    Part("R1", f"{RESISTOR_PART.product}, {RESISTOR_PART.value}", "1"),
    Part("LED", f"{LED_PART.product}, {LED_PART.description}", "1"),
    Part(
        "Pi wires",
        "ELEGOO female-to-female jumpers, each cut to length",
        str(len(BOARD_LAYOUT.pi_wires)),
    ),
    Part("Link", LINK_WIRE, f"about {LINK_OFFCUT:g} mm"),
    Part(
        "Cable",
        f"{CABLE.product}, {CABLE.cores} cores, {CABLE.awg} AWG",
        f"the run + {CABLE.spare_length + PRACTICE_SCRAP + LINK_OFFCUT:g} mm",
    ),
    Part("Plug housing", CABLE.housing, "1"),
    Part(f"Inline fuse {FUSE_NAME}", "DC fuse and holder, rating unverified", "1"),
    Part("Crimp contacts", CABLE.contact, f"{CABLE.cores}, plus practice pieces"),
    # One row per screw size: what the screws of that size hold, and how many there are.
    *(
        Part(
            "Screws",
            f"{size}, {join_words([screw.holds for screw in CASE_SCREWS if screw.size == size])}",
            str(sum(screw.count for screw in CASE_SCREWS if screw.size == size)),
        )
        for size in dict.fromkeys(screw.size for screw in CASE_SCREWS)
    ),
    Part(
        "Cable tie",
        f"no wider than {CABLE_TIE_WIDTH:g} mm, about {CABLE_TIE_THICKNESS:g} mm thick, {CABLE_TIE_MIN_LENGTH:g} mm "
        "or longer",
        "1",
    ),
    Part("Mounting strips", "removable adhesive strips", "1 set"),
)


FIRST_CRIMPER: str = "DxCRIMP kit's JST-PH die"
JST_CRIMP_TOOL: str = "JST WC-620"


def tools() -> tuple[str, ...]:
    """List the tools and supplies the pages use, for page 3; the bill of materials gives a line to each.

    Returns:
        One entry per tool or group of tools, the last one what only a failed crimp needs.

    """
    return (
        "Soldering iron, stand, rosin-core solder, desoldering braid, eye protection and fume extraction",
        f"flush cutters, pliers, a {CABLE.awg} AWG wire stripper and a knife for the jacket",
        f"a crimp tool, the {FIRST_CRIMPER} or {JST_CRIMP_TOOL} ({page_ref('cable')})",
        "a multimeter with continuity, resistance, DC volts and diode test",
        f"a {CABLE.test_header} test header",
        "a current-limited 12 V bench supply, insulated leads and an inrush recorder",
        "an M2.5 tap and tap wrench; a screwdriver",
        "a magnifier, calipers and a tape measure",
        f"a {pull_test_mass()} weight",
        "a 3D printer and PETG; a computer with a card reader; a USB supply and cable, and a USB power meter if you "
        "have one, for the desk setup only",
        "masking tape, paint, a cleaning wipe and a cardboard box to rest the case on",
        "If crimping fails: the factory-crimped leads, heat-shrink tubing and a heat gun",
    )


def shared_colours_text(layout: BoardLayout = BOARD_LAYOUT) -> str:
    """Point out the colours that a wire to the Pi and a cable core share, and where each of the pair goes.

    Args:
        layout: The board layout.

    Returns:
        Such as `Two colours come twice: black (wire A10, core C10) and blue (wire A3, core J3).`

    Raises:
        ValueError: If no colour is shared, so that there is nothing to point out.

    """
    pairs: list[str] = []
    for core in sorted(layout.cores, key=lambda item: item.pin):
        colour: str = cn105_pin(core.pin).core
        for wire in layout.pi_wires:
            if wire.colour == colour:
                pairs.append(f"{colour} (wire {wire.hole}, core {core.hole})")
    if not pairs:
        raise ValueError("No wire shares a colour with a core")
    return f"{capitalized(number_word(len(pairs)))} colours come twice: {join_words(pairs)}."


# The package version this guide is printed for: the installed ac-control's metadata, which uv builds from
# pyproject.toml.
PROJECT_VERSION: str = version("ac-control")
# The project's public repository, where the files the guide names are kept and where problems are reported.
REPOSITORY_URL: str = "https://github.com/mxlei01/ac-control"
# Where the files the guide names come from: the guide names its version and the repository.
PROJECT_FOLDER: str = (
    f"This guide is for ac-control {PROJECT_VERSION}: the setup script, case files, WebUI files and bill of materials "
    f"are in its repository, {REPOSITORY_URL}."
)
MINISPLITPI_URL: str = "https://www.zakon.org/robert/projects/MiniSplitPi/"
MINISPLITPI_CODE_URL: str = "https://github.com/hobbez/MiniSplitPi"


class GuidePage(NamedTuple):
    """One page of the guide.

    Attributes:
        key: Name the code looks it up by.
        number: Page number.
        title: Title in the page header.
        subtitle: Subtitle under it.

    """

    key: str
    number: int
    title: str
    subtitle: str


# One entry per page, each on its own lines, so that edits to two pages' titles never touch the same lines.
GUIDE_PAGES: tuple[GuidePage, ...] = (
    GuidePage(
        "overview",
        1,
        "What you are building",
        "A Pi Zero 2 W on a small interface board in a printed case, plugged into the indoor unit's CN105 and "
        "powered from it.",
    ),
    GuidePage(
        "circuit",
        2,
        "The circuit",
        "MiniSplitPi with F1 in the red lead. Verify the fuse rating before connecting the controller to CN105.",
    ),
    GuidePage(
        "parts",
        3,
        "Step 1: Parts and how to tell them apart",
        "Sort one controller's parts and tools, check the converter pads, the LED's flat, R1's bands and the plug.",
    ),
    GuidePage(
        "pi-setup",
        4,
        "Step 2: Set the Pi up on the desk",
        "Flash the card, boot the bare Pi from USB, run the setup script, check it, then power it off.",
    ),
    GuidePage(
        "board",
        5,
        "Step 3: Check the bare board and its holes",
        "Check a real board at 100 % actual size before printing the case, test its strips and map every hole.",
    ),
    GuidePage(
        "case-print",
        6,
        "Step 4: Print and prepare the case",
        f"Print the base and lid, check the base at actual size, and tap all {number_word(TAPPED_HOLES)} M2.5 pilot "
        "holes.",
    ),
    GuidePage(
        "wire-prep",
        7,
        "Step 5: Cut and tin the link and Pi wires",
        f"Make the B6-B10 ground link and cut, strip and tin the {number_word(len(BOARD_LAYOUT.pi_wires))} jumper "
        "wires to the Pi.",
    ),
    GuidePage(
        "soldering",
        8,
        "Step 6: Solder the parts onto the board",
        "Solder the link, R1, buck converter, level converter and LED in order (joints 1 to 22 underneath).",
    ),
    GuidePage(
        "solder-wires",
        9,
        "Step 7: Solder the seven Pi wires",
        "Solder the seven tinned jumper wires into A3, A4, A5, A10, A11, I9 and J16 (joints 23 to 29).",
    ),
    GuidePage(
        "cable-measure",
        10,
        "Step 8: Measure the run and mark cavity 1",
        "Choose the spot on the unit's side, switch the breaker off, mark Cavity 1 over CN105 and cut the cable.",
    ),
    GuidePage(
        "cable",
        11,
        "Step 9: Crimp and seat the CN105 plug",
        f"Practise and pull-test a crimp, then crimp the {number_word(CABLE.cores)} cores and seat them in the PA "
        "housing.",
    ),
    GuidePage(
        "solder-cores",
        12,
        "Step 10: Solder the five cable cores",
        "Strip the board end, check the plug on continuity and solder the five cores (joints 30 to 34).",
    ),
    GuidePage(
        "meter-checks",
        13,
        "Step 11: Meter checks before any power",
        f"{capitalized(number_word(len(METER_CHECKS)))} checks with the cable unplugged and the Pi wires off the Pi. "
        "Do every one.",
    ),
    GuidePage(
        "assembly",
        14,
        "Step 12: Assemble the case",
        "Mount the Pi and the board on their posts, tie the cable jacket down and leave the Pi wires taped off.",
    ),
    GuidePage(
        "bench-supply",
        15,
        "Step 13: Test the buck on the bench",
        "Use the test header and a current-limited 12 V supply. Leave the Pi, USB and indoor unit disconnected.",
    ),
    GuidePage(
        "bench-load",
        16,
        "Step 14: Measure the Pi load",
        "Power just the Pi and buck on the bench. Capture startup and Wi-Fi current and the voltage at the Pi.",
    ),
    GuidePage(
        "fuse",
        17,
        "Step 15: Verify and fit the inline fuse",
        "F1 rating unverified. Stop until the source data and bench readings support a specific fuse and holder.",
    ),
    GuidePage(
        "fuse-check",
        18,
        "Step 16: Verify the fused cable",
        "Check F1 in the red lead and repeat the bench test. Disconnect the supply and Pi before installation.",
    ),
    GuidePage(
        "install",
        19,
        "Step 17: Plug in and test first power",
        "Breaker off, plug into CN105, close the unit and take four DC voltage readings without the Pi.",
    ),
    GuidePage(
        "wires-on",
        20,
        "Step 18: Plug the wires onto the Pi and check three pins",
        f"Breaker off: push the {number_word(len(BOARD_LAYOUT.pi_wires))} wires onto the enlarged Pi header and check "
        "three power pins. The lid stays off.",
    ),
    GuidePage(
        "commissioning",
        21,
        "Step 19: Commission, then close the lid and fix the case",
        "Lid off: switch on, check Wi-Fi, LED and WebUI and two voltages. Then shut down, screw the lid on, fix the "
        "case.",
    ),
    GuidePage(
        "troubleshooting",
        22,
        "Troubleshooting and check log",
        "What to check when something is wrong, plus a printable bench and commissioning log sheet.",
    ),
)


def guide_page(key: str) -> GuidePage:
    """Give one page of the guide.

    Args:
        key: Its key, such as `meter-checks`.

    Returns:
        The page.

    Raises:
        KeyError: If there is no such page.

    """
    for page in GUIDE_PAGES:
        if page.key == key:
            return page
    raise KeyError(f"No guide page {key!r}")


def page_number(key: str) -> int:
    """Give a page's number for a cross-reference.

    Args:
        key: The page's key.

    Returns:
        Its number.

    """
    return guide_page(key).number


def page_ref(key: str) -> str:
    """Write a cross-reference such as `page 8`, which the text helpers turn into a link.

    Args:
        key: The page's key.

    Returns:
        `page N`.

    """
    return f"page {page_number(key)}"


# Specification section 9, with three corrections after the last reading: rule 1 names the breaker that feeds the
# unit (many indoor units have none of their own), rule 2 says when USB power is needed again and that the cable
# comes out under rule 1, and rule 3 says what not knowing CN105's isolation means while the unit has power. Rule 4's
# page comes from the page table. Rule 1 opens with the reason for the breaker: the mains inside the unit. Rule 6 says
# that the work may void the unit's warranty.
SAFETY_RULES: tuple[str, ...] = (
    "Mains voltage inside the indoor unit can kill. Switch off the breaker that feeds it (often the outdoor unit's) "
    "and wait five minutes before you open the unit, plug the cable in or pull it out.",
    f"Never power the Pi from USB while its pin-{wire_for_net('5V_PI').pin} wire is connected. The buck converter can "
    "push current backwards. If the Pi ever needs USB power again (on the desk after re-flashing, say), first unplug "
    f"the cable as rule 1 says and pull the wire off Pi pin {wire_for_net('5V_PI').pin}.",
    "While the controller is plugged into the unit, connect nothing else to the Pi: no USB, no HDMI, no keyboard. "
    "Whether CN105's ground is isolated from the mains is not documented: while the unit has power, touch the board, "
    "the cable and the Pi only with the meter's probes.",
    f"Do every meter check on {page_ref('meter-checks')} before the first power, and the first power without the Pi.",
    "12 V on the Pi's 5 V pin destroys the Pi; a short from CN105's 12 V to ground has blown a fusible resistor inside "
    "an indoor unit (one documented case, an MSZ-GE). Keep bare wire ends apart.",
    "Work on the unit is at your own risk and may void its warranty; if you are not comfortable opening it, do not.",
)


class Claim(NamedTuple):
    """One statement of what is and is not proven.

    Attributes:
        status: `Proven by others`, `Calculated, not measured` or `Not proven`.
        text: The statement.

    """

    status: str
    text: str


# Specification section 10, word for word.
PROOF: tuple[Claim, ...] = (
    Claim(
        "Proven by others",
        "MiniSplitPi ran the original circuit without F1 on a Pi Zero W on five MSZ-GE indoor units.",
    ),
    Claim(
        "Proven by others",
        'Mitsubishi\'s own CN105 interfaces (MAC-5xx, PAC-USWHS002-WF-2) take "DC 12.7 V, max 2 W" from the same '
        "connector: that is what those accessories draw, not a published rating of the connector.",
    ),
    Claim("Proven by others", "Mitsubishi's WF-2 submittal lists the MSZ-GL family as compatible."),
    Claim(
        "Calculated, not measured",
        "A Zero 2 W limited to one core should draw about 0.8 W idle and about 1.7 W with its processor busy from "
        "CN105 (the buck converter's datasheet shows about 75 to 80 % efficiency at these loads). Wi-Fi bursts may "
        "briefly take more than 2 W.",
    ),
    Claim(
        "Not proven",
        "Nobody has reported a Zero 2 W on CN105, or this circuit on an MSZ-GL06NA-U2, the target unit. Mitsubishi's "
        "chart for the WF-2 together with a thermostat receiver names only the MSZ-GL**NA-U1, and its service manual "
        "says the -U2 has a different indoor control board and power board from the -U1, so what holds for other "
        "MSZ-GL units may not hold for it.",
    ),
    Claim(
        "Not proven",
        "Nothing in this repository has been built, powered or run on a Pi, and the agent has never talked to a real "
        "indoor unit.",
    ),
    Claim(
        "Not proven",
        "The ElectroCookie board and the two modules have not been measured against the drawing values. The case "
        "has not been printed.",
    ),
)
# The rows whose A-E strips carry the board's ground: the level converter's and the buck's GND pins, joined by the link.
GROUND_ROWS: tuple[int, ...] = tuple(
    sorted({strip_of(hole_of(terminal))[0] for terminal in ("LLC.GND_LV", "BUCK.GND")})
)
# What the setup script changes beyond the circuit (page 4), and how it compares with MiniSplitPi's set-up (its
# write-up turns Bluetooth off with dtoverlay=disable-bt and sets the Pi's power LED not to show drive activity).
SOFTWARE_DIFFERENCES: str = (
    "Bluetooth is off for the full UART, as in MiniSplitPi; audio, camera and display detection are off; the Pi's own "
    "LED is left as it is."
)
DIFFERENCES: tuple[str, ...] = (
    "No push button: MiniSplitPi's shut the Pi down through GPIO3. This design has no physical switch; the Pi is shut "
    "down over SSH instead.",
    f"{PI_BOARD.model} instead of the Zero W. The setup script limits it to one CPU core so that it draws about what "
    "a Zero W does.",
    "MiniSplitPi's four ground wires besides its button's (pins 6, 14 and 20, and pin 9 for the LED) become two: "
    f"the board's ground (rows {join_words([str(row) for row in GROUND_ROWS])}, joined by the link), where CN105's "
    f"ground and the buck's return meet, goes to pin {wire_for_net('GND').pin}; the LED's cathode strip "
    f"(row {strip_of(BOARD_LAYOUT.led_cathode)[0]} {strip_of(BOARD_LAYOUT.led_cathode)[1]}) has its own wire to pin "
    f"{wire_for_net('LED_RETURN').pin}.",
    f"MiniSplitPi wires its LED pin {wire_for_net('LED_DRIVE').pin}, LED, resistor, pin "
    f"{wire_for_net('LED_RETURN').pin}. Ours is pin {wire_for_net('LED_DRIVE').pin}, resistor, LED, pin "
    f"{wire_for_net('LED_RETURN').pin}: the same series circuit.",
    "The parts sit on a small solderable breadboard in a printed case instead of loose jumpers in a Lego box.",
    f"Fit inline fuse {FUSE_NAME} near CN105 pin 1 in the red core. Its rating is unverified. Never bypass it.",
)


class PiFallback(NamedTuple):
    """The Pi MiniSplitPi ran on CN105, which takes this build's wires if the unit cannot carry the Zero 2 W.

    Attributes:
        model: Model name.
        system: The Raspberry Pi OS to flash it with (a Zero W cannot run the 64-bit one).
        imager: The device Raspberry Pi Imager lists for it.

    """

    model: str
    system: str
    imager: str


PI_FALLBACK: PiFallback = PiFallback("Raspberry Pi Zero W", "Raspberry Pi OS Lite (32-bit)", "Raspberry Pi Zero")
# Time to let the Pi shut down before its power is cut (sudo poweroff over SSH).
POWEROFF_WAIT: float = 30.0


def outer_strips(holes: list[str], layout: BoardLayout = BOARD_LAYOUT) -> str:
    """Name the live strips beside a group of probe holes, which a tip that slips out of the group would reach.

    Args:
        holes: Holes on neighbouring strips of one half of the board, such as `B3` and `B4`.
        layout: The board layout.

    Returns:
        Such as `row 5 (the Pi's 3.3 V)`; strips that carry nothing are left out.

    """
    half: str = strip_of(holes[0])[1]
    rows: set[int] = {strip_of(hole)[0] for hole in holes}
    sides: list[int] = sorted({row + step for row in rows for step in (-1, 1)} - rows)
    return join_words(
        [
            f"row {side} ({strip_carries(side, half, layout)})"
            for side in sides
            if 1 <= side <= MINI_BOARD.rows and strip_carries(side, half, layout) != "nothing"
        ]
    )


# Page 22's two symptoms that tell a link that is down from a reading that is not answered: while the link is down
# the agent may list both readings as unanswered, so a name there points to the red note's row only with the link up.
SILENT_SYMPTOM: str = (
    '"connected": false ("unanswered" may then list both readings; that is expected while the link is down)'
)
UNANSWERED_SYMPTOM: str = (
    'A red note on the card, or a name in "unanswered" while "connected" is true: the unit did not answer the room '
    "temperature or compressor status"
)


def _troubleshooting(layout: BoardLayout) -> tuple[tuple[str, str], ...]:
    """Write the troubleshooting lines of the specification's section 8 from the layout.

    Args:
        layout: The board layout.

    Returns:
        `(symptom, what to check)` pairs.

    """
    tx, rx = core_for_net("UNIT_TX", layout).hole, core_for_net("UNIT_RX", layout).hole
    pi_tx, pi_rx = wire_for_net("PI_TX", layout), wire_for_net("PI_RX", layout)
    drive, back = wire_for_net("LED_DRIVE", layout), wire_for_net("LED_RETURN", layout)
    # Each powered reading rests the red tip in an empty hole of the strip: the first such hole names it here.
    pi_rests: list[str] = [seat_holes(f"PI.{pi_tx.pin}", layout)[0], seat_holes(f"PI.{pi_rx.pin}", layout)[0]]
    rests: str = join_words(pi_rests)
    unit_holes: list[str] = [
        seat_holes(f"CN105.{core.pin}", layout)[0] for core in (cable_core(5, layout), cable_core(4, layout))
    ]
    unit_rests: str = join_words(unit_holes)
    return (
        (
            "The Pi does not start",
            "Lid off and probes placed as above: measure the Pi's 5 V strip, red tip in "
            f"{either(seat_holes('BUCK.5V', layout))}, "
            f"black in {either(seat_holes(PROBE_GROUND, layout))}: about 5 V. A tip that slips to the next row can put "
            "12 V on the Pi.",
        ),
        (
            SILENT_SYMPTOM,
            f'Ask again with "?{command("state").text.split("?")[1]} first. If it stays false: the TX and RX cores '
            f"swapped at {rx} and {tx}, the wires on pins {pi_tx.pin} and {pi_rx.pin} swapped, or a level converter "
            f"problem. With the unit idle (lid off and probes placed as above, black in "
            f"{either(seat_holes(PROBE_GROUND, layout))}): {pi_tx.hole} and {pi_rx.hole} read about 3.3 V, red tips in "
            f"{rests}, where a slip reaches "
            f"{outer_strips(pi_rests, layout)}; {rx} and {tx} about 5 V, red tips in {unit_rests}, where a slip "
            f"reaches {outer_strips(unit_holes, layout)}. Only if those readings are right, every check on "
            f"{page_ref('meter-checks')} passed and it stays false: try {UART_OTHER_SPEED} baud, under this table.",
        ),
        (
            UNANSWERED_SYMPTOM,
            "Not a wiring fault: the link is up, and the settings request, which goes over the same two wires, was "
            "answered. The card shows the last value stored, or a placeholder if the unit has never reported one. Ask "
            "again (Refresh Status, or ?refresh=1). If it stays, the unit does not answer that request; the controller "
            "works without it: commands and the LED do not use that reading. Write it in the check log below (Step 19, "
            f"red note) and go on with {page_ref('commissioning')} where you were.",
        ),
        (
            "The LED stays dark in the LED test",
            f"The LED the wrong way round, or the wires on pins {back.pin} and {drive.pin}.",
        ),
        ("The LED does not match the unit", LED_MEANING),
        (
            "The Pi restarts by itself, or a reading with it running is out of its band",
            "The unit's supply may not carry this Pi (its draw is calculated, not measured). A "
            f"{PI_FALLBACK.model}, MiniSplitPi's board on CN105, takes the same "
            f"{number_word(len(layout.pi_wires))} wires and setup script. In Raspberry Pi Imager choose "
            f"Device {PI_FALLBACK.imager} and Raspberry Pi OS (other) > {PI_FALLBACK.system}; set the rest up on the "
            f"desk as {page_ref('pi-setup')} describes, its header fitted as that page says and nothing on it; take "
            "the installed Pi off as safety rules 1 and 2 say.",
        ),
        (
            "You need to switch the breaker off",
            f"If the Pi answers, shut it down first: {command('shutdown').text}, then wait {POWEROFF_WAIT:g} s. This "
            "design has no button to do it, as MiniSplitPi's had; a power cut is otherwise like an outage.",
        ),
    )


TROUBLESHOOTING: tuple[tuple[str, str], ...] = _troubleshooting(BOARD_LAYOUT)


def _troubleshooting_fix() -> str:
    """Write the troubleshooting card's lead-in: every fix needs hands on the board, every reading the lid off.

    Returns:
        The lead-in, its page references written when it is called.

    """
    return (
        f"{LID_REOPEN} Every fix: shut the Pi down if it answers (last row), switch the breaker off, tape the note "
        f"over it, wait five minutes and take the lid off. To solder, also unplug the cable ({page_ref('install')}, "
        f"card 2) and do every check on {page_ref('meter-checks')} again before power. A Pi re-flashed on USB follows "
        "safety rule 2."
    )


TROUBLESHOOTING_FIX: str = _troubleshooting_fix()
# Page 22, under the troubleshooting table: what to do when the unit still does not answer the handshake.
SPEED_TITLE: str = f'"connected" still false after the readings in that row: try {UART_OTHER_SPEED} baud.'


def command_lines(text: str, width: float, size: float = BODY_SIZE) -> tuple[str, ...]:
    """Print a command on as few lines as fit, breaking it only after a `&&`, the rest indented by two spaces.

    A break after `&&` is safe however the reader types it: as one line with a space, or with Enter at the break, where
    the open single quote makes the shell ask for the rest and the remote shell takes a new line after `&&`.

    Args:
        text: The command, as it is typed.
        width: Width the Courier text must fit in.
        size: Font size.

    Returns:
        The lines; joined with single spaces once the indent is taken off, they give the command word for word.

    Raises:
        ValueError: If a part between two `&&` does not fit on a line of its own.

    """
    parts: list[str] = text.split(" && ")
    lines: list[str] = [parts[0]]
    for part in parts[1:]:
        joined: str = f"{lines[-1]} && {part}"
        if pdfmetrics.stringWidth(joined, "Courier", size) <= width:
            lines[-1] = joined
        else:
            lines[-1] += " &&"
            lines.append(f"  {part}")
    for line in lines:
        _require_fit(line, "Courier", size, width)
    return tuple(lines)


def _speed_steps(layout: BoardLayout = BOARD_LAYOUT) -> tuple[tuple[str, str], ...]:
    """Write the steps that set the agent to 9600 baud and back to 2400, as page 22 prints them.

    The speed is a setting of the agent, kept in one file on the Pi's card (`AGENT_SETTINGS_FILE`): one command
    writes it and restarts the agent, one removes it and restarts the agent. The two UART wires on the Pi's header
    are looked at again first, because no meter reading tells them apart. The steps also say that sudo may ask for a
    password, what to do when curl cannot connect to the agent yet, where to go on when the unit answers at 9600, and
    that a unit that answers at neither speed ends the work at the bench, logged and reported in an issue: that is
    the case in which the project copies SwiCago's library in. Each paragraph is worded to keep page 22 within its
    height at the body size, so the Markdown documents, not this page, cite where what copying the library in would
    take is set out.

    Args:
        layout: The board layout.

    Returns:
        `(kind, text)` pairs: `text` is a paragraph and `command` a command as it is typed.

    """
    pi_tx, pi_rx = wire_for_net("PI_TX", layout), wire_for_net("PI_RX", layout)
    return (
        (
            "text",
            f"Only if every check on {page_ref('meter-checks')} passed. Look again at the Pi's header first: "
            f"{pi_tx.colour} on pin {pi_tx.pin}, {pi_rx.colour} on pin {pi_rx.pin} (no meter reading tells them "
            f"apart). The unit may answer only at {UART_OTHER_SPEED} baud (the MSZ-GL is reported at "
            f"{UART_DEFAULT_SPEED}). {capitalized(command('speed-9600').where)}, type this as one line (sudo may ask "
            f"for the {PI_USER} account's password):",
        ),
        ("command", command("speed-9600").text),
        (
            "text",
            f"Wait about {AGENT_START_WAIT:g} s (the agent answers only once it has opened the port and tried the "
            "handshake), then:",
        ),
        ("command", command("health").text),
        (
            "text",
            f'It shows "baudrate": {UART_OTHER_SPEED}; if curl cannot connect yet, wait a few seconds and run it '
            f"again. Ask again with {command('state').text}. If it answers, write the speed in the check log and go "
            f"on with {page_ref('commissioning')} where you were (a re-flashed or replacement Pi starts at "
            f"{UART_DEFAULT_SPEED}). If not, go back to {UART_DEFAULT_SPEED}:",
        ),
        ("command", command("speed-2400").text),
        (
            "text",
            'If it answered at neither speed, stop there: shut the Pi down, switch the breaker off and write "neither '
            f'speed" in the check log. Report it in an issue at {REPOSITORY_URL.removeprefix("https://")}: that is '
            "when the project copies SwiCago's library in, builds it and ships it with its releases. Nothing more is "
            "tried at the bench.",
        ),
    )


def _check_glyphs(text: str) -> str:
    """Refuse text with a character the standard Helvetica fonts cannot print.

    Args:
        text: Text about to be drawn.

    Returns:
        The same text.

    Raises:
        ValueError: If a character is outside the WinAnsi (cp1252) set, such as an Ohm sign or a Unicode minus.

    """
    try:
        text.encode("cp1252")
    except UnicodeEncodeError as error:
        raise ValueError(f"Helvetica cannot print {text[error.start]!r} in {text!r}; write it in plain text") from error
    return text


def _require_fit(text: str, font_name: str, font_size: float, max_width: float) -> None:
    """Stop the build when a line of text is wider than the space reserved for it, or cannot be printed.

    Args:
        text: Line of text about to be drawn.
        font_name: ReportLab font name used to draw it.
        font_size: Font size in points.
        max_width: Available width in points.

    Raises:
        ValueError: If the rendered text is wider than `max_width`.

    """
    _check_glyphs(text)
    width: float = pdfmetrics.stringWidth(text, font_name, font_size)
    if width > max_width + 0.01:
        raise ValueError(f"Text is {width - max_width:.1f} pt too wide for its box: {text!r}")


def _wrap_words(
    text: str, font_name: str, size: float, width: float, first_width: float | None = None
) -> tuple[str, ...]:
    """Break text at spaces into lines no wider than a given width.

    A number and its unit (mm, %, kOhm, V, kg, N, W) stay together on one line, and so do `page` or `pages` and the
    number after it, so that a page reference stays one link.

    Args:
        text: Text to wrap.
        font_name: ReportLab font name.
        size: Font size in points.
        width: Maximum line width in points.
        first_width: Maximum width of the first line, when something precedes it on that line.

    Returns:
        The lines; none for empty text.

    Raises:
        ValueError: If a single word is wider than its line.

    """
    tokens: list[str] = []
    for word in text.split():
        if tokens and tokens[-1][-1].isdigit() and word.rstrip(".,;:)") in ("mm", "%", "kOhm", "V", "kg", "N", "W"):
            tokens[-1] = f"{tokens[-1]} {word}"
        elif tokens and tokens[-1].lstrip("(").lower() in ("page", "pages") and word[0].isdigit():
            tokens[-1] = f"{tokens[-1]} {word}"
        else:
            tokens.append(word)
    lines: list[list[str]] = []
    for token in tokens:
        limit: float = first_width if len(lines) == 1 and first_width is not None else width
        if lines and pdfmetrics.stringWidth(" ".join([*lines[-1], token]), font_name, size) <= limit:
            lines[-1].append(token)
        else:
            lines.append([token])
    # A lone short token on the last line takes the previous line's last token with it, when both still fit.
    if len(lines) > 1 and len(lines[-1]) == 1 and len(lines[-2]) >= 3:
        moved: list[str] = [lines[-2][-1], *lines[-1]]
        if pdfmetrics.stringWidth(" ".join(moved), font_name, size) <= width:
            lines[-2:] = [lines[-2][:-1], moved]
    joined: tuple[str, ...] = tuple(" ".join(line) for line in lines)
    for index, line in enumerate(joined):
        _require_fit(line, font_name, size, first_width if index == 0 and first_width is not None else width)
    return joined


def _text(
    c: canvas.Canvas,
    x: float,
    y: float,
    text: str,
    font: str = "Helvetica",
    size: float = BODY_SIZE,
    colour: str = INK,
    align: str = "left",
    max_width: float | None = None,
) -> float:
    """Draw one line of text, after checking its glyphs and, when given, its width.

    Args:
        c: ReportLab canvas.
        x: X of the left end, the centre or the right end, as `align` says.
        y: Baseline.
        text: The text.
        font: Font name.
        size: Font size.
        colour: Fill colour.
        align: `left`, `centre` or `right`.
        max_width: Width it must fit in.

    Returns:
        Its width.

    Raises:
        ValueError: If the alignment is unknown.

    """
    _require_fit(text, font, size, max_width if max_width is not None else PAGE_W)
    c.setFillColor(colors.HexColor(colour))
    c.setFont(font, size)
    if align == "left":
        c.drawString(x, y, text)
    elif align == "centre":
        c.drawCentredString(x, y, text)
    elif align == "right":
        c.drawRightString(x, y, text)
    else:
        raise ValueError(f"Unknown alignment {align!r}")
    return pdfmetrics.stringWidth(text, font, size)


def _link_page_refs(c: canvas.Canvas, line: str, x: float, y: float, font: str, size: float) -> None:
    """Make every `page N` in a drawn line a link to that page.

    Args:
        c: ReportLab canvas.
        line: The line as drawn, left-aligned.
        x: Its left end.
        y: Its baseline.
        font: Its font.
        size: Its size.

    """
    for match in re.finditer(r"\bpage (\d+)\b", line):
        number: int = int(match.group(1))
        if not 1 <= number <= len(GUIDE_PAGES):
            continue
        left: float = x + pdfmetrics.stringWidth(line[: match.start()], font, size)
        right: float = left + pdfmetrics.stringWidth(match.group(0), font, size)
        c.linkRect("", f"page-{number}", (left - 1, y - 2.5, right + 1, y + size), relative=0, thickness=0)


def _text_block_height(lines: int, size: float, leading: float) -> float:
    """Give the height of a block of lines from the top of its capitals to the bottom of its descenders.

    Args:
        lines: Number of lines.
        size: Font size.
        leading: Distance between baselines.

    Returns:
        The height in points.

    """
    return (lines - 1) * leading + 0.98 * size if lines else 0.0


def _draw_paragraph(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    text: str,
    size: float = BODY_SIZE,
    leading: float | None = None,
    font: str = "Helvetica",
    colour: str = INK,
    bottom: float | None = None,
) -> float:
    """Draw wrapped body text, link its page references and return where the next line would go.

    Args:
        c: ReportLab canvas.
        x: Left edge in points.
        y: Baseline of the first line.
        width: Line width in points.
        text: Text to wrap.
        size: Font size, at least `MIN_BODY_SIZE`.
        leading: Distance between baselines; 1.25 times the size when not given.
        font: Font name.
        colour: Text colour.
        bottom: Lowest page y the descenders of the last line may reach.

    Returns:
        The baseline below the last line.

    Raises:
        ValueError: If the size is below `MIN_BODY_SIZE` or the text runs below `bottom`.

    """
    if size < MIN_BODY_SIZE:
        raise ValueError(f"Body text must be {MIN_BODY_SIZE:g} pt or larger, not {size:g} pt: {text[:40]!r}")
    step: float = leading if leading is not None else round(size * 1.25, 2)
    lines: tuple[str, ...] = _wrap_words(text, font, size, width)
    if bottom is not None and lines and y - (len(lines) - 1) * step - 0.22 * size < bottom:
        raise ValueError(f"Paragraph runs {bottom - (y - (len(lines) - 1) * step - 0.22 * size):.1f} pt too low")
    for line in lines:
        _text(c, x, y, line, font, size, colour)
        _link_page_refs(c, line, x, y, font, size)
        y -= step
    return y


def _paragraph_height(
    text: str, width: float, size: float = BODY_SIZE, leading: float | None = None, font: str = "Helvetica"
) -> float:
    """Measure the space a paragraph takes, from its first baseline to the next paragraph's.

    Args:
        text: The text.
        width: Line width.
        size: Font size.
        leading: Distance between baselines; 1.25 times the size when not given.
        font: The font it is drawn in, which sets where its lines wrap.

    Returns:
        Number of lines times the leading.

    """
    step: float = leading if leading is not None else round(size * 1.25, 2)
    return len(_wrap_words(text, font, size, width)) * step


def _draw_steps(
    c: canvas.Canvas,
    x: float,
    y: float,
    width: float,
    steps: tuple[str, ...],
    size: float = BODY_SIZE,
    leading: float | None = None,
    first: int = 1,
    gap: float = 3.0,
    bottom: float | None = None,
    marker: str = "number",
) -> float:
    """Draw a numbered (or bulleted) list: the markers in a column of their own, the text wrapped beside them.

    Args:
        c: ReportLab canvas.
        x: Left edge of the markers.
        y: Baseline of the first line.
        width: Width including the marker column.
        steps: The items.
        size: Font size.
        leading: Distance between baselines.
        first: Number of the first item.
        gap: Extra space between items.
        bottom: Lowest page y the last item may reach.
        marker: `number` or `bullet`.

    Returns:
        The baseline below the last item.

    """
    indent: float = size * 1.7
    step: float = leading if leading is not None else round(size * 1.25, 2)
    for index, item in enumerate(steps):
        label: str = f"{first + index}" if marker == "number" else "-"
        _text(c, x + indent - 4, y, label, "Helvetica-Bold", size, TEAL, "right")
        y = _draw_paragraph(c, x + indent, y, width - indent, item, size, step, bottom=bottom) - gap
    return y + gap


def _draw_section_box(c: canvas.Canvas, x: float, y: float, w: float, h: float, title: str) -> None:
    """Draw a titled card.

    Args:
        c: ReportLab canvas.
        x: Left edge in points.
        y: Bottom edge in points.
        w: Width in points.
        h: Height in points.
        title: Card title.

    """
    c.saveState()
    c.setFillColor(colors.HexColor(CARD_FILL))
    c.setStrokeColor(colors.HexColor(RULE))
    c.setLineWidth(1)
    c.roundRect(x, y, w, h, 6, fill=1, stroke=1)
    c.setFillColor(colors.HexColor("#1e293b"))
    c.roundRect(x, y + h - CARD_TITLE_H, w, CARD_TITLE_H, 6, fill=1, stroke=0)
    c.rect(x, y + h - CARD_TITLE_H, w, 10, fill=1, stroke=0)
    c.restoreState()
    _text(c, x + 10, y + h - 15, title, "Helvetica-Bold", 10, "#ffffff", max_width=w - 20)


def _draw_card(c: canvas.Canvas, x: float, top: float, w: float, bottom: float, title: str) -> float:
    """Draw a titled card between two heights.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        w: Width.
        bottom: Bottom edge.
        title: Card title.

    Returns:
        The top of the card's content area, under its title bar.

    """
    _draw_section_box(c, x, bottom, w, top - bottom, title)
    return top - CARD_TITLE_H


NOTE_TONES: dict[str, tuple[str, str, str]] = {
    "info": ("#ecfdf5", "#0f766e", "#134e4a"),
    "warn": ("#fffbeb", "#b45309", "#78350f"),
    "stop": ("#fef2f2", "#dc2626", "#991b1b"),
}


def _draw_note(
    c: canvas.Canvas,
    x: float,
    y: float,
    w: float,
    title: str,
    text: str,
    tone: str = "info",
    size: float = BODY_SIZE,
    bottom: float | None = None,
) -> float:
    """Draw a short boxed note with a bold lead-in, wrapped and sized to its text.

    Args:
        c: ReportLab canvas.
        x: Left edge in points.
        y: Top edge in points.
        w: Width in points.
        title: Bold lead-in at the start of the first line.
        text: Note text, which continues after the lead-in.
        tone: `info`, `warn` or `stop`, which sets the colours.
        size: Font size; the lines are 2 pt further apart.
        bottom: Lowest page y the box may reach.

    Returns:
        The bottom edge of the box.

    Raises:
        ValueError: If the box would run below `bottom`.

    """
    fill, border, ink = NOTE_TONES[tone]
    leading: float = size + 2.0
    title_w: float = pdfmetrics.stringWidth(title + " ", "Helvetica-Bold", size)
    lines: tuple[str, ...] = _wrap_words(text, "Helvetica", size, w - 14, first_width=w - 14 - title_w)
    h: float = 7 + leading * len(lines)
    if bottom is not None and y - h < bottom:
        raise ValueError(f"Note {title!r} runs {bottom - (y - h):.1f} pt too low")
    c.saveState()
    c.setFillColor(colors.HexColor(fill))
    c.setStrokeColor(colors.HexColor(border))
    c.setLineWidth(1)
    c.roundRect(x, y - h, w, h, 4, stroke=1, fill=1)
    c.restoreState()
    for index, line in enumerate(lines):
        line_y: float = y - size - 3.1 - index * leading
        text_x: float = x + 7
        if index == 0:
            _text(c, text_x, line_y, title, "Helvetica-Bold", size, border)
            text_x += title_w
        _text(c, text_x, line_y, line, "Helvetica", size, ink, max_width=x + w - 6 - text_x)
        _link_page_refs(c, line, text_x, line_y, "Helvetica", size)
    return y - h


def _note_height(w: float, title: str, text: str, size: float = BODY_SIZE) -> float:
    """Give the height `_draw_note` gives a note.

    Args:
        w: Width in points.
        title: Bold lead-in.
        text: Note text.
        size: Font size.

    Returns:
        The box's height in points.

    """
    title_w: float = pdfmetrics.stringWidth(title + " ", "Helvetica-Bold", size)
    lines: tuple[str, ...] = _wrap_words(text, "Helvetica", size, w - 14, first_width=w - 14 - title_w)
    return 7 + (size + 2.0) * len(lines)


class Column(NamedTuple):
    """One column of a table.

    Attributes:
        heading: Its heading.
        width: Its width in points.

    """

    heading: str
    width: float


class Swatch(NamedTuple):
    """A table cell that starts with a colour square, such as a wire's colour.

    Attributes:
        colour: The colour, `#rrggbb`.
        label: Text after the square.

    """

    colour: str
    label: str


TableCell: TypeAlias = str | Swatch
TABLE_PAD_X: float = 3.2
TABLE_PAD_Y: float = 2.4


def _cell_lines(cell: TableCell, width: float, size: float, font: str = "Helvetica") -> tuple[str, ...]:
    """Wrap one table cell.

    Args:
        cell: Text, or a `Swatch`.
        width: Column width.
        size: Font size.
        font: Font name.

    Returns:
        Its lines.

    """
    if isinstance(cell, Swatch):
        return _wrap_words(cell.label, font, size, width - 2 * TABLE_PAD_X - size - 3)
    return _wrap_words(cell, font, size, width - 2 * TABLE_PAD_X)


def _table_row_heights(
    columns: tuple[Column, ...], rows: tuple[tuple[TableCell, ...], ...], size: float, leading: float
) -> tuple[float, ...]:
    """Measure each row of a table, the heading row first.

    Args:
        columns: The columns.
        rows: The rows, one cell per column.
        size: Font size.
        leading: Distance between baselines within a cell.

    Returns:
        The heading row's height, then each row's.

    Raises:
        ValueError: If a row does not have one cell per column.

    """
    heading: int = max(len(_cell_lines(column.heading, column.width, size, "Helvetica-Bold")) for column in columns)
    heights: list[float] = [_text_block_height(heading, size, leading) + 2 * TABLE_PAD_Y]
    for row in rows:
        if len(row) != len(columns):
            raise ValueError(f"Table row has {len(row)} cells for {len(columns)} columns: {row!r}")
        lines: int = max(
            1, *(len(_cell_lines(cell, column.width, size)) for cell, column in zip(row, columns, strict=True))
        )
        heights.append(_text_block_height(lines, size, leading) + 2 * TABLE_PAD_Y)
    return tuple(heights)


def _table_height(
    columns: tuple[Column, ...],
    rows: tuple[tuple[TableCell, ...], ...],
    size: float = MIN_BODY_SIZE,
    leading: float | None = None,
) -> float:
    """Measure a whole table before drawing it.

    Args:
        columns: The columns.
        rows: The rows.
        size: Font size.
        leading: Distance between baselines within a cell; size plus 1.6 when not given.

    Returns:
        Its height in points.

    """
    return sum(_table_row_heights(columns, rows, size, leading if leading is not None else size + 1.6))


def _draw_table(
    c: canvas.Canvas,
    x: float,
    top: float,
    columns: tuple[Column, ...],
    rows: tuple[tuple[TableCell, ...], ...],
    size: float = MIN_BODY_SIZE,
    leading: float | None = None,
    bottom: float | None = None,
) -> float:
    """Draw a table: a shaded heading row, wrapped cells, light rules and optional colour swatches.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        columns: The columns, left to right.
        rows: The rows, one cell per column; a `Swatch` cell starts with a colour square.
        size: Font size, at least `MIN_BODY_SIZE`.
        leading: Distance between baselines within a cell; size plus 1.6 when not given.
        bottom: Lowest page y the table may reach.

    Returns:
        The table's bottom edge.

    Raises:
        ValueError: If the size is too small or the table would run below `bottom`.

    """
    if size < MIN_BODY_SIZE:
        raise ValueError(f"Table text must be {MIN_BODY_SIZE:g} pt or larger, not {size:g} pt")
    step: float = leading if leading is not None else size + 1.6
    heights: tuple[float, ...] = _table_row_heights(columns, rows, size, step)
    total_w: float = sum(column.width for column in columns)
    if bottom is not None and top - sum(heights) < bottom:
        raise ValueError(f"Table runs {bottom - (top - sum(heights)):.1f} pt too low")
    c.saveState()
    c.setFillColor(colors.HexColor("#ffffff"))
    c.rect(x, top - sum(heights), total_w, sum(heights), stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#e2e8f0"))
    c.rect(x, top - heights[0], total_w, heights[0], stroke=0, fill=1)
    c.restoreState()
    row_top: float = top
    for row_index, (height, row) in enumerate(
        zip(heights, (tuple(col.heading for col in columns), *rows), strict=True)
    ):
        if row_index > 1 and row_index % 2 == 0:
            c.saveState()
            c.setFillColor(colors.HexColor("#f1f5f9"))
            c.rect(x, row_top - height, total_w, height, stroke=0, fill=1)
            c.restoreState()
        cell_x: float = x
        font: str = "Helvetica-Bold" if row_index == 0 else "Helvetica"
        for cell, column in zip(row, columns, strict=True):
            baseline: float = row_top - TABLE_PAD_Y - 0.76 * size
            text_x: float = cell_x + TABLE_PAD_X
            if isinstance(cell, Swatch):
                c.saveState()
                c.setFillColor(colors.HexColor(cell.colour))
                c.setStrokeColor(colors.HexColor(MUTED))
                c.setLineWidth(0.5)
                c.rect(text_x, baseline - 0.12 * size, size, size, stroke=1, fill=1)
                c.restoreState()
                text_x += size + 3
            for line in _cell_lines(cell, column.width, size, font):
                _text(c, text_x, baseline, line, font, size, INK)
                _link_page_refs(c, line, text_x, baseline, font, size)
                baseline -= step
            cell_x += column.width
        row_top -= height
    c.saveState()
    c.setStrokeColor(colors.HexColor(RULE))
    c.setLineWidth(0.5)
    rule_y: float = top
    for height in heights:
        c.line(x, rule_y, x + total_w, rule_y)
        rule_y -= height
    c.line(x, rule_y, x + total_w, rule_y)
    rule_x: float = x
    c.line(rule_x, top, rule_x, rule_y)
    for column in columns:
        rule_x += column.width
        c.line(rule_x, top, rule_x, rule_y)
    c.restoreState()
    return rule_y


def _draw_header(c: canvas.Canvas, page: GuidePage) -> None:
    """Draw the dark top band: title, subtitle and page number, and register the page for links and the outline.

    Args:
        c: ReportLab canvas.
        page: The page.

    """
    c.bookmarkPage(f"page-{page.number}")
    c.addOutlineEntry(f"{page.number}. {page.title}", f"page-{page.number}", level=0)
    c.saveState()
    c.setFillColor(colors.HexColor(INK))
    c.rect(0, PAGE_H - HEADER_H, PAGE_W, HEADER_H, fill=1, stroke=0)
    c.restoreState()
    _text(c, MARGIN, PAGE_H - 30, page.title, "Helvetica-Bold", 15, "#38bdf8", max_width=PAGE_W - 2 * MARGIN - 90)
    _text(c, MARGIN, PAGE_H - 48, page.subtitle, "Helvetica", 9.5, "#cbd5e1", max_width=PAGE_W - 2 * MARGIN)
    _text(
        c,
        PAGE_W - MARGIN,
        PAGE_H - 30,
        f"Page {page.number} of {len(GUIDE_PAGES)}",
        "Helvetica-Bold",
        9,
        "#94a3b8",
        "right",
    )


def _draw_footer(c: canvas.Canvas) -> None:
    """Draw the footer rule and its two lines of reference.

    Args:
        c: ReportLab canvas.

    """
    c.saveState()
    c.setStrokeColor(colors.HexColor(RULE))
    c.setLineWidth(0.6)
    c.line(MARGIN, 28, PAGE_W - MARGIN, 28)
    c.restoreState()
    drive: PiWire = wire_for_net("LED_DRIVE")
    _text(c, MARGIN, 15, "ac-control: the CN105-powered controller, build guide", "Helvetica", 7.5, "#64748b")
    _text(
        c,
        PAGE_W - MARGIN,
        15,
        f"UART {UART_SHORT} on {UART_DEVICE} | LED: {drive.signal} (Pi pin {drive.pin})",
        "Helvetica",
        7.5,
        "#64748b",
        "right",
    )


def _draw_page_frame(c: canvas.Canvas, key: str) -> GuidePage:
    """Draw a page's header and footer from the page table.

    Args:
        c: ReportLab canvas.
        key: The page's key.

    Returns:
        The page.

    """
    page: GuidePage = guide_page(key)
    _draw_header(c, page)
    _draw_footer(c)
    return page


class BoardView(NamedTuple):
    """Placement of one drawing of the interface board.

    Attributes:
        x: Page x of the board centre.
        y: Page y of the board centre.
        scale: Points per millimetre (`mm` is actual size).
        underside: Seen from below, turned over left to right, so that row 1 is on the right.

    """

    x: float
    y: float
    scale: float
    underside: bool


def _board_point(view: BoardView, x_mm: float, y_mm: float) -> Point:
    """Convert board millimetres to page points.

    Args:
        view: The drawing's placement.
        x_mm: Board mm along the rows.
        y_mm: Board mm across them.

    Returns:
        Page coordinates.

    """
    flip: float = -1.0 if view.underside else 1.0
    return view.x + flip * x_mm * view.scale, view.y + y_mm * view.scale


def _hole_point(view: BoardView, hole: str) -> Point:
    """Locate a hole on the page.

    Args:
        view: The drawing's placement.
        hole: Hole name.

    Returns:
        Page coordinates.

    """
    return _board_point(view, *hole_mm(hole))


def _mounting_holes() -> tuple[tuple[Point, ...], tuple[Point, ...]]:
    """List the board's mounting holes in board mm.

    Returns:
        The two screw holes level with rows 1 and 17, then the four corner holes.

    """
    board: MiniBoard = MINI_BOARD
    screws: tuple[Point, ...] = tuple((sx * board.center_hole_span / 2, 0.0) for sx in (-1, 1))
    corners: tuple[Point, ...] = tuple(
        (sx * board.corner_hole_span_x / 2, sy * board.corner_hole_span_y / 2) for sx in (-1, 1) for sy in (-1, 1)
    )
    return screws, corners


def _draw_bare_board(
    c: canvas.Canvas, view: BoardView, labelled: bool = True, highlight_rows: frozenset[int] = frozenset()
) -> None:
    """Draw the bare board: outline, pads (top) or strips (underside), holes and mounting holes.

    Args:
        c: ReportLab canvas.
        view: Where and how the board is drawn.
        labelled: Print the row numbers and column letters.
        highlight_rows: Rows whose numbers are printed in yellow.

    """
    board: MiniBoard = MINI_BOARD
    s: float = view.scale
    c.saveState()
    c.setFillColor(colors.HexColor(BOARD_FILL))
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(0.8)
    c.roundRect(
        view.x - board.length / 2 * s, view.y - board.width / 2 * s, board.length * s, board.width * s, 2 * s, 1, 1
    )
    holes: list[str] = [f"{column}{row}" for row in range(1, board.rows + 1) for column in BOARD_COLUMNS]
    c.setFillColor(colors.HexColor(PAD_FILL))
    if view.underside:
        for row in range(1, board.rows + 1):
            for first, last in (("A", "E"), ("F", "J")):
                low: float = hole_mm(f"{first}{row}")[1]
                high: float = hole_mm(f"{last}{row}")[1]
                x, y = _board_point(view, row_x(row), low)
                c.roundRect(x - 0.95 * s, y - 0.95 * s, 1.9 * s, (high - low + 1.9) * s, 0.95 * s, stroke=0, fill=1)
    else:
        for hole in holes:
            x, y = _hole_point(view, hole)
            c.circle(x, y, 0.95 * s, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(HOLE_FILL))
    for hole in holes:
        x, y = _hole_point(view, hole)
        c.circle(x, y, board.hole_diameter / 2 * s, stroke=0, fill=1)
    screws, corners = _mounting_holes()
    for point in screws:
        x, y = _board_point(view, *point)
        c.setFillColor(colors.HexColor(PAD_FILL))
        c.circle(x, y, 2.6 * s, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#ffffff"))
        c.circle(x, y, board.center_hole_diameter / 2 * s, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#ffffff"))
    c.setStrokeColor(colors.HexColor("#64748b"))
    c.setLineWidth(0.5)
    for point in corners:
        x, y = _board_point(view, *point)
        c.circle(x, y, board.corner_hole_diameter / 2 * s, stroke=1, fill=1)
    c.restoreState()
    if labelled:
        _draw_board_labels(c, view, highlight_rows)


def _draw_board_labels(
    c: canvas.Canvas, view: BoardView, highlight_rows: frozenset[int] = frozenset(), chips: bool = False
) -> None:
    """Print the row numbers and column letters: on the component side as the board prints them, else outside.

    Args:
        c: ReportLab canvas.
        view: Where and how the board is drawn.
        highlight_rows: Rows whose numbers are printed in yellow.
        chips: Put a board-coloured chip behind each label, so that it stays readable over wires drawn across it.

    """
    board: MiniBoard = MINI_BOARD
    size: float = 6.0 if view.underside else 6.8
    # On the component side the row numbers sit between the outer columns and the long edges, 17 mm from the centre
    # line, clear of the corner holes; the column letters sit between the end rows and the short edges.
    row_bands: tuple[float, ...] = (board.width / 2 + 1.8,) if view.underside else (-17.0, 17.0)
    column_band: float = board.length / 2 + 1.8 if view.underside else (board.length / 2 + abs(row_x(1))) / 2
    labels: list[tuple[Point, str, str]] = []
    for row in range(1, board.rows + 1):
        colour: str = "#fde047" if row in highlight_rows and not view.underside else "#ffffff"
        for across in row_bands:
            labels.append((_board_point(view, row_x(row), across), str(row), "#64748b" if view.underside else colour))
    for column in BOARD_COLUMNS:
        for along in (-column_band, column_band):
            point: Point = _board_point(view, along, hole_mm(f"{column}1")[1])
            labels.append((point, column, "#64748b" if view.underside else "#ffffff"))
    for (x, y), text, colour in labels:
        if chips:
            width: float = pdfmetrics.stringWidth(text, "Helvetica-Bold", size)
            c.saveState()
            c.setFillColor(colors.HexColor(BOARD_FILL))
            c.rect(x - width / 2 - 1.2, y - size * 0.5, width + 2.4, size, stroke=0, fill=1)
            c.restoreState()
        _text(c, x, y - size * 0.36, text, "Helvetica-Bold", size, colour, "centre")


def _draw_dimension(
    c: canvas.Canvas,
    first: Point,
    second: Point,
    line_at: float,
    label: str,
    vertical: bool = False,
    background: str = CARD_FILL,
    label_outside: bool = False,
) -> None:
    """Draw a dimension: extension lines from two feature points to a dimension line with arrowheads, and its value.

    Args:
        c: ReportLab canvas.
        first: Page coordinates of one feature.
        second: Page coordinates of the other.
        line_at: Page y of a horizontal dimension line, or page x of a vertical one.
        label: The value.
        vertical: Measure along the page's y axis.
        background: Colour behind the value, which interrupts the dimension line.
        label_outside: Put the value past the far end of a horizontal line too short to hold it.

    Raises:
        ValueError: If the value does not fit between the arrowheads, or is asked outside a vertical line.

    """
    u1, v1 = (first[1], first[0]) if vertical else first
    u2, v2 = (second[1], second[0]) if vertical else second

    def page(u: float, v: float) -> Point:
        """Map dimension coordinates back to the page.

        Args:
            u: Position along the dimension.
            v: Position across it.

        Returns:
            The page coordinates.

        """
        return (v, u) if vertical else (u, v)

    c.saveState()
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setFillColor(colors.HexColor("#334155"))
    c.setLineWidth(0.45)
    for u, v in ((u1, v1), (u2, v2)):
        if abs(line_at - v) > 0.5:
            side: float = 1.0 if line_at > v else -1.0
            c.line(*page(u, v + side * 1.5), *page(u, line_at + side * 2.5))
    low, high = sorted((u1, u2))
    c.line(*page(low, line_at), *page(high, line_at))
    for tip, back in ((low, low + 4.0), (high, high - 4.0)):
        head = c.beginPath()
        head.moveTo(*page(tip, line_at))
        head.lineTo(*page(back, line_at + 1.4))
        head.lineTo(*page(back, line_at - 1.4))
        head.close()
        c.drawPath(head, stroke=0, fill=1)
    size: float = MIN_BODY_SIZE
    width: float = pdfmetrics.stringWidth(label, "Helvetica-Bold", size)
    if label_outside:
        if vertical:
            c.restoreState()
            raise ValueError(f"Dimension {label!r}: values outside the line are only for horizontal dimensions.")
        c.restoreState()
        _text(c, high + 3.0, line_at - 2.6, label, "Helvetica-Bold", size, "#334155")
        return
    if width + 12 > high - low:
        c.restoreState()
        raise ValueError(f"Dimension {label!r} is too short for its value; put the value outside.")
    c.translate(*page((low + high) / 2, line_at))
    if vertical:
        c.rotate(90)
    c.setFillColor(colors.HexColor(background))
    c.rect(-width / 2 - 1.5, -4.2, width + 3, 8.4, stroke=0, fill=1)
    _text(c, 0, -2.6, label, "Helvetica-Bold", size, "#334155", "centre")
    c.restoreState()


def _mm_text(value: float) -> str:
    """Write a length to at most two decimals.

    Args:
        value: Length in mm.

    Returns:
        Such as `40.64 mm`.

    """
    return f"{round(value, 2):g} mm"


def _draw_board_actual_size(c: canvas.Canvas, view: BoardView, right_limit: float) -> Box:
    """Draw the bare board's outline and holes with its dimensions, for laying a real board on a print at 100 %.

    Every hole sits where `MINI_BOARD` puts it, and every value is one of its fields or the difference of two.

    Args:
        c: ReportLab canvas.
        view: The placement; its scale should be `mm` for actual size.
        right_limit: Page x that the labels right of the board must not reach.

    Returns:
        The drawing's extent `(x0, y0, x1, y1)`, dimensions and labels included.

    """
    board: MiniBoard = MINI_BOARD
    s: float = view.scale
    left, right = view.x - board.length / 2 * s, view.x + board.length / 2 * s
    bottom, top = view.y - board.width / 2 * s, view.y + board.width / 2 * s
    c.saveState()
    c.setFillColor(colors.HexColor("#ffffff"))
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(0.8)
    c.roundRect(left, bottom, board.length * s, board.width * s, 2 * s, stroke=1, fill=1)
    # The 170 plated holes are drawn lightly, so that a board laid on the page hides them when it lines up.
    c.setStrokeColor(colors.HexColor("#94a3b8"))
    c.setLineWidth(0.4)
    for row in range(1, board.rows + 1):
        for column in BOARD_COLUMNS:
            x, y = _hole_point(view, f"{column}{row}")
            c.circle(x, y, board.hole_diameter / 2 * s, stroke=1, fill=0)
    screws, corners = _mounting_holes()
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setFillColor(colors.HexColor("#e2e8f0"))
    c.setLineWidth(0.6)
    for points, diameter in ((screws, board.center_hole_diameter), (corners, board.corner_hole_diameter)):
        for point in points:
            x, y = _board_point(view, *point)
            c.circle(x, y, diameter / 2 * s, stroke=1, fill=1)
    c.restoreState()
    half_l, half_w = board.length / 2, board.width / 2
    corner_x, corner_y = board.corner_hole_span_x / 2, board.corner_hole_span_y / 2
    screw_x: float = board.center_hole_span / 2
    _draw_dimension(
        c, _board_point(view, -half_l, half_w), _board_point(view, half_l, half_w), top + 8, _mm_text(board.length)
    )
    _draw_dimension(
        c,
        _board_point(view, -half_l, -half_w),
        _board_point(view, -half_l, half_w),
        left - 24,
        _mm_text(board.width),
        True,
    )
    _draw_dimension(
        c,
        _board_point(view, -corner_x, -corner_y),
        _board_point(view, -corner_x, corner_y),
        left - 10,
        _mm_text(board.corner_hole_span_y),
        True,
    )
    _draw_dimension(
        c,
        _board_point(view, -corner_x, -corner_y),
        _board_point(view, corner_x, -corner_y),
        bottom - 8,
        _mm_text(board.corner_hole_span_x),
    )
    # The screw holes sit on the centre line, in the gap between columns E and F, which holds the dimension.
    _draw_dimension(
        c,
        _board_point(view, -screw_x, 0),
        _board_point(view, screw_x, 0),
        view.y,
        _mm_text(board.center_hole_span),
        background="#ffffff",
    )
    edge_label: str = _mm_text(half_l - screw_x)
    _require_fit(edge_label, "Helvetica-Bold", MIN_BODY_SIZE, right_limit - right - 3)
    _draw_dimension(
        c, _board_point(view, screw_x, 0), _board_point(view, half_l, 0), view.y, edge_label, label_outside=True
    )
    label_right: float = right + 3 + pdfmetrics.stringWidth(edge_label, "Helvetica-Bold", MIN_BODY_SIZE)
    for (along, across), radius, label, label_y in (
        ((corner_x, corner_y), board.corner_hole_diameter / 2, f"{board.corner_hole_diameter:g} mm hole", view.y + 30),
        ((screw_x, 0.0), board.center_hole_diameter / 2, f"{board.center_hole_diameter:g} mm hole", view.y - 16),
    ):
        hole_x, hole_y = _board_point(view, along, across)
        edge: float = radius * s * 0.7071
        start: Point = (hole_x + edge, hole_y + (edge if label_y > hole_y else -edge))
        _require_fit(label, "Helvetica-Bold", MIN_BODY_SIZE, right_limit - right - 6)
        c.saveState()
        c.setStrokeColor(colors.HexColor("#334155"))
        c.setLineWidth(0.45)
        c.line(*start, right + 4, label_y + 2.6)
        c.restoreState()
        _text(c, right + 6, label_y, label, "Helvetica-Bold", MIN_BODY_SIZE, "#334155")
        label_right = max(label_right, right + 6 + pdfmetrics.stringWidth(label, "Helvetica-Bold", MIN_BODY_SIZE))
    return left - 24 - 4.2, bottom - 8 - 4.2, label_right, top + 8 + 4.2


def _draw_scale_bar(c: canvas.Canvas, x: float, y: float, length_mm: float = 50.0) -> float:
    """Draw a print-scale check: a bar with a tick every 10 mm and a caption under it.

    Args:
        c: ReportLab canvas.
        x: Left end of the bar.
        y: Height of the bar.
        length_mm: Its length in mm at 100 %.

    Returns:
        The caption's baseline.

    """
    c.saveState()
    c.setLineWidth(0.85)
    c.setStrokeColor(colors.HexColor(INK))
    c.line(x, y, x + length_mm * mm, y)
    for tick in range(round(length_mm / 10) + 1):
        tick_x: float = x + tick * 10 * mm
        c.line(tick_x, y - 4, tick_x, y + 4)
    c.restoreState()
    caption_y: float = y - 14
    _text(c, x, caption_y, f"Printed at 100 %, the end marks are {length_mm:g} mm apart.", size=BODY_SIZE)
    return caption_y


def _draw_route(c: canvas.Canvas, points: tuple[Point, ...], colour: str, width: float = 1.6) -> None:
    """Draw a wire or core as a coloured line with a two-tone casing, so that every colour shows on any background.

    Args:
        c: ReportLab canvas.
        points: Page coordinates, start first.
        colour: Its colour.
        width: Line width, without the casing.

    """
    c.saveState()
    c.setLineCap(1)
    c.setLineJoin(1)
    # A dark outer edge shows on paper, a light inner edge on the dark board, so black and white cores show on both.
    for stroke, line_width in ((CASING, width + 2.2), ("#f8fafc", width + 1.0), (colour, width)):
        path = c.beginPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        c.setStrokeColor(colors.HexColor(stroke))
        c.setLineWidth(line_width)
        c.drawPath(path, stroke=1, fill=0)
    c.restoreState()


def _is_dark(colour: str) -> bool:
    """Say whether white text reads well on a colour.

    Args:
        colour: `#rrggbb`.

    Returns:
        True for a dark colour.

    """
    red, green, blue = (int(colour[index : index + 2], 16) for index in (1, 3, 5))
    return 0.299 * red + 0.587 * green + 0.114 * blue < 150


def _draw_disc(c: canvas.Canvas, x: float, y: float, radius: float, text: str, fill: str) -> Box:
    """Draw a coloured disc with a short number or word in it, such as a Pi pin at the end of its wire.

    Args:
        c: ReportLab canvas.
        x: Centre x.
        y: Centre y.
        radius: Radius in points.
        text: Text inside.
        fill: Disc colour.

    Returns:
        Its box.

    """
    c.saveState()
    c.setFillColor(colors.HexColor(fill))
    c.setStrokeColor(colors.HexColor(CASING))
    c.setLineWidth(0.7)
    c.circle(x, y, radius, stroke=1, fill=1)
    c.restoreState()
    size: float = min(7.0, radius * 1.1)
    _text(
        c, x, y - size * 0.36, text, "Helvetica-Bold", size, "#ffffff" if _is_dark(fill) else INK, "centre", 2 * radius
    )
    return x - radius, y - radius, x + radius, y + radius


def _draw_pill(c: canvas.Canvas, x: float, y: float, text: str, border: str, size: float = LABEL_SIZE) -> Box:
    """Draw a hole's name in a small white label centred on the hole.

    Args:
        c: ReportLab canvas.
        x: Hole centre x.
        y: Hole centre y.
        text: The hole's name.
        border: Border colour, the colour of what is in the hole.
        size: Font size.

    Returns:
        The label's box.

    """
    width: float = pdfmetrics.stringWidth(text, "Helvetica-Bold", size) + 3.4
    height: float = size + 2.6
    c.saveState()
    c.setFillColor(colors.HexColor("#ffffff"))
    c.setStrokeColor(colors.HexColor(border if border != "#ffffff" else "#64748b"))
    c.setLineWidth(1.1)
    c.roundRect(x - width / 2, y - height / 2, width, height, 2.2, stroke=1, fill=1)
    c.restoreState()
    _text(c, x, y - size * 0.35, text, "Helvetica-Bold", size, INK, "centre")
    return x - width / 2, y - height / 2, x + width / 2, y + height / 2


def _boxes_overlap(first: Box, second: Box, gap: float = 0.0) -> bool:
    """Say whether two boxes overlap or come closer than a gap.

    Args:
        first: `(x0, y0, x1, y1)`.
        second: `(x0, y0, x1, y1)`.
        gap: Least space required between them.

    Returns:
        True when they overlap.

    """
    return (
        first[0] < second[2] + gap
        and second[0] < first[2] + gap
        and first[1] < second[3] + gap
        and second[1] < first[3] + gap
    )


def _require_apart(boxes: list[tuple[str, Box]], what: str) -> None:
    """Stop the build when two labels of a drawing overlap.

    Args:
        boxes: `(name, box)` for every label.
        what: The drawing, for the message.

    Raises:
        ValueError: If two boxes overlap.

    """
    for index, (name, box) in enumerate(boxes):
        for other, other_box in boxes[index + 1 :]:
            if _boxes_overlap(box, other_box):
                raise ValueError(f"{what}: the labels {name!r} and {other!r} overlap")


def _draw_resistor(c: canvas.Canvas, first: Point, second: Point, scale: float) -> None:
    """Draw R1 lying flat between two page points: leads, body and its colour bands.

    Args:
        c: ReportLab canvas.
        first: One lead's hole.
        second: The other lead's hole.
        scale: Points per millimetre.

    """
    angle: float = math.degrees(math.atan2(second[1] - first[1], second[0] - first[0]))
    span: float = math.dist(first, second)
    body_l: float = RESISTOR_PART.body_length * scale
    body_d: float = min(RESISTOR_PART.body_diameter, 2.4) * scale
    c.saveState()
    c.translate(*first)
    c.rotate(angle)
    c.setStrokeColor(colors.HexColor("#cbd5e1"))
    c.setLineWidth(max(0.8, 0.5 * scale))
    c.line(0, 0, span, 0)
    c.setFillColor(colors.HexColor("#f4d6a5"))
    c.setStrokeColor(colors.HexColor("#92400e"))
    c.setLineWidth(0.8)
    left: float = (span - body_l) / 2
    c.roundRect(left, -body_d / 2, body_l, body_d, body_d * 0.4, stroke=1, fill=1)
    for offset, (_, band) in zip((0.18, 0.34, 0.5, 0.82), RESISTOR_PART.bands, strict=True):
        c.setFillColor(colors.HexColor(band))
        c.rect(left + offset * body_l - 0.25 * scale, -body_d / 2, 0.5 * scale, body_d, stroke=0, fill=1)
    c.restoreState()


def _draw_led(c: canvas.Canvas, anode: Point, cathode: Point, scale: float, alpha: float = 1.0) -> None:
    """Draw the LED seen from above: its rim, with the flat on the cathode side.

    Args:
        c: ReportLab canvas.
        anode: Page point of the anode lead.
        cathode: Page point of the cathode lead.
        scale: Points per millimetre.
        alpha: Fill opacity, below 1 to show the holes under it.

    """
    centre: Point = ((anode[0] + cathode[0]) / 2, (anode[1] + cathode[1]) / 2)
    flat_angle: float = math.degrees(math.atan2(cathode[1] - anode[1], cathode[0] - anode[0]))
    half_flat: float = 36.0  # The flat is drawn 0.81 rim radii from the centre so that it shows.
    rim: float = LED_PART.rim_diameter / 2 * scale
    body = c.beginPath()
    body.arc(
        centre[0] - rim,
        centre[1] - rim,
        centre[0] + rim,
        centre[1] + rim,
        startAng=flat_angle + half_flat,
        extent=360 - 2 * half_flat,
    )
    body.close()
    c.saveState()
    c.setFillColor(colors.HexColor("#ef4444"))
    c.setFillAlpha(alpha)
    c.setStrokeColor(colors.HexColor("#7f1d1d"))
    c.setLineWidth(1)
    c.drawPath(body, stroke=1, fill=1)
    c.restoreState()


def _draw_module_body(
    c: canvas.Canvas,
    corners: Box,
    module: Module,
    pads: tuple[tuple[Pad, Point], ...],
    toward_centre: Point,
    label_size: float | None,
    alpha: float,
    pitch_pt: float,
) -> None:
    """Draw a module's body, pads and pad labels, given everything in page coordinates.

    Args:
        c: ReportLab canvas.
        corners: Page box of its outline.
        module: The module.
        pads: Each pad with its page point.
        toward_centre: Page offset from a pad to its label, the sign telling which way each row's labels go.
        label_size: Pad label size, or None to leave the labels out.
        alpha: Body opacity.
        pitch_pt: Pad pitch on the page, which the labels must fit in.

    Raises:
        ValueError: If a pad label is wider than the pad pitch.

    """
    x0, y0, x1, y1 = corners
    c.saveState()
    c.setFillColor(colors.HexColor(module.colour))
    c.setFillAlpha(alpha)
    c.setStrokeColor(colors.HexColor("#ffffff"))
    c.setLineWidth(0.9)
    c.roundRect(x0, y0, x1 - x0, y1 - y0, 2.5, stroke=1, fill=1)
    c.restoreState()
    c.saveState()
    c.setStrokeColor(colors.HexColor(PAD_FILL))
    c.setFillColor(colors.HexColor(HOLE_FILL))
    c.setLineWidth(max(1.0, pitch_pt * 0.12))
    for _, (x, y) in pads:
        c.circle(x, y, pitch_pt * 0.3, stroke=1, fill=1)
    c.restoreState()
    centre_y: float = (y0 + y1) / 2
    if label_size is None:
        return
    for pad, (x, y) in pads:
        _require_fit(pad.label, "Helvetica-Bold", label_size, pitch_pt - 1.0)
        offset: float = toward_centre[1] if y < centre_y else -toward_centre[1]
        _text(c, x, y + offset - label_size * 0.36, pad.label, "Helvetica-Bold", label_size, "#ffffff", "centre")


def _draw_module(
    c: canvas.Canvas, x: float, y: float, scale: float, module: Module, label_size: float = LABEL_SIZE
) -> Box:
    """Draw a module alone, top view, labels up: body, pads and the pad labels its silkscreen prints.

    Args:
        c: ReportLab canvas.
        x: Page x of the module's centre.
        y: Page y of the module's centre.
        scale: Points per millimetre.
        module: The module.
        label_size: Pad label size.

    Returns:
        The module's page box.

    """
    left: float = x - module.length / 2 * scale
    bottom: float = y - module.width / 2 * scale
    pads: tuple[tuple[Pad, Point], ...] = tuple(
        (pad, (left + pad.x * scale, bottom + pad.y * scale)) for pad in module.pads
    )
    box: Box = (left, bottom, left + module.length * scale, bottom + module.width * scale)
    _draw_module_body(c, box, module, pads, (0.0, 1.5 * scale), label_size, 1.0, MINI_BOARD.pitch * scale)
    return box


def _draw_module_on_board(
    c: canvas.Canvas, view: BoardView, placement: ModulePlacement, alpha: float = 0.8, labels: bool = True
) -> Box:
    """Draw a module where it sits on the board, translucent so that the holes it covers show.

    Args:
        c: ReportLab canvas.
        view: A component-side view of the board.
        placement: The module and its pad holes.
        alpha: Body opacity.
        labels: Print the pad labels and the module's name; leave them out on a small drawing.

    Returns:
        The module's page box.

    """
    frame: ModuleFrame = module_frame(placement)
    x0, y0, x1, y1 = module_outline(placement)
    first, second = _board_point(view, x0, y0), _board_point(view, x1, y1)
    box: Box = (min(first[0], second[0]), min(first[1], second[1]), max(first[0], second[0]), max(first[1], second[1]))
    pads: tuple[tuple[Pad, Point], ...] = tuple(
        (pad, _board_point(view, *module_point(frame, pad.x, pad.y))) for pad in placement.module.pads
    )
    _draw_module_body(
        c,
        box,
        placement.module,
        pads,
        (0.0, 1.45 * view.scale),
        LABEL_SIZE if labels else None,
        alpha,
        MINI_BOARD.pitch * view.scale,
    )
    if not labels:
        return box
    name_y: float = (box[1] + box[3]) / 2
    if placement.module is BUCK_CONVERTER:
        name_y = _board_point(view, 0.0, (y0 + y1) / 2 + 1.5)[1]
    _text(
        c,
        (box[0] + box[2]) / 2,
        name_y - 2.4,
        placement.module.name,
        "Helvetica-Bold",
        LABEL_SIZE,
        "#ffffff",
        "centre",
        box[2] - box[0] - 2,
    )
    return box


# The underside view colours each joint by its soldering step: link, R1, buck, level converter, LED, wires, cores.
# R1's step is ochre and the LED's pink, not their parts' brown and red, so that every two steps' colours differ by at
# least 60 in RGB: R1's brown is close to the level converter's red, and so is the LED's red.
STEP_COLOURS: tuple[str, ...] = (
    LINK_COLOUR,
    "#a16207",
    BUCK_CONVERTER.colour,
    LEVEL_CONVERTER.colour,
    "#db2777",
    TEAL,
    INK,
)


def _draw_board_underside(
    c: canvas.Canvas,
    view: BoardView,
    layout: BoardLayout = BOARD_LAYOUT,
    active_steps: frozenset[int] | None = None,
    done_steps: frozenset[int] = frozenset(),
) -> None:
    """Draw the board from below, turned over left to right, with joints numbered in soldering order.

    Each active badge's colour is its step's (`STEP_COLOURS`); earlier steps in `done_steps` are drawn in muted slate
    grey, and future steps are left as bare holes when `active_steps` is given.

    Args:
        c: ReportLab canvas.
        view: An underside view.
        layout: The board layout.
        active_steps: Steps highlighted in colour on this page, or None to draw all 34 in step colours.
        done_steps: Earlier steps already soldered, drawn in muted grey when `active_steps` is set.

    Raises:
        ValueError: If the view is not an underside view.

    """
    if not view.underside:
        raise ValueError("The joints are numbered on the underside view")
    _draw_bare_board(c, view)
    radius: float = 0.48 * MINI_BOARD.pitch * view.scale
    for joint in solder_joints(layout):
        if active_steps is not None and joint.step not in active_steps and joint.step not in done_steps:
            continue
        fill: str = STEP_COLOURS[joint.step - 1] if active_steps is None or joint.step in active_steps else "#94a3b8"
        x, y = _hole_point(view, joint.hole)
        c.saveState()
        c.setFillColor(colors.HexColor(fill))
        c.setStrokeColor(colors.HexColor("#ffffff"))
        c.setLineWidth(0.8)
        c.circle(x, y, radius, stroke=1, fill=1)
        c.restoreState()
        # Two digits fit a disc at about its radius in points; never below the 6 pt that bold labels need.
        size: float = min(6.6, max(radius * (1.25 if joint.number < 10 else 1.0), LABEL_SIZE_MIN))
        _text(c, x, y - size * 0.36, str(joint.number), "Helvetica-Bold", size, "#ffffff", "centre", 2 * radius)


def hole_colours(layout: BoardLayout = BOARD_LAYOUT) -> dict[str, str]:
    """Give every used hole the colour of what is in it: module, R1, LED, link, wire or core.

    Args:
        layout: The board layout.

    Returns:
        Hole to `#rrggbb`, in soldering order of the parts.

    """
    colours: dict[str, str] = dict.fromkeys(layout.link, LINK_COLOUR)
    colours.update(dict.fromkeys(layout.resistor, RESISTOR_COLOUR))
    for placement in (layout.buck, layout.level_converter):
        colours.update(dict.fromkeys((hole for _, hole in placement.holes), placement.module.colour))
    colours.update({layout.led_anode: LED_COLOUR, layout.led_cathode: LED_COLOUR})
    colours.update({wire.hole: wire.colour_hex for wire in layout.pi_wires})
    colours.update({core.hole: cn105_pin(core.pin).core_hex for core in layout.cores})
    return colours


def _draw_board_routes(c: canvas.Canvas, view: BoardView, layout: BoardLayout) -> tuple[Box, list[tuple[str, Box]]]:
    """Draw the cable cores to the jacket end and the Pi wires past the column-A edge, ending in discs with their pins.

    Args:
        c: ReportLab canvas.
        view: A component-side view.
        layout: The board layout.

    Returns:
        The extent of what was drawn, and `(name, box)` for the discs and the jacket's caption.

    """
    s: float = view.scale
    labels: list[tuple[str, Box]] = []
    for core in layout.cores:
        _draw_route(c, tuple(_board_point(view, *point) for point in core_route(core)), cn105_pin(core.pin).core_hex)
    end: Point = jacket_end()
    jacket_left, jacket_low = _board_point(view, end[0], end[1] - CABLE.jacket / 2)
    jacket_w: float = 4.0 * s
    c.saveState()
    c.setFillColor(colors.HexColor("#111827"))
    c.roundRect(jacket_left, jacket_low, jacket_w, CABLE.jacket * s, 1.2 * s, stroke=0, fill=1)
    c.restoreState()
    caption: str = "jacket, to CN105"
    caption_x: float = jacket_left + jacket_w / 2
    caption_w: float = _text(c, caption_x, jacket_low - 9, caption, "Helvetica-Bold", LABEL_SIZE, INK, "centre")
    labels.append((caption, (caption_x - caption_w / 2, jacket_low - 11, caption_x + caption_w / 2, jacket_low - 2)))
    board_bottom: float = _board_point(view, 0.0, -MINI_BOARD.width / 2)[1]
    disc_r: float = 6.2
    disc_y: float = board_bottom - 7 - disc_r
    for wire in layout.pi_wires:
        route: list[Point] = [_board_point(view, *point) for point in pi_wire_board_route(wire)]
        _draw_route(c, (*route, (route[-1][0], disc_y)), wire.colour_hex, 2.4)
    for wire in layout.pi_wires:
        exit_x: float = _board_point(view, *pi_wire_board_route(wire)[-1])[0]
        labels.append((f"pin {wire.pin}", _draw_disc(c, exit_x, disc_y, disc_r, str(wire.pin), wire.colour_hex)))
    lane_top: float = max(_board_point(view, 0.0, core.lane)[1] for core in layout.cores) + 2.5
    right: float = max(jacket_left + jacket_w, caption_x + caption_w / 2)
    return (_board_point(view, -MINI_BOARD.length / 2, 0)[0], disc_y - disc_r, right, lane_top), labels


def _draw_board_top(
    c: canvas.Canvas,
    view: BoardView,
    layout: BoardLayout = BOARD_LAYOUT,
    pills: bool = True,
    routes: bool = True,
) -> tuple[Box, list[tuple[str, Box]]]:
    """Draw the board from the component side with every part in its holes.

    In drawing order: the bare board, the link and R1 (which lie flat on it), the routes of the cable cores (to the
    jacket end) and of the Pi wires (to discs with their Pi pins past the column-A edge), the two modules
    (translucent, with their pad labels), the LED with its flat, a named label on every used hole, and the row
    numbers and column letters last.

    Args:
        c: ReportLab canvas.
        view: A component-side view.
        layout: The board layout.
        pills: Label every used hole with its name, the modules' pads and the rows and columns; otherwise mark
            each used hole with a plain lead and print no labels, for a small drawing such as the board in the case.
        routes: Draw the wires and cores off the board.

    Returns:
        The drawing's extent, and `(name, box)` for every label drawn, for overlap checks.

    Raises:
        ValueError: If the view is an underside view.

    """
    if view.underside:
        raise ValueError("Parts are drawn on the component side")
    s: float = view.scale
    _draw_bare_board(c, view, labelled=False)
    left, bottom = _board_point(view, -MINI_BOARD.length / 2, -MINI_BOARD.width / 2)
    right, top = _board_point(view, MINI_BOARD.length / 2, MINI_BOARD.width / 2)
    extent: Box = (left, bottom, right, top)
    _draw_route(c, tuple(_hole_point(view, hole) for hole in layout.link), "#9ca3af", 2.0)
    _draw_resistor(c, _hole_point(view, layout.resistor[0]), _hole_point(view, layout.resistor[1]), s)
    labels: list[tuple[str, Box]] = []
    if routes:
        route_extent, labels = _draw_board_routes(c, view, layout)
        extent = (
            min(left, route_extent[0]),
            min(bottom, route_extent[1]),
            max(right, route_extent[2]),
            max(top, route_extent[3]),
        )
    for placement in (layout.level_converter, layout.buck):
        _draw_module_on_board(c, view, placement, labels=pills)
    _draw_led(c, _hole_point(view, layout.led_anode), _hole_point(view, layout.led_cathode), s, 0.55)
    colours: dict[str, str] = hole_colours(layout)
    for hole, colour in colours.items():
        x, y = _hole_point(view, hole)
        if pills:
            labels.append((hole, _draw_pill(c, x, y, hole, colour)))
        else:
            c.saveState()
            c.setFillColor(colors.HexColor("#e2e8f0"))
            c.setStrokeColor(colors.HexColor(INK))
            c.setLineWidth(0.7)
            c.circle(x, y, 0.75 * s, stroke=1, fill=1)
            c.restoreState()
    if pills:
        _draw_board_labels(c, view, frozenset(split_hole(hole)[1] for hole in colours), chips=routes)
    return extent, labels


def _case_point(x: float, y: float, scale: float, point: Point) -> Point:
    """Convert case mm to page points.

    Args:
        x: Page x of the case centre.
        y: Page y of the case centre.
        scale: Points per millimetre.
        point: Case mm.

    Returns:
        Page coordinates.

    """
    return x + point[0] * scale, y + point[1] * scale


def _octagon(c: canvas.Canvas, x: float, y: float, scale: float, length: float, width: float, corner: float) -> object:
    """Build the path of a chamfered rectangle centred on the case centre.

    Args:
        c: ReportLab canvas.
        x: Page x of the case centre.
        y: Page y of the case centre.
        scale: Points per millimetre.
        length: Length in X, mm.
        width: Width in Y, mm.
        corner: Chamfer setback, mm.

    Returns:
        The ReportLab path.

    """
    half_l, half_w = length / 2, width / 2
    ring: tuple[Point, ...] = (
        (-half_l + corner, -half_w),
        (half_l - corner, -half_w),
        (half_l, -half_w + corner),
        (half_l, half_w - corner),
        (half_l - corner, half_w),
        (-half_l + corner, half_w),
        (-half_l, half_w - corner),
        (-half_l, -half_w + corner),
    )
    path = c.beginPath()
    path.moveTo(*_case_point(x, y, scale, ring[0]))
    for point in ring[1:]:
        path.lineTo(*_case_point(x, y, scale, point))
    path.close()
    return path


def _draw_post(c: canvas.Canvas, centre: Point, diameter: float, scale: float, pilot: bool, fill: str) -> None:
    """Draw one post seen from above, with its pilot hole when it takes a screw.

    Args:
        c: ReportLab canvas.
        centre: Page point.
        diameter: Post diameter, mm.
        scale: Points per millimetre.
        pilot: Draw the pilot hole.
        fill: Post colour.

    """
    c.saveState()
    c.setFillColor(colors.HexColor(fill))
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setLineWidth(0.6)
    c.circle(centre[0], centre[1], diameter / 2 * scale, stroke=1, fill=1)
    if pilot:
        c.setFillColor(colors.HexColor("#334155"))
        c.circle(centre[0], centre[1], CASE.pilot_diameter / 2 * scale, stroke=0, fill=1)
    c.restoreState()


def _draw_case_plan(c: canvas.Canvas, x: float, y: float, scale: float, labels: bool = True, board: bool = True) -> Box:
    """Draw the case base from above at any scale (`mm` is actual size): walls, posts, Pi, board, slot and tie.

    The cable slot is the gap in the +X wall and the floor tie's two slots and their groove lie beside it. The Pi's
    outline, its header (pin 1 outlined) and the board's outline are drawn thin, over the posts that carry them.

    Args:
        c: ReportLab canvas.
        x: Page x of the case centre.
        y: Page y of the case centre.
        scale: Points per millimetre.
        labels: Name the Pi, pin 1, the board, the cable slot and the floor tie.
        board: Draw the board's outline over its posts.

    Returns:
        The drawing's extent, labels included.

    """
    case: CaseGeometry = CASE
    c.saveState()
    c.setFillColor(colors.HexColor("#e2e8f0"))
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setLineWidth(0.8)
    c.drawPath(_octagon(c, x, y, scale, case.length, case.width, case.corner), stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#ffffff"))
    c.setLineWidth(0.5)
    inner_l, inner_w = case.length - 2 * case.wall, case.width - 2 * case.wall
    c.drawPath(_octagon(c, x, y, scale, inner_l, inner_w, case.inner_corner), stroke=1, fill=1)
    # The cable slot: the +X wall is open across the slot's width, down to the slot's round bottom.
    slot_low: Point = _case_point(
        x, y, scale, (case.length / 2 - case.wall - 0.3, case.cable_slot_y - case.cable_slot_width / 2)
    )
    c.rect(slot_low[0], slot_low[1], (case.wall + 0.6) * scale, case.cable_slot_width * scale, stroke=0, fill=1)
    c.restoreState()
    for sx in (-1, 1):
        for sy in (-1, 1):
            centre: Point = _case_point(x, y, scale, (sx * case.lid_screw_x, sy * case.lid_screw_y))
            _draw_post(c, centre, case.lid_boss_diameter, scale, True, LID_BOSS_FILL)
    # The floor tie: two slots beside the cable and the groove under the floor that joins them.
    along, across = case.tie_slot
    groove_low: Point = _case_point(x, y, scale, (case.tie_x - along / 2, case.tie_y - case.tie_span / 2 - across / 2))
    c.saveState()
    c.setStrokeColor(colors.HexColor("#64748b"))
    c.setLineWidth(0.5)
    c.setDash(1.5, 1.5)
    c.rect(groove_low[0], groove_low[1], along * scale, (case.tie_span + across) * scale, stroke=1, fill=0)
    c.setDash()
    c.setFillColor(colors.HexColor("#334155"))
    for sy in (-1, 1):
        low: Point = _case_point(
            x, y, scale, (case.tie_x - along / 2, case.tie_y + sy * case.tie_span / 2 - across / 2)
        )
        c.rect(low[0], low[1], along * scale, across * scale, stroke=0, fill=1)
    # The Pi, its posts and its header.
    pi_low: Point = _case_point(x, y, scale, (-PI_BOARD.length / 2, case.pi_y - PI_BOARD.width / 2))
    c.setFillColor(colors.HexColor("#dcfce7"))
    c.setFillAlpha(0.6)
    c.setStrokeColor(colors.HexColor("#15803d"))
    c.setLineWidth(0.6)
    c.rect(pi_low[0], pi_low[1], PI_BOARD.length * scale, PI_BOARD.width * scale, stroke=1, fill=1)
    c.restoreState()
    for sx in (-1, 1):
        for sy in (-1, 1):
            post: Point = _case_point(x, y, scale, (sx * case.pi_post_x, case.pi_y + sy * case.pi_post_dy))
            _draw_post(c, post, case.pi_post_diameter, scale, True, PI_POST_FILL)
    header_low: Point = _case_point(x, y, scale, (-10 * HEADER_PITCH, header_pin_mm(1)[1] - HEADER_PITCH / 2))
    pin_1: Point = _case_point(x, y, scale, header_pin_mm(1))
    c.saveState()
    c.setFillColor(colors.HexColor(BOARD_FILL))
    c.rect(header_low[0], header_low[1], 20 * HEADER_PITCH * scale, 2 * HEADER_PITCH * scale, stroke=0, fill=1)
    c.setStrokeColor(colors.HexColor("#ef4444"))
    c.setLineWidth(0.8)
    c.rect(pin_1[0] - 1.0 * scale, pin_1[1] - 1.0 * scale, 2.0 * scale, 2.0 * scale, stroke=1, fill=0)
    c.restoreState()
    # The board's posts and rests, then its outline.
    screws, corners = _mounting_holes()
    for point in screws:
        _draw_post(
            c, _case_point(x, y, scale, board_to_case(point)), MINI_BOARD.post_diameter, scale, True, BOARD_POST_FILL
        )
    for point in corners:
        _draw_post(c, _case_point(x, y, scale, board_to_case(point)), MINI_BOARD.post_diameter, scale, False, REST_FILL)
    if board:
        board_low: Point = _case_point(x, y, scale, (-MINI_BOARD.length / 2, case.board_y - MINI_BOARD.width / 2))
        c.saveState()
        c.setStrokeColor(colors.HexColor(BOARD_FILL))
        c.setLineWidth(0.7)
        c.setDash(3, 2)
        c.rect(board_low[0], board_low[1], MINI_BOARD.length * scale, MINI_BOARD.width * scale, stroke=1, fill=0)
        c.restoreState()
    left, bottom = _case_point(x, y, scale, (-case.length / 2, -case.width / 2))
    right, top = _case_point(x, y, scale, (case.length / 2, case.width / 2))
    extent: list[float] = [left, bottom, right, top]
    if labels:
        size: float = LABEL_SIZE
        pi_centre: Point = _case_point(x, y, scale, (0.0, case.pi_y - 4.0))
        _text(c, pi_centre[0], pi_centre[1], PI_BOARD.model, "Helvetica-Bold", size, "#166534", "centre")
        _text(c, pin_1[0], header_low[1] - size - 1.5, "pin 1", "Helvetica-Bold", size, STOP, "centre")
        board_label: Point = _case_point(x, y, scale, (0.0, case.board_y))
        _text(c, board_label[0], board_label[1] - size * 0.36, "interface board", "Helvetica-Bold", size, INK, "centre")
        slot: Point = _case_point(x, y, scale, (case.length / 2, case.cable_slot_y))
        _text(c, slot[0] + 3, slot[1] - size * 0.36, "cable slot", "Helvetica-Bold", size, INK)
        tie: Point = _case_point(x, y, scale, (case.tie_x, case.tie_y - case.tie_span / 2 - across / 2))
        _text(c, tie[0], tie[1] - size - 1.5, "floor tie", "Helvetica-Bold", size, INK, "centre")
        extent[2] = max(extent[2], slot[0] + 3 + pdfmetrics.stringWidth("cable slot", "Helvetica-Bold", size))
    return extent[0], extent[1], extent[2], extent[3]


# The lid seen from above: the plate, its holes and openings in white, and what lies under it in dashed outline.
LID_FILL: str = "#e2e8f0"
LID_HOLE_FILL: str = "#ffffff"
LID_HIDDEN: str = "#64748b"
# How far the drawn cable jacket reaches out of the +X wall, in mm.
LID_PLAN_STUB: float = 8.0


def _draw_lid_plan(c: canvas.Canvas, x: float, y: float, scale: float) -> Box:
    """Draw the closed lid from above, screwed on the case the right way round, at any scale.

    The four screw holes, the vents and the one opening are white; the LED shows red in the opening; the Pi, the board
    and the cable under the lid are dashed, and the cable's jacket leaves through the +X wall.

    Args:
        c: ReportLab canvas.
        x: Page x of the case centre.
        y: Page y of the case centre.
        scale: Points per millimetre.

    Returns:
        The drawing's extent, the jacket included.

    """
    case: CaseGeometry = CASE
    c.saveState()
    c.setFillColor(colors.HexColor(LID_FILL))
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setLineWidth(0.8)
    c.drawPath(_octagon(c, x, y, scale, case.length, case.width, case.corner), stroke=1, fill=1)
    c.setStrokeColor(colors.HexColor(LID_HIDDEN))
    c.setLineWidth(0.5)
    c.setDash(2, 1.5)
    for (cx, cy), (length, width) in (
        ((0.0, case.pi_y), (PI_BOARD.length, PI_BOARD.width)),
        ((0.0, case.board_y), (MINI_BOARD.length, MINI_BOARD.width)),
    ):
        low: Point = _case_point(x, y, scale, (cx - length / 2, cy - width / 2))
        c.rect(low[0], low[1], length * scale, width * scale, stroke=1, fill=0)
    c.setDash()
    c.setFillColor(colors.HexColor(LID_HOLE_FILL))
    c.setStrokeColor(colors.HexColor("#334155"))
    for vent_x in case.vent_xs:
        low = _case_point(x, y, scale, (vent_x - case.vent_width / 2, case.pi_y - case.vent_length / 2))
        c.rect(low[0], low[1], case.vent_width * scale, case.vent_length * scale, stroke=1, fill=1)
    for sx in (-1, 1):
        for sy in (-1, 1):
            hole: Point = _case_point(x, y, scale, (sx * case.lid_screw_x, sy * case.lid_screw_y))
            c.circle(hole[0], hole[1], case.screw_clearance_radius * scale, stroke=1, fill=1)
    opening: Point = _case_point(x, y, scale, led_opening_centre())
    c.circle(opening[0], opening[1], case.led_opening / 2 * scale, stroke=1, fill=1)
    c.setFillColor(colors.HexColor(LED_COLOUR))
    c.circle(opening[0], opening[1], LED_PART.rim_diameter / 2 * scale, stroke=0, fill=1)
    jacket_low: Point = _case_point(x, y, scale, (case.length / 2, case.cable_slot_y - CABLE.jacket / 2))
    c.setFillColor(colors.HexColor("#111827"))
    c.rect(jacket_low[0], jacket_low[1], LID_PLAN_STUB * scale, CABLE.jacket * scale, stroke=0, fill=1)
    c.restoreState()
    left, bottom = _case_point(x, y, scale, (-case.length / 2, -case.width / 2))
    right, top = _case_point(x, y, scale, (case.length / 2 + LID_PLAN_STUB, case.width / 2))
    return left, bottom, right, top


class HeaderDetail(NamedTuple):
    """Placement of an enlarged view of the pin-1 end of the Pi header.

    Attributes:
        x: Page x of pin 1.
        y: Page y of pin 1.
        pitch: Distance between neighbouring pins in points.
        pairs: Number of pin pairs shown, counted from pin 1.
        cut: Page x of the frame's right edge, where the enlargement cuts the rest of the header off.

    """

    x: float
    y: float
    pitch: float
    pairs: int
    cut: float


def _detail_pin(detail: HeaderDetail, pin: int) -> Point:
    """Locate a pin in an enlarged header view: odd pins in the lower (inner) row, even pins in the upper (edge) row.

    Args:
        detail: Where the enlargement is drawn.
        pin: Physical pin number.

    Returns:
        Page coordinates.

    """
    return detail.x + ((pin + 1) // 2 - 1) * detail.pitch, detail.y + (detail.pitch if pin % 2 == 0 else 0.0)


def _draw_pi_header_detail(
    c: canvas.Canvas, detail: HeaderDetail, marks: tuple[tuple[int, str], ...], rings: tuple[int, ...] = ()
) -> None:
    """Draw the pin-1 end of the Pi header enlarged: two rows of pins, the marked ones in their colours, numbered.

    Args:
        c: ReportLab canvas.
        detail: Where the enlargement is drawn.
        marks: `(pin, colour)` for every pin to mark.
        rings: Pins with no wire to ring and number, such as the pins a meter check probes.

    Raises:
        ValueError: If a marked or ringed pin is beyond the pins shown, or a ringed pin is also marked.

    """
    p: float = detail.pitch
    shown: int = 2 * detail.pairs
    if any(pin > shown for pin in (*(pin for pin, _ in marks), *rings)):
        raise ValueError(f"The enlargement shows pins 1 to {shown} only")
    if set(rings) & {pin for pin, _ in marks}:
        raise ValueError("A ringed pin carries a wire; ring only free pins")
    c.saveState()
    c.setFillColor(colors.HexColor(BOARD_FILL))
    strip_left: float = detail.x - p / 2
    c.roundRect(strip_left, detail.y - p / 2, detail.cut - strip_left, 2 * p, 2, stroke=0, fill=1)
    c.rect(detail.cut - 4, detail.y - p / 2, 4, 2 * p, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(PAD_FILL))
    for pin in range(1, shown + 1):
        px, py = _detail_pin(detail, pin)
        c.rect(px - 0.13 * p, py - 0.13 * p, 0.26 * p, 0.26 * p, stroke=0, fill=1)
    # Pin 1's solder pad is square; the others are round.
    x1, y1 = _detail_pin(detail, 1)
    c.setStrokeColor(colors.HexColor("#ef4444"))
    c.setLineWidth(1.1)
    c.rect(x1 - 0.34 * p, y1 - 0.34 * p, 0.68 * p, 0.68 * p, stroke=1, fill=0)
    for pin, colour in marks:
        px, py = _detail_pin(detail, pin)
        c.setFillColor(colors.HexColor(colour))
        c.setStrokeColor(colors.HexColor("#ffffff"))
        c.setLineWidth(0.9)
        c.circle(px, py, 0.3 * p, stroke=1, fill=1)
    c.setStrokeColor(colors.HexColor("#ffffff"))
    c.setLineWidth(1.2)
    for pin in rings:
        px, py = _detail_pin(detail, pin)
        c.circle(px, py, 0.36 * p, stroke=1, fill=0)
    c.restoreState()
    _text(c, detail.x - p / 2 - 5, detail.y + p - 2.4, "edge row", "Helvetica", MIN_BODY_SIZE, "#64748b", "right")
    _text(c, detail.x - p / 2 - 5, detail.y - 2.4, "inner row", "Helvetica", MIN_BODY_SIZE, "#64748b", "right")
    for pin in sorted({1, 2, *(pin for pin, _ in marks), *rings}):
        px, py = _detail_pin(detail, pin)
        _text(c, px, py + p / 2 + 3 if pin % 2 == 0 else py - p / 2 - 9, str(pin), "Helvetica-Bold", 7.6, INK, "centre")


def _draw_step_gate(c: canvas.Canvas, title: str, text: str) -> float:
    """Draw a green completion check bar flush with the bottom margin and give the lowest y for cards above it.

    Args:
        c: ReportLab canvas.
        title: Bold lead-in, such as `Check before Step 2:`.
        text: What must be true before turning the page.

    Returns:
        The lowest page y that cards above the gate may reach.

    """
    width: float = PAGE_W - 2 * MARGIN
    leading: float = BODY_SIZE + 2.0
    title_w: float = pdfmetrics.stringWidth(title + " ", "Helvetica-Bold", BODY_SIZE)
    lines: tuple[str, ...] = _wrap_words(text, "Helvetica", BODY_SIZE, width - 14, first_width=width - 14 - title_w)
    height: float = 7 + leading * len(lines)
    top: float = CONTENT_BOTTOM + height
    _draw_note(c, MARGIN, top, width, title, text, "info", bottom=CONTENT_BOTTOM)
    return top + 6.0


PAGE1_KEY: str = "overview"
PAGE1_CASE_SCALE: float = 1.7
PAGE1_CASE_CENTRE: Point = (322.0, 608.0)
PAGE1_HOST_BOX: Box = (44.0, 558.0, 150.0, 612.0)
PAGE1_UNIT_BOX: Box = (440.0, 615.0, 572.0, 680.0)
PAGE1_CABLE_DROP: float = 20.0
PAGE1_LEFT_W: float = 248.0
PAGE1_GAP: float = 4.8
PAGE1_COLUMN_GAP: float = 14.0
PAGE1_PROOF_COLOURS: dict[str, str] = {
    "Proven by others": "#16a34a",
    "Calculated, not measured": "#f59e0b",
    "Not proven": "#dc2626",
}
PAGE1_BLOCK_GAP: float = 4.6
PAGE1_CARD_PAD: float = 8.0
PAGE1_LIST_GAP: float = 2.0
PAGE1_CODE_SIZE: float = 7.8
PAGE1_CODE_H: float = 13.0
PAGE1_CODE_FILL: str = "#e8edf3"


class Page1Text(NamedTuple):
    """A paragraph in a card.

    Attributes:
        text: The text.
        font: Its font.
        colour: Its colour.

    """

    text: str
    font: str = "Helvetica"
    colour: str = INK


class Page1Code(NamedTuple):
    """A command in a grey box, in Courier, on one line.

    Attributes:
        text: The command exactly as it is typed.

    """

    text: str


class Page1Table(NamedTuple):
    """A table in a card.

    Attributes:
        columns: Its columns; their widths add up to no more than the card's inner width.
        rows: Its rows.

    """

    columns: tuple[Column, ...]
    rows: tuple[tuple[TableCell, ...], ...]


class Page1List(NamedTuple):
    """A bulleted or numbered list in a card.

    Attributes:
        items: The items.
        marker: `bullet` or `number`.

    """

    items: tuple[str, ...]
    marker: str = "bullet"


class Page1Note(NamedTuple):
    """A boxed note with a bold lead-in.

    Attributes:
        title: The bold lead-in.
        text: The rest.
        tone: `info`, `warn` or `stop`.

    """

    title: str
    text: str
    tone: str = "info"


Page1Block: TypeAlias = Page1Text | Page1Code | Page1Table | Page1List | Page1Note


def _page1_lines(text: str, width: float, font: str = "Helvetica") -> int:
    """Count the lines a body-size paragraph wraps to.

    Args:
        text: The text.
        width: Line width.
        font: Font name.

    Returns:
        The number of lines.

    """
    return len(_wrap_words(text, font, BODY_SIZE, width))


def _page1_block_height(block: Page1Block, width: float) -> float:
    """Measure a block, from the top of its first line or box to the bottom of its last.

    Args:
        block: The block.
        width: The width it is drawn in.

    Returns:
        Its height in points.

    """
    leading: float = round(BODY_SIZE * 1.25, 2)
    if isinstance(block, Page1Text):
        return (_page1_lines(block.text, width, block.font) - 1) * leading + BODY_SIZE
    if isinstance(block, Page1Code):
        return PAGE1_CODE_H
    if isinstance(block, Page1Table):
        return _table_height(block.columns, block.rows)
    if isinstance(block, Page1List):
        lines: int = sum(_page1_lines(item, width - BODY_SIZE * 1.7) for item in block.items)
        return (lines - 1) * leading + (len(block.items) - 1) * PAGE1_LIST_GAP + BODY_SIZE
    title_w: float = pdfmetrics.stringWidth(block.title + " ", "Helvetica-Bold", BODY_SIZE)
    note_lines: tuple[str, ...] = _wrap_words(
        block.text, "Helvetica", BODY_SIZE, width - 14, first_width=width - 14 - title_w
    )
    return 7 + (BODY_SIZE + 2.0) * len(note_lines)


def _page1_code_box(c: canvas.Canvas, x: float, top: float, width: float, text: str) -> None:
    """Draw a command in a grey box, on one line, in Courier.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        width: Box width; the command must fit in it.
        text: The command.

    """
    c.saveState()
    c.setFillColor(colors.HexColor(PAGE1_CODE_FILL))
    c.setStrokeColor(colors.HexColor(RULE))
    c.setLineWidth(0.6)
    c.roundRect(x, top - PAGE1_CODE_H, width, PAGE1_CODE_H, 2.5, stroke=1, fill=1)
    c.restoreState()
    _text(c, x + 5, top - PAGE1_CODE_H + 4.0, text, "Courier", PAGE1_CODE_SIZE, INK, max_width=width - 10)


def _page1_draw_block(c: canvas.Canvas, x: float, top: float, width: float, block: Page1Block, bottom: float) -> float:
    """Draw one block below a height.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top of the block.
        width: Its width.
        block: The block.
        bottom: Lowest page y it may reach.

    Returns:
        The block's bottom edge.

    Raises:
        ValueError: If it would run below `bottom`.

    """
    height: float = _page1_block_height(block, width)
    if top - height < bottom - 0.01:
        raise ValueError(f"A block runs {bottom - (top - height):.1f} pt too low: {block!r:.80}")
    first: float = top - 0.78 * BODY_SIZE
    if isinstance(block, Page1Text):
        _draw_paragraph(c, x, first, width, block.text, font=block.font, colour=block.colour)
    elif isinstance(block, Page1Code):
        _page1_code_box(c, x, top, width, block.text)
    elif isinstance(block, Page1Table):
        if sum(column.width for column in block.columns) > width + 0.01:
            raise ValueError(f"A table is wider than its card: {[column.heading for column in block.columns]}")
        _draw_table(c, x, top, block.columns, block.rows)
    elif isinstance(block, Page1List):
        _draw_steps(c, x, first, width, block.items, gap=PAGE1_LIST_GAP, marker=block.marker)
    else:
        _draw_note(c, x, top, width, block.title, block.text, block.tone)
    return top - height


def _page1_card_height(blocks: tuple[Page1Block, ...], width: float) -> float:
    """Measure a card that holds blocks: its title bar, padding and the blocks with their gaps.

    Args:
        blocks: The blocks.
        width: The card's width.

    Returns:
        Its height.

    """
    inner: float = width - 2 * PAGE1_CARD_PAD
    content: float = sum(_page1_block_height(block, inner) for block in blocks)
    return CARD_TITLE_H + 2 * PAGE1_CARD_PAD + content + PAGE1_BLOCK_GAP * (len(blocks) - 1)


def _page1_block_card(
    c: canvas.Canvas,
    x: float,
    top: float,
    width: float,
    title: str,
    blocks: tuple[Page1Block, ...],
    bottom: float = CONTENT_BOTTOM,
    stretch: bool = False,
) -> float:
    """Draw a titled card just tall enough for its blocks, or stretched down to a given bottom.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        width: Width.
        title: Card title.
        blocks: The blocks, top to bottom.
        bottom: Lowest page y the card may reach.
        stretch: Make the card reach `bottom`.

    Returns:
        The card's bottom edge.

    Raises:
        ValueError: If the blocks do not fit above `bottom`.

    """
    card_bottom: float = top - _page1_card_height(blocks, width)
    if card_bottom < bottom - 0.01:
        raise ValueError(f"Card {title!r} runs {bottom - card_bottom:.1f} pt too low")
    if stretch:
        card_bottom = bottom
    y: float = _draw_card(c, x, top, width, card_bottom, title) - PAGE1_CARD_PAD
    for block in blocks:
        y = (
            _page1_draw_block(c, x + PAGE1_CARD_PAD, y, width - 2 * PAGE1_CARD_PAD, block, card_bottom)
            - PAGE1_BLOCK_GAP
        )
    return card_bottom


def _page1_wifi_mark(c: canvas.Canvas, x: float, y: float) -> None:
    """Draw the Wi-Fi sign: a dot with three arcs over it.

    Args:
        c: ReportLab canvas.
        x: The dot's x.
        y: The dot's y.

    """
    c.saveState()
    c.setStrokeColor(colors.HexColor(TEAL))
    c.setFillColor(colors.HexColor(TEAL))
    c.setLineWidth(1.2)
    c.setLineCap(1)
    for radius in (3.2, 6.0, 8.8):
        c.arc(x - radius, y - radius, x + radius, y + radius, startAng=50, extent=80)
    c.circle(x, y, 1.3, stroke=0, fill=1)
    c.restoreState()


def _page1_leader(c: canvas.Canvas, start: Point, end: Point) -> None:
    """Draw a thin leader line from a label to what it names, with a dot at the far end.

    Args:
        c: ReportLab canvas.
        start: Page point at the label.
        end: Page point on the thing named.

    """
    c.saveState()
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setFillColor(colors.HexColor("#334155"))
    c.setLineWidth(0.6)
    c.line(*start, *end)
    c.circle(end[0], end[1], 1.3, stroke=0, fill=1)
    c.restoreState()


def _page1_host(c: canvas.Canvas) -> Point:
    """Draw the WebUI host: an always-on computer on the home network.

    Args:
        c: ReportLab canvas.

    Returns:
        The page point where the Wi-Fi link leaves it.

    """
    x0, y0, x1, y1 = PAGE1_HOST_BOX
    c.saveState()
    c.setFillColor(colors.HexColor("#ffffff"))
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setLineWidth(0.9)
    c.roundRect(x0, y0, x1 - x0, y1 - y0, 4, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#334155"))
    c.roundRect(x0, y1 - 13, x1 - x0, 13, 4, stroke=0, fill=1)
    c.rect(x0, y1 - 13, x1 - x0, 6, stroke=0, fill=1)
    c.restoreState()
    _text(c, (x0 + x1) / 2, y1 - 9.6, "WebUI host", "Helvetica-Bold", 7.6, "#ffffff", "centre", x1 - x0 - 6)
    for index, line in enumerate(
        (
            "always-on Linux computer",
            "running the WebUI: the",
            "web page that controls",
            f"the unit (port {WEBUI_PORT})",
        )
    ):
        _text(c, x0 + 5, y1 - 22.5 - index * 9.0, line, size=MIN_BODY_SIZE, max_width=x1 - x0 - 8)
    return x1, (y0 + y1) / 2 - 6


def _page1_case(c: canvas.Canvas) -> tuple[Point, Point, Box]:
    """Draw the case from above with the lid off: the real plan, board, wires and cores at a small scale.

    Args:
        c: ReportLab canvas.

    Returns:
        The jacket's end inside the case, the cable slot's outer end, and the case's page box.

    """
    cx, cy = PAGE1_CASE_CENTRE
    s: float = PAGE1_CASE_SCALE
    box: Box = _draw_case_plan(c, cx, cy, s, labels=False, board=False)
    view: BoardView = BoardView(cx, cy + CASE.board_y * s, s, False)
    _draw_board_top(c, view, BOARD_LAYOUT, pills=False, routes=False)
    for core in BOARD_LAYOUT.cores:
        points: tuple[Point, ...] = tuple(_case_point(cx, cy, s, board_to_case(point)) for point in core_route(core))
        _draw_route(c, points, cn105_pin(core.pin).core_hex, 0.6)
    for wire in BOARD_LAYOUT.pi_wires:
        _draw_route(c, tuple(_case_point(cx, cy, s, point) for point in pi_wire_route(wire)), wire.colour_hex, 0.6)
    jacket: Point = _case_point(cx, cy, s, board_to_case(jacket_end()))
    slot: Point = _case_point(cx, cy, s, (CASE.length / 2, CASE.cable_slot_y))
    return jacket, slot, box


def _page1_indoor_unit(c: canvas.Canvas) -> tuple[Point, ...]:
    """Draw the indoor unit with its control board and the red five-pin CN105 on it.

    Args:
        c: ReportLab canvas.

    Returns:
        The page points of CN105's pins, pin 1 first.

    """
    x0, y0, x1, y1 = PAGE1_UNIT_BOX
    c.saveState()
    c.setFillColor(colors.HexColor("#ffffff"))
    c.setStrokeColor(colors.HexColor("#64748b"))
    c.setLineWidth(1.0)
    c.roundRect(x0, y0, x1 - x0, y1 - y0, 10, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#cbd5e1"))
    c.roundRect(x0 + 8, y0 + 5, 36, 7, 3, stroke=0, fill=1)
    c.restoreState()
    board: Box = (x0 + 50, y0 + 18, x1 - 8, y1 - 8)
    c.saveState()
    c.setFillColor(colors.HexColor("#166534"))
    c.rect(board[0], board[1], board[2] - board[0], board[3] - board[1], stroke=0, fill=1)
    c.restoreState()
    pitch: float = 7.0
    first_x: float = board[0] + 14
    plug_y: float = board[1] + 8
    c.saveState()
    c.setFillColor(colors.HexColor("#dc2626"))
    c.setStrokeColor(colors.HexColor("#7f1d1d"))
    c.setLineWidth(0.6)
    c.rect(first_x - 4.5, plug_y, 4 * pitch + 9, 10, stroke=1, fill=1)
    c.restoreState()
    pins: tuple[Point, ...] = tuple((first_x + index * pitch, plug_y) for index in range(len(CN105_PINS)))
    c.saveState()
    c.setFillColor(colors.HexColor(PAD_FILL))
    for px, py in pins:
        c.rect(px - 1.2, py + 3.0, 2.4, 4.0, stroke=0, fill=1)
    c.restoreState()
    centre_x: float = (board[0] + board[2]) / 2
    _text(c, centre_x, board[3] - 9, "control board", "Helvetica-Bold", LABEL_SIZE, "#ffffff", "centre")
    _text(c, first_x + 2 * pitch, plug_y + 13.5, "CN105 (red)", "Helvetica-Bold", LABEL_SIZE, "#ffffff", "centre")
    _text(c, first_x - 7.5, plug_y + 2.6, str(CN105_PINS[0].pin), "Helvetica-Bold", LABEL_SIZE, "#ffffff", "right")
    _text(c, pins[-1][0] + 7.5, plug_y + 2.6, str(CN105_PINS[-1].pin), "Helvetica-Bold", LABEL_SIZE, "#ffffff")
    _text(c, (x0 + x1) / 2, y1 + 4, "Mitsubishi indoor unit", "Helvetica-Bold", BODY_SIZE, INK, "centre")
    _text(c, x0 + 8, y0 + 14.5, "vanes", "Helvetica-Bold", LABEL_SIZE, "#64748b")
    return pins


def _page1_overview_columns() -> tuple[tuple[str, str], ...]:
    """Write what the three parts of the circuit do, from the model.

    Returns:
        `(heading, text)` for power, data and the LED.

    """
    supply: Cn105Pin = cn105_pin(1)
    pi_5v: PiWire = wire_for_net("5V_PI")
    unit_tx, unit_rx = cn105_pin(4), cn105_pin(5)
    pi_rx, pi_tx = wire_for_net("PI_RX"), wire_for_net("PI_TX")
    drive, back = wire_for_net("LED_DRIVE"), wire_for_net("LED_RETURN")
    return (
        (
            "Power",
            f"CN105 pin {supply.pin} feeds {supply.signal} through {FUSE_NAME}. The buck makes 5 V from it for "
            f"the Pi's pin {pi_5v.pin}. The installed controller has no USB supply and no switch.",
        ),
        (
            "Data",
            f"The unit's {unit_tx.signal} and {unit_rx.signal} (CN105 pins {unit_tx.pin} and {unit_rx.pin}) are 5 V "
            f"signals. The level converter turns them into 3.3 V for the Pi's UART (pins {pi_rx.pin} and "
            f"{pi_tx.pin}), {UART_SETTINGS}.",
        ),
        (
            "Status LED",
            f"{drive.signal} (pin {drive.pin}) drives the LED through R1 ({RESISTOR_PART.value}) back to pin "
            f"{back.pin}. The case's lid is closed but for one {CASE.led_opening:g} mm opening over the LED and "
            f"{number_word(len(CASE.vent_xs))} vents over the Pi.",
        ),
    )


def _page1_column_width() -> float:
    """Give the width of each of the three text columns under the overview drawing.

    Returns:
        Points.

    """
    count: int = len(_page1_overview_columns())
    return (PAGE_W - 2 * MARGIN - 24 - PAGE1_COLUMN_GAP * (count - 1)) / count


def _page1_overview_layout() -> tuple[float, float]:
    """Place the text under the overview drawing and the card's bottom, before anything is drawn.

    Returns:
        The top of the three text columns and the card's bottom edge.

    """
    cx, cy = PAGE1_CASE_CENTRE
    case_bottom: float = cy - CASE.width / 2 * PAGE1_CASE_SCALE
    cable_label_bottom: float = PAGE1_UNIT_BOX[1] - PAGE1_CABLE_DROP - 21
    text_top: float = min(case_bottom, cable_label_bottom, PAGE1_HOST_BOX[1]) - 10
    width: float = _page1_column_width()
    leading: float = round(BODY_SIZE * 1.25, 2)
    lowest: float = min(
        text_top - BODY_SIZE - 10.5 - (_page1_lines(text, width) - 1) * leading for _, text in _page1_overview_columns()
    )
    return text_top, lowest - PAGE1_CARD_PAD


def _page1_overview_text(c: canvas.Canvas, top: float, bottom: float) -> None:
    """Write the three columns under the drawing: power, data and the LED.

    Args:
        c: ReportLab canvas.
        top: Top of the columns.
        bottom: The card's bottom edge.

    """
    width: float = _page1_column_width()
    for index, (heading, text) in enumerate(_page1_overview_columns()):
        x: float = MARGIN + 12 + index * (width + PAGE1_COLUMN_GAP)
        baseline: float = top - 0.78 * BODY_SIZE
        _text(c, x, baseline, heading, "Helvetica-Bold", BODY_SIZE, TEAL)
        _draw_paragraph(c, x, baseline - 10.5, width, text, bottom=bottom + 4)


def _page1_overview_card(c: canvas.Canvas) -> float:
    """Draw card 1: the controller in place, from the indoor unit to the WebUI, and what each part does.

    Args:
        c: ReportLab canvas.

    Returns:
        The card's bottom edge.

    Raises:
        ValueError: If the drawing leaves the card or meets the host.

    """
    left, right = MARGIN, PAGE_W - MARGIN
    text_top, card_bottom = _page1_overview_layout()
    content_top: float = _draw_card(
        c, left, CONTENT_TOP, right - left, card_bottom, "1. The controller and where it goes"
    )
    jacket, slot, case_box = _page1_case(c)
    pins: tuple[Point, ...] = _page1_indoor_unit(c)
    unit_y0: float = PAGE1_UNIT_BOX[1]
    plug_x: float = (pins[0][0] + pins[-1][0]) / 2
    run_y: float = unit_y0 - PAGE1_CABLE_DROP
    entry: Point = (plug_x, pins[0][1] - 8)
    _draw_route(
        c, (jacket, slot, (slot[0] + 22, slot[1]), (slot[0] + 22, run_y), (plug_x, run_y), entry), "#111827", 2.6
    )
    for index, (pin, (px, py)) in enumerate(zip(CN105_PINS, pins, strict=True)):
        spread: float = (index - 2) * 1.4
        _draw_route(c, ((entry[0] + spread, entry[1]), (px, py - 1), (px, py + 2)), pin.core_hex, 0.8)
    label_x: float = slot[0] + 28
    _text(c, label_x, run_y - 10, f"{number_word(CABLE.cores)}-core cable, {CABLE.product}", size=MIN_BODY_SIZE)
    _text(c, label_x, run_y - 19, f"its {CABLE.housing} plug goes into CN105", size=MIN_BODY_SIZE)
    host_link: Point = _page1_host(c)
    case_left: float = case_box[0]
    link_y: float = host_link[1]
    c.saveState()
    c.setStrokeColor(colors.HexColor(TEAL))
    c.setLineWidth(1.2)
    c.setDash(3, 2)
    c.line(host_link[0] + 4, link_y, case_left - 4, link_y)
    c.restoreState()
    _page1_wifi_mark(c, host_link[0] + 12, link_y + 3)
    _page1_wifi_mark(c, case_left - 12, link_y + 3)
    mid: float = (host_link[0] + case_left) / 2
    _text(c, mid, link_y + 6, f"Wi-Fi, {WIFI_BAND}", "Helvetica-Bold", BODY_SIZE, TEAL, "centre")
    _text(c, mid, link_y - 11, f"WebUI to Pi, port {AGENT_PORT}", size=MIN_BODY_SIZE, align="centre")
    cx, cy = PAGE1_CASE_CENTRE
    s: float = PAGE1_CASE_SCALE
    pi_label: Point = _case_point(cx, cy, s, (0.0, CASE.pi_y - 6.0))
    _text(c, pi_label[0], pi_label[1], PI_BOARD.model, "Helvetica-Bold", LABEL_SIZE, "#166534", "centre")
    _text(
        c,
        (case_box[0] + case_box[2]) / 2,
        case_box[3] + 4,
        "the case from above, lid off",
        "Helvetica-Bold",
        BODY_SIZE,
        INK,
        "centre",
    )
    board_edge: Point = _case_point(cx, cy, s, (-MINI_BOARD.length / 2, CASE.board_y + 6.0))
    label_right: float = case_left - 10
    for index, line in enumerate(("interface board:", "buck and level", "converters, R1, LED")):
        _text(
            c,
            label_right,
            board_edge[1] + 10 - index * 9.0,
            line,
            "Helvetica-Bold" if index == 0 else "Helvetica",
            MIN_BODY_SIZE,
            INK,
            "right",
        )
    _page1_leader(c, (label_right + 2, board_edge[1] + 12.5), board_edge)
    wire: PiWire = wire_for_net("PI_TX")
    wire_point: Point = _case_point(cx, cy, s, (row_x(split_hole(wire.hole)[1]), header_pin_mm(wire.pin)[1] + 4.0))
    wire_label_y: float = wire_point[1] - 4
    _text(
        c,
        label_right,
        wire_label_y,
        f"{number_word(len(BOARD_LAYOUT.pi_wires))} wires to the Pi",
        size=MIN_BODY_SIZE,
        align="right",
    )
    _page1_leader(c, (label_right + 2, wire_label_y + 2.6), wire_point)
    if case_box[3] + 13 > content_top or case_box[0] < PAGE1_HOST_BOX[2] + 84:
        raise ValueError("Page 1 card 1: the drawing leaves its card or meets the host; move PAGE1_CASE_CENTRE.")
    _page1_overview_text(c, text_top, card_bottom)
    return card_bottom


def _page1_safety_height(width: float) -> float:
    """Measure the safety box: its title bar, padding and the six rules.

    Args:
        width: The box's width.

    Returns:
        Its height.

    """
    return (
        CARD_TITLE_H
        + 2 * PAGE1_CARD_PAD
        + _page1_block_height(Page1List(SAFETY_RULES, "number"), width - 2 * PAGE1_CARD_PAD)
    )


def _page1_safety_box(c: canvas.Canvas, x: float, top: float, width: float, bottom: float) -> None:
    """Draw the safety rules: a red box with the six rules numbered.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        width: Width.
        bottom: Bottom edge, at or below the box's own height.

    Raises:
        ValueError: If the rules do not fit above `bottom`.

    """
    fill, border, ink = NOTE_TONES["stop"]
    inner: float = width - 2 * PAGE1_CARD_PAD
    if top - _page1_safety_height(width) < bottom - 0.01:
        raise ValueError("Page 1: the safety rules do not fit their box")
    c.saveState()
    c.setFillColor(colors.HexColor(fill))
    c.setStrokeColor(colors.HexColor(border))
    c.setLineWidth(1.4)
    c.roundRect(x, bottom, width, top - bottom, 6, stroke=1, fill=1)
    c.setFillColor(colors.HexColor(border))
    c.roundRect(x, top - CARD_TITLE_H, width, CARD_TITLE_H, 6, stroke=0, fill=1)
    c.rect(x, top - CARD_TITLE_H, width, 10, stroke=0, fill=1)
    c.restoreState()
    _text(c, x + 10, top - 15, "2. Safety rules: keep them at every step", "Helvetica-Bold", 10, "#ffffff")
    indent: float = BODY_SIZE * 1.7
    y: float = top - CARD_TITLE_H - PAGE1_CARD_PAD - 0.78 * BODY_SIZE
    for number, rule in enumerate(SAFETY_RULES, 1):
        _text(c, x + PAGE1_CARD_PAD + indent - 4, y, str(number), "Helvetica-Bold", BODY_SIZE, border, "right")
        y = _draw_paragraph(c, x + PAGE1_CARD_PAD + indent, y, inner - indent, rule, colour=ink, bottom=bottom + 4)
        y -= PAGE1_LIST_GAP


def _page1_order() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Write the linear order of work: every step moves forward in page order without jumping ahead or back.

    Returns:
        `(what you do, page keys)` in page order.

    """
    wires: str = number_word(len(BOARD_LAYOUT.pi_wires))
    return (
        (
            f"Read the circuit, sort all parts and tools; print the log ({page_ref('troubleshooting')}).",
            ("circuit", "parts"),
        ),
        ("Set the bare Pi up on USB, then unplug USB.", ("pi-setup",)),
        (
            f"Check board, print case, tap {number_word(TAPPED_HOLES)} holes.",
            ("board", "case-print"),
        ),
        (
            f"Cut, tin and solder the parts and {wires} wires.",
            ("wire-prep", "soldering", "solder-wires"),
        ),
        (
            "Mark cavity 1 and measure the cable (breaker off); crimp; solder cores.",
            ("cable-measure", "cable", "solder-cores"),
        ),
        (f"Meter checks. Unplug cable and {wires} wires.", ("meter-checks",)),
        (f"Mount boards. Tape all {wires} wire ends.", ("assembly",)),
        ("Bench test the buck first, then add the Pi.", ("bench-supply", "bench-load")),
        ("Verify and fit F1. Retest the fused cable.", ("fuse", "fuse-check")),
        ("Plug in and test first power; put the wires on the Pi. The lid stays off.", ("install", "wires-on")),
        (
            f"Commission, then close the lid last and fix the case (log: {page_ref('troubleshooting')}).",
            ("commissioning",),
        ),
    )


def _page1_order_blocks(width: float) -> tuple[Page1Block, ...]:
    """Build card 3's block: the linear order of work, each row with its pages in ascending order.

    Args:
        width: The card's width.

    Returns:
        The table.

    """
    inner: float = width - 2 * PAGE1_CARD_PAD
    columns: tuple[Column, ...] = (
        Column("Stage", 28.0),
        Column("What you do (in page order)", inner - 28.0 - 76.0),
        Column("Page", 76.0),
    )
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (str(number), text, ", ".join(page_ref(key) for key in keys))
        for number, (text, keys) in enumerate(_page1_order(), 1)
    )
    return (Page1Table(columns, rows),)


def _page1_proof_rows() -> tuple[tuple[TableCell, ...], ...]:
    """Group what is and is not proven by status.

    Returns:
        One row per status, in the order the model gives them: the status with its colour, then its statements.

    """
    statuses: list[str] = list(dict.fromkeys(claim.status for claim in PROOF))
    return tuple(
        (
            Swatch(PAGE1_PROOF_COLOURS[status], status),
            " ".join(claim.text for claim in PROOF if claim.status == status),
        )
        for status in statuses
    )


def _draw_page_1(c: canvas.Canvas) -> None:
    """Draw page 1: what you are building, the safety rules, the linear order of work and what is not yet proven.

    Args:
        c: ReportLab canvas.

    Raises:
        ValueError: If a card or the credit line does not fit the page.

    """
    _draw_page_frame(c, PAGE1_KEY)
    row_top: float = _page1_overview_card(c) - PAGE1_GAP
    right_x: float = MARGIN + PAGE1_LEFT_W + PAGE1_GAP
    right_w: float = PAGE_W - MARGIN - right_x
    order: tuple[Page1Block, ...] = _page1_order_blocks(right_w)
    row_bottom: float = row_top - max(_page1_safety_height(PAGE1_LEFT_W), _page1_card_height(order, right_w))
    _page1_safety_box(c, MARGIN, row_top, PAGE1_LEFT_W, row_bottom)
    _page1_block_card(c, right_x, row_top, right_w, "3. The order of work", order, row_bottom, stretch=True)
    width: float = PAGE_W - 2 * MARGIN
    inner: float = width - 2 * PAGE1_CARD_PAD
    proof: Page1Table = Page1Table((Column("Status", 108.0), Column("What", inner - 108.0)), _page1_proof_rows())
    credit: str = (
        f"Based on MiniSplitPi ({MINISPLITPI_URL}; code at {MINISPLITPI_CODE_URL}); every difference is on "
        f"{page_ref('circuit')}."
    )
    if _page1_lines(credit, inner) != 1:
        raise ValueError("Page 1: the MiniSplitPi credit must fit on one line")
    _page1_block_card(
        c,
        MARGIN,
        row_bottom - PAGE1_GAP,
        width,
        "4. What is proven and what is not",
        (proof, Page1Text(credit), Page1Text(PROJECT_FOLDER)),
        CONTENT_BOTTOM,
    )


PAGE2_KEY: str = "circuit"
PAGE2_SCHEMATIC_BOTTOM: float = 389.0
PAGE2_TABLES_BOTTOM: float = 151.0
PAGE2_NETLIST_W: float = 318.0
PAGE2_NOTES_X: float = 446.0
_PAGE2_PITCH: float = 16.0
_PAGE2_WIRE: float = 1.8
_PAGE2_CASED_WIRE: float = 3.6
_PAGE2_HOP: float = 4.0
_PAGE2_DOT: float = 2.6
_PAGE2_CLEARANCE: float = 5.0
_PAGE2_CN105: Point = (104.0, 630.0)
_PAGE2_CN105_STEP: float = 13.0
_PAGE2_BUCK: Point = (280.0, 652.0)
_PAGE2_LLC: Point = (124.0, 512.0)
_PAGE2_LLC_ROWS: float = 42.0
_PAGE2_HEADER_ROWS: tuple[float, float] = (439.0, 455.0)
_PAGE2_HEADER_PAIRS: int = 7
_PAGE2_GROUND_X: float = 400.0
_PAGE2_LANES: dict[str, float] = {"GND": 496.0, "PI_RX": 485.0, "PI_TX": 474.0, "3V3": 424.0, "LED_RETURN": 396.0}
_PAGE2_LED_Y: float = 415.0
_PAGE2_ON_MODULE: dict[str, str] = {"LLC.GND_HV": "LLC.GND_LV"}
_PAGE2_FREE_PINS: tuple[int, ...] = (13, 14)
_PAGE2_MINISPLITPI_COLOURS: dict[str, str] = {
    "VIN": "red",
    "GND": "black",
    "5V_HV": "yellow",
    "UNIT_TX": "green",
    "PI_RX": "green",
    "PI_TX": "blue",
    "UNIT_RX": "blue",
    "5V_PI": "orange",
    "3V3": "pink",
    "LED_DRIVE": "pink",
    "LED_RETURN": "black",
}
_PAGE2_NETLIST_COLUMNS: tuple[Column, ...] = (Column("Net", 60.0), Column("Joins", 174.0), Column("Colour", 68.0))
_PAGE2_CN105_COLUMNS: tuple[Column, ...] = (
    Column("Pin", 24.0),
    Column("Signal", 36.0),
    Column("What it is", 82.0),
    Column("Core", 66.0),
)
_PAGE2_PI_COLUMNS: tuple[Column, ...] = (
    Column("Pin", 24.0),
    Column("Signal", 64.0),
    Column("Net", 62.0),
    Column("Wire", 58.0),
)

_Page2Segment: TypeAlias = tuple[str, Point, Point]


def _page2_net(name: str) -> Net:
    """Give one net of the netlist.

    Args:
        name: Net name.

    Returns:
        The net.

    Raises:
        KeyError: If the netlist has no such net.

    """
    for net in NETLIST:
        if net.name == name:
            return net
    raise KeyError(f"No net {name!r}")


def _page2_end(net: str, part: str) -> str:
    """Name the one terminal of a net on a part, leaving out a pad that its module joins to another.

    Args:
        net: Net name.
        part: Part prefix: `CN105`, `BUCK`, `LLC`, `PI`, `R1` or `LED`.

    Returns:
        The terminal, such as `BUCK.Vin`.

    Raises:
        ValueError: If the net has no such terminal, or more than one.

    """
    found: list[str] = [
        terminal
        for terminal in _page2_net(net).terminals
        if terminal.partition(".")[0] == part and terminal not in _PAGE2_ON_MODULE
    ]
    if len(found) != 1:
        raise ValueError(f"Page 2: net {net} has {len(found)} terminals on {part}, not one")
    return found[0]


def _page2_pin(terminal: str) -> int:
    """Give the Pi pin number of a `PI.n` terminal.

    Args:
        terminal: Terminal name.

    Returns:
        The pin number.

    """
    return int(terminal.partition(".")[2])


def _page2_terminals() -> dict[str, Point]:
    """Place every terminal of the circuit drawing on the page.

    Returns:
        Terminal names to page points.

    """
    pitch: float = _PAGE2_PITCH
    points: dict[str, Point] = {}
    x, y = _PAGE2_CN105
    for index, pin in enumerate(CN105_PINS):
        points[f"CN105.{pin.pin}"] = (x, y - index * _PAGE2_CN105_STEP)
    points[FUSE_INPUT] = (x + 40, y)
    points[FUSE_OUTPUT] = (x + 72, y)
    for module, (x0, y0), rows in (
        (LEVEL_CONVERTER, _PAGE2_LLC, _PAGE2_LLC_ROWS),
        (BUCK_CONVERTER, _PAGE2_BUCK, 0.0),
    ):
        first_x: float = min(pad.x for pad in module.pads)
        low_y: float = min(pad.y for pad in module.pads)
        for pad in module.pads:
            step: int = round((pad.x - first_x) / MINI_BOARD.pitch)
            points[f"{module.key}.{pad.key}"] = (x0 + step * pitch, y0 + (rows if pad.y > low_y else 0.0))
    supply_pin: int = _page2_pin(_page2_end("5V_PI", "PI"))
    header_x: float = points[_page2_end("5V_PI", "BUCK")][0] - ((supply_pin + 1) // 2 - 1) * pitch
    odd_y, even_y = _PAGE2_HEADER_ROWS
    for pin in range(1, 2 * _PAGE2_HEADER_PAIRS + 1):
        points[f"PI.{pin}"] = (header_x + ((pin + 1) // 2 - 1) * pitch, even_y if pin % 2 == 0 else odd_y)
    drive_x: float = points[_page2_end("LED_DRIVE", "PI")][0]
    for terminal, offset in (
        (_page2_end("LED_DRIVE", "R1"), 1.0),
        (_page2_end("LED_MID", "R1"), 2.75),
        (_page2_end("LED_MID", "LED"), 3.25),
        (_page2_end("LED_RETURN", "LED"), 4.25),
    ):
        points[terminal] = (drive_x + offset * pitch, _PAGE2_LED_Y)
    return points


def _page2_routes(points: dict[str, Point]) -> tuple[tuple[str, tuple[Point, ...]], ...]:
    """Route every net of the netlist as square-cornered lines, the way MiniSplitPi's diagram runs them.

    Args:
        points: The terminals' page points.

    Returns:
        `(net, points)` for every line.

    """

    def at(net: str, part: str) -> Point:
        """Locate a net's terminal on one part.

        Args:
            net: Net name.
            part: Part prefix.

        Returns:
            Its page point.

        """
        return points[_page2_end(net, part)]

    def bend(first: Point, second: Point) -> tuple[Point, ...]:
        """Run across from the first point, then up or down to the second.

        Args:
            first: Start.
            second: End.

        Returns:
            The line's points.

        """
        return first, (second[0], first[1]), second

    def lane(net: str, first: Point, second: Point) -> tuple[Point, ...]:
        """Run down from the first point to the net's lane, along it, and up or down to the second point.

        Args:
            net: Net name, which picks the lane.
            first: Start.
            second: End.

        Returns:
            The line's points.

        """
        height: float = _PAGE2_LANES[net]
        return first, (first[0], height), (second[0], height), second

    ground: Point = at("GND", "CN105")
    ground_lane: float = _PAGE2_LANES["GND"]
    level_ground: Point = at("GND", "LLC")
    buck_ground: Point = at("GND", "BUCK")
    pi_ground: Point = at("GND", "PI")
    cathode: Point = at("LED_RETURN", "LED")
    jog: float = cathode[0] + 0.6 * _PAGE2_PITCH
    return (
        ("12V_IN", (at("12V_IN", "CN105"), points[FUSE_INPUT])),
        ("VIN", bend(points[FUSE_OUTPUT], at("VIN", "BUCK"))),
        (
            "GND",
            (
                ground,
                (_PAGE2_GROUND_X, ground[1]),
                (_PAGE2_GROUND_X, ground_lane),
                (level_ground[0], ground_lane),
                level_ground,
            ),
        ),
        ("GND", (buck_ground, (buck_ground[0], ground[1]))),
        ("GND", ((pi_ground[0], ground_lane), pi_ground)),
        ("5V_HV", bend(at("5V_HV", "CN105"), at("5V_HV", "LLC"))),
        ("UNIT_TX", bend(at("UNIT_TX", "CN105"), at("UNIT_TX", "LLC"))),
        ("UNIT_RX", bend(at("UNIT_RX", "CN105"), at("UNIT_RX", "LLC"))),
        ("5V_PI", (at("5V_PI", "BUCK"), at("5V_PI", "PI"))),
        ("3V3", lane("3V3", at("3V3", "LLC"), at("3V3", "PI"))),
        ("PI_RX", lane("PI_RX", at("PI_RX", "LLC"), at("PI_RX", "PI"))),
        ("PI_TX", lane("PI_TX", at("PI_TX", "LLC"), at("PI_TX", "PI"))),
        ("LED_DRIVE", (at("LED_DRIVE", "PI"), (at("LED_DRIVE", "PI")[0], _PAGE2_LED_Y), at("LED_DRIVE", "R1"))),
        ("LED_MID", (at("LED_MID", "R1"), at("LED_MID", "LED"))),
        (
            "LED_RETURN",
            (
                cathode,
                (jog, cathode[1]),
                (jog, _PAGE2_LANES["LED_RETURN"]),
                (at("LED_RETURN", "PI")[0], _PAGE2_LANES["LED_RETURN"]),
                at("LED_RETURN", "PI"),
            ),
        ),
    )


def _page2_segments(routes: tuple[tuple[str, tuple[Point, ...]], ...]) -> tuple[_Page2Segment, ...]:
    """Split the routes into straight segments.

    Args:
        routes: `(net, points)` for every line.

    Returns:
        `(net, start, end)` for every segment.

    Raises:
        ValueError: If a segment has no length or is neither across nor up and down the page.

    """
    segments: list[_Page2Segment] = []
    for net, points in routes:
        for first, second in zip(points, points[1:], strict=False):
            if first == second or (first[0] != second[0] and first[1] != second[1]):
                raise ValueError(f"Page 2: the {net} line from {first} to {second} is not square to the page")
            segments.append((net, first, second))
    return tuple(segments)


def _page2_box(segment: _Page2Segment) -> Box:
    """Give a segment's extent.

    Args:
        segment: `(net, start, end)`.

    Returns:
        `(x0, y0, x1, y1)`.

    """
    _, (x1, y1), (x2, y2) = segment
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def _page2_gap(first: Box, second: Box) -> float:
    """Measure the shortest distance between two square-on segments, zero where they touch or cross.

    Args:
        first: One segment's extent.
        second: The other's.

    Returns:
        The distance in points.

    """
    dx: float = max(0.0, max(first[0], second[0]) - min(first[2], second[2]))
    dy: float = max(0.0, max(first[1], second[1]) - min(first[3], second[3]))
    return math.hypot(dx, dy)


def _page2_on(point: Point, box: Box) -> bool:
    """Say whether a point lies on a segment, ends included.

    Args:
        point: The point.
        box: The segment's extent.

    Returns:
        True when it does.

    """
    return box[0] - 0.01 <= point[0] <= box[2] + 0.01 and box[1] - 0.01 <= point[1] <= box[3] + 0.01


def _page2_check_wiring(
    segments: tuple[_Page2Segment, ...], points: dict[str, Point]
) -> tuple[dict[int, tuple[float, ...]], tuple[tuple[str, Point], ...]]:
    """Check that the drawing shows the netlist and nothing else, and find its hops and junctions.

    Args:
        segments: Every segment.
        points: The terminals' page points.

    Returns:
        The hop heights on each upright segment (by index), and `(net, point)` for every junction dot.

    Raises:
        ValueError: If two nets touch or come too close, a net crosses itself, a terminal is missed or wrongly
            joined, or a net falls apart.

    """
    boxes: list[Box] = [_page2_box(segment) for segment in segments]
    hops: dict[int, list[float]] = {}
    junctions: list[tuple[str, Point]] = []
    for index, (net, start, end) in enumerate(segments):
        for other in range(index + 1, len(segments)):
            other_net, other_start, other_end = segments[other]
            gap: float = _page2_gap(boxes[index], boxes[other])
            upright: bool = start[0] == end[0]
            square: bool = upright != (other_start[0] == other_end[0])
            ends: tuple[Point, ...] = (start, end, other_start, other_end)
            if net != other_net:
                if square and gap == 0.0:
                    vertical, level = (index, other) if upright else (other, index)
                    cross: Point = (boxes[vertical][0], boxes[level][1])
                    if all(math.dist(cross, point) >= _PAGE2_HOP + 1.5 for point in ends):
                        hops.setdefault(vertical, []).append(cross[1])
                        continue
                if gap < _PAGE2_CLEARANCE:
                    raise ValueError(f"Page 2: the {net} and {other_net} lines come {gap:.1f} pt apart near {start}")
            elif gap == 0.0:
                meeting: list[Point] = [
                    point for point in ends if _page2_on(point, boxes[index]) and _page2_on(point, boxes[other])
                ]
                if not meeting or (not square and len(set(meeting)) > 1):
                    raise ValueError(f"Page 2: two {net} segments cross or overlap near {start}")
    terminal_at: dict[Point, str] = {point: name for name, point in points.items()}
    for (net, start, end), box in zip(segments, boxes, strict=True):
        for point, name in terminal_at.items():
            if _page2_on(point, box) and net_of(_PAGE2_ON_MODULE.get(name, name)) != net:
                raise ValueError(f"Page 2: the {net} line runs onto {name}, which is not on that net")
            if _page2_on(point, box) and point not in (start, end):
                raise ValueError(f"Page 2: the {net} line runs over {name} instead of ending there")
    ends_of: dict[str, list[Point]] = {}
    for net, start, end in segments:
        ends_of.setdefault(net, []).extend((start, end))
    for net, net_ends in ends_of.items():
        for point in sorted(set(net_ends)):
            count: int = net_ends.count(point)
            on_middle: bool = any(
                segment[0] == net and _page2_on(point, box) and point not in (segment[1], segment[2])
                for segment, box in zip(segments, boxes, strict=True)
            )
            if point in terminal_at:
                continue
            if on_middle or count >= 3:
                junctions.append((net, point))
            elif count == 1:
                raise ValueError(f"Page 2: a {net} line ends at {point} on nothing")
    for net in NETLIST:
        wanted: set[str] = {terminal for terminal in net.terminals if terminal not in _PAGE2_ON_MODULE}
        reached: set[str] = {terminal_at[point] for point in ends_of.get(net.name, []) if point in terminal_at}
        if reached != wanted:
            raise ValueError(f"Page 2: the {net.name} lines reach {sorted(reached)}, not {sorted(wanted)}")
        mine: list[int] = [index for index, segment in enumerate(segments) if segment[0] == net.name]
        group: set[int] = {mine[0]}
        grown: bool = True
        while grown:
            grown = False
            for index in mine:
                if index not in group and any(_page2_gap(boxes[index], boxes[other]) == 0.0 for other in group):
                    group.add(index)
                    grown = True
        if len(group) != len(mine):
            raise ValueError(f"Page 2: the {net.name} lines are not one connected piece")
    return {index: tuple(sorted(heights)) for index, heights in hops.items()}, tuple(junctions)


def _page2_colour_names() -> dict[str, str]:
    """Name the drawing colours after the real cores and wires that have them.

    Returns:
        `#rrggbb` to a colour name, such as `#ffffff` to `white`.

    Raises:
        ValueError: If one colour has two names.

    """
    names: dict[str, str] = {}
    pairs: list[tuple[str, str]] = [(pin.core_hex, pin.core) for pin in CN105_PINS]
    pairs += [(wire.colour_hex, wire.colour) for wire in BOARD_LAYOUT.pi_wires]
    for colour, name in pairs:
        if names.setdefault(colour, name) != name:
            raise ValueError(f"Page 2: {colour} is both {names[colour]} and {name}")
    return names


def _page2_net_colour_name(net: str) -> str:
    """Name the colour a net is drawn in.

    Args:
        net: Net name.

    Returns:
        Its colour's name.

    """
    return _page2_colour_names()[_page2_net(net).colour]


def _page2_cased(colour: str) -> bool:
    """Say whether a line colour is so light that it needs a dark casing to show on paper.

    Args:
        colour: `#rrggbb`.

    Returns:
        True for white and near-white.

    """
    red, green, blue = (int(colour[index : index + 2], 16) for index in (1, 3, 5))
    return 0.299 * red + 0.587 * green + 0.114 * blue > 200


def _page2_draw_wires(
    c: canvas.Canvas,
    segments: tuple[_Page2Segment, ...],
    hops: dict[int, tuple[float, ...]],
    junctions: tuple[tuple[str, Point], ...],
) -> None:
    """Draw every segment in its net's colour, upright segments hopping over the lines they cross, then the dots.

    Args:
        c: ReportLab canvas.
        segments: Every segment.
        hops: Hop heights on each upright segment, by index.
        junctions: `(net, point)` for every junction dot.

    """
    c.saveState()
    c.setLineCap(1)
    c.setLineJoin(1)
    for casing in (True, False):
        for index, (net, start, end) in enumerate(segments):
            colour: str = _page2_net(net).colour
            if casing and not _page2_cased(colour):
                continue
            c.setStrokeColor(colors.HexColor(CASING if casing else colour))
            c.setLineWidth(_PAGE2_CASED_WIRE if casing else _PAGE2_WIRE)
            heights: tuple[float, ...] = hops.get(index, ())
            if not heights:
                c.line(*start, *end)
                continue
            x: float = start[0]
            low, high = sorted((start[1], end[1]))
            r: float = _PAGE2_HOP
            for piece_low, piece_high in zip((low, *(h + r for h in heights)), (*(h - r for h in heights), high)):
                c.line(x, piece_low, x, piece_high)
            for height in heights:
                c.arc(x - r, height - r, x + r, height + r, startAng=-90, extent=180)
    c.restoreState()
    for net, (x, y) in junctions:
        c.saveState()
        c.setFillColor(colors.HexColor(_page2_net(net).colour))
        c.circle(x, y, _PAGE2_DOT, stroke=0, fill=1)
        c.restoreState()


def _page2_draw_cn105(c: canvas.Canvas, points: dict[str, Point]) -> None:
    """Draw CN105 as a red housing with its five pins, each named, and the core colour over each line's start.

    Args:
        c: ReportLab canvas.
        points: The terminals' page points.

    """
    ends: list[Point] = [points[f"CN105.{pin.pin}"] for pin in CN105_PINS]
    right: float = ends[0][0]
    top: float = max(y for _, y in ends) + 7
    bottom: float = min(y for _, y in ends) - 7
    c.saveState()
    c.setFillColor(colors.HexColor("#dc2626"))
    c.setStrokeColor(colors.HexColor("#7f1d1d"))
    c.setLineWidth(0.8)
    c.roundRect(right - 12, bottom, 12, top - bottom, 1.5, stroke=1, fill=1)
    c.setFillColor(colors.HexColor(PAD_FILL))
    for x, y in ends:
        c.rect(right - 8, y - 2, 4, 4, stroke=0, fill=1)
    c.restoreState()
    for pin, (x, y) in zip(CN105_PINS, ends, strict=True):
        _text(c, right - 16, y - 2.6, f"{pin.pin}  {pin.signal}", "Helvetica", MIN_BODY_SIZE, INK, "right")
        _text(c, x + 3, y + 2.2, pin.core, "Helvetica-Bold", LABEL_SIZE_MIN, MUTED)
    label_x: float = right - 58
    c.saveState()
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(0.8)
    c.line(label_x + 7, bottom + 1, label_x + 7, top - 1)
    c.translate(label_x, (top + bottom) / 2)
    c.rotate(90)
    _text(c, 0, -3, "CN105", "Helvetica-Bold", 9, INK, "centre")
    c.restoreState()


def _page2_draw_modules(c: canvas.Canvas, points: dict[str, Point]) -> None:
    """Draw the level converter and the buck converter as blocks with their pads in order, labels on the pads.

    Args:
        c: ReportLab canvas.
        points: The terminals' page points.

    """
    pitch: float = _PAGE2_PITCH
    for module in (LEVEL_CONVERTER, BUCK_CONVERTER):
        pads: tuple[tuple[Pad, Point], ...] = tuple((pad, points[f"{module.key}.{pad.key}"]) for pad in module.pads)
        xs: list[float] = [point[0] for _, point in pads]
        ys: list[float] = [point[1] for _, point in pads]
        top: float = max(ys) + (2.0 * pitch if module is BUCK_CONVERTER else 0.56 * pitch)
        box: Box = (min(xs) - 0.56 * pitch, min(ys) - 0.5 * pitch, max(xs) + 0.56 * pitch, top)
        _draw_module_body(c, box, module, pads, (0.0, 0.6 * pitch), LABEL_SIZE, 1.0, pitch)
    level_box_left: float = min(points[f"LLC.{pad.key}"][0] for pad in LEVEL_CONVERTER.pads) - 0.56 * pitch - 6
    level_mid: float = (_PAGE2_LLC[1] + _PAGE2_LLC[1] + _PAGE2_LLC_ROWS) / 2
    _text(c, level_box_left, level_mid + 2, LEVEL_CONVERTER.name, "Helvetica-Bold", MIN_BODY_SIZE, INK, "right")
    _text(c, level_box_left, level_mid - 8, LEVEL_CONVERTER.product, "Helvetica", MIN_BODY_SIZE, INK, "right")
    level_right: float = max(points[f"LLC.{pad.key}"][0] for pad in LEVEL_CONVERTER.pads) + 0.56 * pitch + 5
    hv_y: float = _PAGE2_LLC[1] + _PAGE2_LLC_ROWS
    for y, lines in (
        (hv_y, ("HV row:", "the unit's 5 V side")),
        (_PAGE2_LLC[1], ("LV row:", "the Pi's 3.3 V side")),
    ):
        _text(c, level_right, y + 1, lines[0], "Helvetica-Bold", LABEL_SIZE, INK)
        _text(c, level_right, y - 8, lines[1], "Helvetica", MIN_BODY_SIZE, INK)
    buck_left: float = min(points[f"BUCK.{pad.key}"][0] for pad in BUCK_CONVERTER.pads) - 0.56 * pitch - 6
    buck_y: float = _PAGE2_BUCK[1] + 1.2 * pitch
    _text(c, buck_left, buck_y, BUCK_CONVERTER.name, "Helvetica-Bold", MIN_BODY_SIZE, INK, "right")
    _text(c, buck_left, buck_y - 10, BUCK_CONVERTER.product, "Helvetica", MIN_BODY_SIZE, INK, "right")


def _page2_draw_header(c: canvas.Canvas, points: dict[str, Point], used: frozenset[int]) -> None:
    """Draw the pin-1 end of the Pi header: two rows of pins, even pins in the upper row, the unused ones numbered.

    Args:
        c: ReportLab canvas.
        points: The terminals' page points.
        used: Pi pins a line goes to.

    """
    pitch: float = _PAGE2_PITCH
    pins: range = range(1, 2 * _PAGE2_HEADER_PAIRS + 1)
    odd_y, even_y = _PAGE2_HEADER_ROWS
    left: float = points["PI.1"][0] - 0.6 * pitch
    right: float = points[f"PI.{pins[-1]}"][0] + 0.6 * pitch
    c.saveState()
    c.setFillColor(colors.HexColor(BOARD_FILL))
    c.roundRect(left, odd_y - 0.5 * pitch, right - left, even_y - odd_y + pitch, 2, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(PAD_FILL))
    for pin in pins:
        if pin not in used:
            x, y = points[f"PI.{pin}"]
            c.rect(x - 0.13 * pitch, y - 0.13 * pitch, 0.26 * pitch, 0.26 * pitch, stroke=0, fill=1)
    c.restoreState()
    for pin in pins:
        if pin not in used:
            x, y = points[f"PI.{pin}"]
            label_y: float = y + 0.5 * pitch + 2.2 if pin % 2 == 0 else y - 0.5 * pitch - 2.2 - 0.72 * LABEL_SIZE
            _text(c, x, label_y, str(pin), "Helvetica-Bold", LABEL_SIZE, MUTED, "centre")
    _text(c, left - 6, even_y - 2.6, PI_BOARD.model, "Helvetica-Bold", MIN_BODY_SIZE, INK, "right")
    _text(
        c,
        left - 6,
        odd_y - 2.6,
        f"header, pins 1 to {pins[-1]} of {PI_HEADER_PINS}",
        "Helvetica",
        MIN_BODY_SIZE,
        INK,
        "right",
    )


def _page2_draw_pins(c: canvas.Canvas, points: dict[str, Point], used: frozenset[int]) -> None:
    """Draw a disc on every used Pi pin, in its wire's colour, with the pin number.

    Args:
        c: ReportLab canvas.
        points: The terminals' page points.
        used: Pi pins a line goes to.

    """
    for pin in sorted(used):
        x, y = points[f"PI.{pin}"]
        net: str | None = net_of(f"PI.{pin}")
        if net is None:
            raise ValueError(f"Page 2: Pi pin {pin} is on no net")
        _draw_disc(c, x, y, 6.2, str(pin), _page2_net(net).colour)


def _page2_draw_fuse(c: canvas.Canvas, points: dict[str, Point]) -> None:
    """Draw the inline fuse between the two distinct red nets near the plug."""
    x, y = points[FUSE_INPUT]
    end_x, _ = points[FUSE_OUTPUT]
    c.saveState()
    c.setStrokeColor(colors.HexColor(INK))
    c.setFillColor(colors.white)
    c.setLineWidth(1.0)
    c.rect(x, y - 4, end_x - x, 8, stroke=1, fill=1)
    c.line(x, y, end_x, y)
    c.restoreState()
    _text(c, (x + end_x) / 2, y + 8, f"{FUSE_NAME}  Fuse", "Helvetica-Bold", LABEL_SIZE, INK, "centre")


def _page2_draw_r1_led(c: canvas.Canvas, points: dict[str, Point]) -> None:
    """Draw R1 with its bands and the LED as a diode symbol, its bar on the cathode side, each named below.

    Args:
        c: ReportLab canvas.
        points: The terminals' page points.

    """
    first, second = points[_page2_end("LED_DRIVE", "R1")], points[_page2_end("LED_MID", "R1")]
    _draw_resistor(c, first, second, 3.2)
    anode, cathode = points[_page2_end("LED_MID", "LED")], points[_page2_end("LED_RETURN", "LED")]
    half: float = 5.5
    c.saveState()
    c.setFillColor(colors.HexColor(LED_COLOUR))
    c.setStrokeColor(colors.HexColor("#7f1d1d"))
    c.setLineWidth(0.8)
    triangle = c.beginPath()
    triangle.moveTo(anode[0], anode[1] - half)
    triangle.lineTo(anode[0], anode[1] + half)
    triangle.lineTo(cathode[0] - 1.6, cathode[1])
    triangle.close()
    c.drawPath(triangle, stroke=1, fill=1)
    bar = c.beginPath()
    bar.rect(cathode[0] - 1.6, cathode[1] - half, 1.6, 2 * half)
    c.drawPath(bar, stroke=1, fill=1)
    for offset in (0.0, 4.0):
        arrow = c.beginPath()
        start: Point = (anode[0] + 4 + offset, anode[1] + half + 1)
        tip: Point = (start[0] + 4, start[1] + 4)
        arrow.moveTo(*start)
        arrow.lineTo(*tip)
        arrow.moveTo(tip[0] - 2.2, tip[1])
        arrow.lineTo(*tip)
        arrow.lineTo(tip[0], tip[1] - 2.2)
        c.drawPath(arrow, stroke=1, fill=0)
    c.restoreState()
    label_y: float = first[1] - 12
    _text(
        c,
        (first[0] + second[0]) / 2,
        label_y,
        f"R1, {RESISTOR_PART.value}",
        "Helvetica-Bold",
        LABEL_SIZE,
        INK,
        "centre",
    )
    _text(c, (anode[0] + cathode[0]) / 2, label_y, "LED", "Helvetica-Bold", LABEL_SIZE, INK, "centre")


def _page2_colour_line() -> str:
    """Say where the drawing's colours differ from MiniSplitPi's.

    Returns:
        One sentence.

    """
    ours: Callable[[str], str] = _page2_net_colour_name
    theirs: dict[str, str] = _PAGE2_MINISPLITPI_COLOURS
    return (
        f"Colours that differ from MiniSplitPi's drawing: its TX line is {theirs['UNIT_TX']} on both sides of the "
        f"level converter (here {ours('UNIT_TX')} on the cable side, as the core is {ours('UNIT_TX')}, and "
        f"{ours('PI_RX')} on the Pi side); its 3.3 V line is {theirs['3V3']} (here {ours('3V3')}); its LED lines are "
        f"{theirs['LED_DRIVE']} and {theirs['LED_RETURN']} (here {ours('LED_DRIVE')} and {ours('LED_RETURN')})."
    )


def _page2_unconnected_line() -> str:
    """Name the pads no line goes to.

    Returns:
        One or two sentences.

    """
    buck: list[str] = [terminal_label(t).removeprefix("buck ") for t in UNCONNECTED if t.startswith("BUCK.")]
    level: list[str] = [terminal_label(t).split()[-1] for t in UNCONNECTED if t.startswith("LLC.")]
    joined: Pad = next(pad for pad in LEVEL_CONVERTER.pads if f"LLC.{pad.key}" in _PAGE2_ON_MODULE)
    free: str = join_words([str(pin) for pin in _PAGE2_FREE_PINS])
    return (
        f"No line goes to the buck's {join_words(buck)} (the module pulls it up, so the converter runs) or to the "
        f"level converter's {join_words(level)}. The level converter's two {joined.label} pads are joined on the "
        f"module. Pi pins without a disc stay free, {free} included."
    )


def _page2_draw_notes(c: canvas.Canvas, x: float, top: float, width: float, bottom: float) -> None:
    """Draw the column beside the drawing: how to read it, and what it leaves out.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Baseline of the first line.
        width: Column width.
        bottom: Lowest page y the text may reach.

    """
    # The write-up's address is wider than this column at the note's size, so it is printed under the drawing, in the
    # same card (`_page2_schematic_card`).
    y: float = _draw_paragraph(
        c,
        x,
        top,
        width,
        'Laid out like the wiring diagram at the end of "Hardware" in MiniSplitPi\'s write-up (its address is under '
        "the drawing), so you can lay the two side by side.",
        font="Helvetica-Bold",
        bottom=bottom,
    )
    symbol_w: float = 16.0
    ground: str = _page2_net("GND").colour
    tx: str = _page2_net("UNIT_TX").colour
    for kind, text in (
        ("dot", "A dot: the lines are joined."),
        ("hop", "A hop: the lines cross; they are not joined."),
        ("cased", f"A {_page2_net_colour_name('UNIT_TX')} line has a dark edge so that it shows."),
    ):
        y -= 4
        sx, sy = x + symbol_w / 2 - 2, y + 2.6
        c.saveState()
        c.setLineCap(1)
        if kind == "dot":
            c.setStrokeColor(colors.HexColor(ground))
            c.setLineWidth(_PAGE2_WIRE)
            c.line(sx - 6, sy, sx + 6, sy)
            c.line(sx, sy, sx, sy - 6)
            c.setFillColor(colors.HexColor(ground))
            c.circle(sx, sy, _PAGE2_DOT, stroke=0, fill=1)
        elif kind == "hop":
            c.setStrokeColor(colors.HexColor(ground))
            c.setLineWidth(_PAGE2_WIRE)
            c.line(sx - 7, sy, sx + 7, sy)
            c.setStrokeColor(colors.HexColor(_page2_net("5V_PI").colour))
            c.line(sx - 1, sy - 7, sx - 1, sy - _PAGE2_HOP)
            c.line(sx - 1, sy + _PAGE2_HOP, sx - 1, sy + 7)
            c.arc(sx - 1 - _PAGE2_HOP, sy - _PAGE2_HOP, sx - 1 + _PAGE2_HOP, sy + _PAGE2_HOP, startAng=-90, extent=180)
        else:
            for stroke, line_width in ((CASING, _PAGE2_CASED_WIRE), (tx, _PAGE2_WIRE)):
                c.setStrokeColor(colors.HexColor(stroke))
                c.setLineWidth(line_width)
                c.line(sx - 6, sy, sx + 6, sy)
        c.restoreState()
        y = _draw_paragraph(c, x + symbol_w + 2, y, width - symbol_w - 2, text, bottom=bottom)
    for text in (
        "The lines take the colours of the real cable cores and Pi wires.",
        _page2_colour_line(),
        _page2_unconnected_line(),
    ):
        y = _draw_paragraph(c, x, y - 5, width, text, bottom=bottom)


def _page2_schematic_card(c: canvas.Canvas) -> None:
    """Draw card 1: the circuit drawing and the column that explains it.

    Args:
        c: ReportLab canvas.

    """
    content_top: float = _draw_card(
        c, MARGIN, CONTENT_TOP, PAGE_W - 2 * MARGIN, PAGE2_SCHEMATIC_BOTTOM, "1. The circuit, drawn like MiniSplitPi's"
    )
    points: dict[str, Point] = _page2_terminals()
    segments: tuple[_Page2Segment, ...] = _page2_segments(_page2_routes(points))
    hops, junctions = _page2_check_wiring(segments, points)
    used: frozenset[int] = frozenset(
        _page2_pin(name)
        for name, point in points.items()
        if name.startswith("PI.") and any(point in (start, end) for _, start, end in segments)
    )
    _page2_draw_modules(c, points)
    _page2_draw_header(c, points, used)
    _page2_draw_cn105(c, points)
    _page2_draw_wires(c, segments, hops, junctions)
    _page2_draw_fuse(c, points)
    _page2_draw_pins(c, points, used)
    _page2_draw_r1_led(c, points)
    _page2_draw_notes(
        c, PAGE2_NOTES_X, content_top - 14, PAGE_W - MARGIN - 8 - PAGE2_NOTES_X, PAGE2_SCHEMATIC_BOTTOM + 6
    )
    # Under the drawing, below the 3.3 V line and left of the LED's return line to pin 9, the card is free: the note
    # beside the drawing points here for MiniSplitPi's address.
    _text(
        c,
        MARGIN + 8,
        PAGE2_SCHEMATIC_BOTTOM + 10,
        f"MiniSplitPi's write-up: {MINISPLITPI_URL}",
        max_width=points["PI.9"][0] - _PAGE2_CLEARANCE - MARGIN - 8,
    )


def _page2_joins(net: Net) -> str:
    """List what a net joins, in the guide's words.

    Args:
        net: The net.

    Returns:
        Such as `CN105 pin 1, F1 in`.

    """
    labels: list[str] = []
    for terminal in net.terminals:
        if terminal in _PAGE2_ON_MODULE:
            continue
        label: str = terminal_label(terminal)
        if terminal in _PAGE2_ON_MODULE.values():
            label = label.partition(" (")[0] + " (both pads)"
        labels.append(label)
    return ", ".join(labels)


def _page2_netlist_rows() -> tuple[tuple[TableCell, ...], ...]:
    """Build the netlist table: every net, what it joins and the colour it is drawn in.

    Returns:
        One row per net.

    """
    names: dict[str, str] = _page2_colour_names()
    return tuple((net.name, _page2_joins(net), Swatch(net.colour, names[net.colour])) for net in NETLIST)


def _page2_netlist_card(c: canvas.Canvas) -> None:
    """Draw card 2: the netlist table and the UART settings.

    Args:
        c: ReportLab canvas.

    Raises:
        ValueError: If the table does not fit its card.

    """
    top: float = PAGE2_SCHEMATIC_BOTTOM - 6
    content_top: float = _draw_card(
        c, MARGIN, top, PAGE2_NETLIST_W, PAGE2_TABLES_BOTTOM, "2. Netlist: what each line joins"
    )
    if sum(column.width for column in _PAGE2_NETLIST_COLUMNS) > PAGE2_NETLIST_W - 16:
        raise ValueError("Page 2 card 2: the netlist is wider than its card.")
    table_bottom: float = _draw_table(
        c, MARGIN + 8, content_top - 4, _PAGE2_NETLIST_COLUMNS, _page2_netlist_rows(), bottom=PAGE2_TABLES_BOTTOM + 6
    )
    _draw_paragraph(
        c,
        MARGIN + 8,
        table_bottom - 11,
        PAGE2_NETLIST_W - 16,
        f"The two data lines run at {UART_SETTINGS}, on the Pi's {UART_DEVICE}.",
        bottom=PAGE2_TABLES_BOTTOM + 4,
    )


def _page2_cn105_rows() -> tuple[tuple[TableCell, ...], ...]:
    """Build the CN105 table: pin, signal, what it is and the cable core on it.

    Returns:
        One row per pin.

    """
    return tuple((str(pin.pin), pin.signal, pin.meaning, Swatch(pin.core_hex, pin.core)) for pin in CN105_PINS)


def _page2_pi_rows() -> tuple[tuple[TableCell, ...], ...]:
    """Build the table of the Pi pins used: pin, signal, net and wire colour.

    Returns:
        One row per pin, in pin order.

    """
    return tuple(
        (str(wire.pin), wire.signal, net_of(f"PI.{wire.pin}") or "-", Swatch(wire.colour_hex, wire.colour))
        for wire in sorted(BOARD_LAYOUT.pi_wires, key=lambda item: item.pin)
    )


def _page2_pins_card(c: canvas.Canvas) -> None:
    """Draw card 3: CN105's pins with their cores, and the Pi pins used with their wires.

    Args:
        c: ReportLab canvas.

    Raises:
        ValueError: If a table does not fit its card.

    """
    left: float = MARGIN + PAGE2_NETLIST_W + 6
    width: float = PAGE_W - MARGIN - left
    content_top: float = _draw_card(c, left, PAGE2_SCHEMATIC_BOTTOM - 6, width, PAGE2_TABLES_BOTTOM, "3. The pins")
    for columns in (_PAGE2_CN105_COLUMNS, _PAGE2_PI_COLUMNS):
        if sum(column.width for column in columns) > width - 16:
            raise ValueError("Page 2 card 3: a table is wider than its card.")
    y: float = content_top - 12
    _text(c, left + 8, y, "CN105, the indoor unit's red connector", "Helvetica-Bold", MIN_BODY_SIZE, INK)
    y = _draw_table(c, left + 8, y - 4, _PAGE2_CN105_COLUMNS, _page2_cn105_rows(), bottom=PAGE2_TABLES_BOTTOM + 6)
    wires: int = len(BOARD_LAYOUT.pi_wires)
    _text(c, left + 8, y - 12, f"The Pi pins used: {number_word(wires)} wires", "Helvetica-Bold", MIN_BODY_SIZE, INK)
    _draw_table(c, left + 8, y - 16, _PAGE2_PI_COLUMNS, _page2_pi_rows(), bottom=PAGE2_TABLES_BOTTOM + 6)


def _page2_differences_card(c: canvas.Canvas) -> None:
    """Draw card 4: the complete list of differences from MiniSplitPi.

    Args:
        c: ReportLab canvas.

    """
    top: float = PAGE2_TABLES_BOTTOM - 6
    content_top: float = _draw_card(
        c, MARGIN, top, PAGE_W - 2 * MARGIN, CONTENT_BOTTOM, "4. What differs from MiniSplitPi: the complete list"
    )
    y: float = _draw_steps(
        c,
        MARGIN + 8,
        content_top - 10,
        PAGE_W - 2 * MARGIN - 16,
        DIFFERENCES,
        leading=8.9,
        gap=0.2,
        bottom=CONTENT_BOTTOM + 4,
    )
    _draw_paragraph(
        c,
        MARGIN + 8,
        y - 0.5,
        PAGE_W - 2 * MARGIN - 16,
        f"Software ({page_ref('pi-setup')}): {SOFTWARE_DIFFERENCES}",
        bottom=CONTENT_BOTTOM + 4,
    )


def _draw_page_2(c: canvas.Canvas) -> None:
    """Draw page 2: the circuit drawn like MiniSplitPi's, the netlist, the pins and what differs from MiniSplitPi.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE2_KEY)
    _page2_schematic_card(c)
    _page2_netlist_card(c)
    _page2_pins_card(c)
    _page2_differences_card(c)


PAGE3_KEY: str = "parts"
PAGE3_ROW_A_BOTTOM: float = 366.0
PAGE3_ROW_B_BOTTOM: float = 183.0
PAGE3_PARTS_W: float = 330.0
PAGE3_HEADER_W: float = 330.0
_PAGE3_PARTS_COLUMNS: tuple[Column, ...] = (Column("Part", 70.0), Column("What it is", 178.0), Column("How many", 66.0))
_PAGE3_MODULE_SCALE: float = 6.2
_PAGE3_LED_SCALE: float = 4.2
# The widths of the LED, R1 and plug cards: the LED's card has the most to say, and R1's table needs 162 pt.
_PAGE3_ROW_B_WIDTHS: tuple[float, float, float] = (186.0, 178.0, 172.0)
_PAGE3_RESISTOR_SCALE: float = 7.0
_PAGE3_PLUG_PITCH: float = 2.0
_PAGE3_PLUG_SCALE: float = 6.4
_PAGE3_BAND_CODE: dict[str, str] = {"brown": "1", "black": "0", "red": "x 100", "gold": "5 % tolerance"}
_PAGE3_BAND_COLUMNS: tuple[Column, ...] = (Column("Band", 30.0), Column("Colour", 56.0), Column("Means", 76.0))
_PAGE3_JUMPER_SOURCE: str = "the ELEGOO jumper kit"
_PAGE3_LOOKS: dict[str, tuple[str, ...]] = {
    "BUCK": ("Black or purple (drawn purple); its converter chip is on the component side.",),
}


def _page3_header_fact(module: Module) -> str:
    """Give the one fact of a module that says what header it comes with.

    Args:
        module: The module.

    Returns:
        The fact.

    Raises:
        ValueError: If the module has no such fact, or more than one.

    """
    found: list[str] = [fact for fact in module_facts(module) if "header" in fact]
    if len(found) != 1:
        raise ValueError(f"Page 3: {module.name} has {len(found)} header facts, not one")
    return found[0]


def _page3_parts_card(c: canvas.Canvas) -> None:
    """Draw card 1: every part of one controller with how many it takes.

    Args:
        c: ReportLab canvas.

    Raises:
        ValueError: If the table does not fit its card.

    """
    content_top: float = _draw_card(
        c, MARGIN, CONTENT_TOP, PAGE3_PARTS_W, PAGE3_ROW_A_BOTTOM, "1. The parts of one controller"
    )
    if sum(column.width for column in _PAGE3_PARTS_COLUMNS) > PAGE3_PARTS_W - 16:
        raise ValueError("Page 3 card 1: the table is wider than its card.")
    rows: tuple[tuple[TableCell, ...], ...] = tuple((part.name, part.product, part.quantity) for part in PARTS)
    table_bottom: float = _draw_table(
        c, MARGIN + 8, content_top - 5, _PAGE3_PARTS_COLUMNS, rows, bottom=PAGE3_ROW_A_BOTTOM + 6
    )
    _draw_paragraph(
        c,
        MARGIN + 8,
        table_bottom - 10,
        PAGE3_PARTS_W - 16,
        f"Also the printed base and lid ({page_ref('case-print')}), the WebUI host ({page_ref('commissioning')}) and "
        f"a helper ({page_ref('install')}, {page_ref('commissioning')}); the tools are in card 6. The bill of "
        "materials (docs/bom) lists every part and tool.",
        bottom=PAGE3_ROW_A_BOTTOM + 4,
    )


def _page3_modules_card(c: canvas.Canvas) -> None:
    """Draw card 2: the buck converter and the level converter from above, pads labelled as on the boards.

    Args:
        c: ReportLab canvas.

    Raises:
        ValueError: If the drawings do not fit the card side by side.

    """
    left: float = MARGIN + PAGE3_PARTS_W + 6
    width: float = PAGE_W - MARGIN - left
    content_top: float = _draw_card(c, left, CONTENT_TOP, width, PAGE3_ROW_A_BOTTOM, "2. The two converter boards")
    s: float = _PAGE3_MODULE_SCALE
    modules: tuple[Module, Module] = (BUCK_CONVERTER, LEVEL_CONVERTER)
    gap: float = (width - 16 - sum(module.length * s for module in modules)) / 3
    if gap < 8:
        raise ValueError("Page 3 card 2: the two boards do not fit side by side; lower _PAGE3_MODULE_SCALE.")
    drawing_top: float = content_top - 28
    lowest: float = drawing_top
    x: float = left + 8 + gap
    captions: dict[str, str] = {
        BUCK_CONVERTER.key: "Component side up, pads nearest you.",
        LEVEL_CONVERTER.key: "HV row: the unit's side. LV row: the Pi's side.",
    }
    for module in modules:
        module_w: float = module.length * s
        centre: float = x + module_w / 2
        _text(c, centre, content_top - 11, capitalized(module.name), "Helvetica-Bold", MIN_BODY_SIZE, INK, "centre")
        _text(c, centre, content_top - 20, module.product, "Helvetica", MIN_BODY_SIZE, INK, "centre")
        box: Box = _draw_module(c, centre, drawing_top - module.width * s / 2, s, module)
        caption_w: float = module_w + gap - 4
        y: float = _draw_paragraph(c, centre - caption_w / 2, box[1] - 9, caption_w, captions[module.key])
        lowest = min(lowest, y)
        x += module_w + gap
    y = lowest - 1
    for module in modules:
        header: str = _page3_header_fact(module)
        facts: tuple[str, ...] = (
            *_PAGE3_LOOKS.get(module.key, ()),
            *(fact for fact in module_facts(module) if fact != header),
        )
        _text(c, left + 8, y, f"{capitalized(module.name)}:", "Helvetica-Bold", MIN_BODY_SIZE, INK)
        y = _draw_steps(c, left + 8, y - 9, width - 16, facts, gap=0.4, bottom=PAGE3_ROW_A_BOTTOM + 4, marker="bullet")
        y -= 1.5


def _page3_led_card(c: canvas.Canvas, x: float, top: float, width: float, bottom: float) -> None:
    """Draw card 3: the LED from above with its flat marked as the cathode, the polarity warning and the diode test.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        width: Width.
        bottom: Bottom edge.

    """
    content_top: float = _draw_card(c, x, top, width, bottom, "3. The LED: go by the flat")
    s: float = _PAGE3_LED_SCALE
    rim: float = LED_PART.rim_diameter / 2 * s
    centre: Point = (x + width / 2, content_top - 6 - rim)
    half: float = LED_PART.lead_spacing / 2 * s
    anode: Point = (centre[0] - half, centre[1])
    cathode: Point = (centre[0] + half, centre[1])
    _draw_led(c, anode, cathode, s)
    c.saveState()
    c.setFillColor(colors.HexColor("#e5e7eb"))
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(0.6)
    for point in (anode, cathode):
        c.circle(point[0], point[1], 0.35 * s, stroke=1, fill=1)
    c.restoreState()
    _text(c, centre[0] - rim - 5, centre[1] + 1, "anode (+)", "Helvetica-Bold", LABEL_SIZE, INK, "right")
    _text(c, centre[0] - rim - 5, centre[1] - 8, "round side", "Helvetica", MIN_BODY_SIZE, INK, "right")
    _text(c, centre[0] + rim + 5, centre[1] + 1, "cathode (-)", "Helvetica-Bold", LABEL_SIZE, INK)
    _text(c, centre[0] + rim + 5, centre[1] - 8, "the flat", "Helvetica", MIN_BODY_SIZE, INK)
    note_bottom: float = _draw_note(
        c,
        x + 8,
        centre[1] - rim - 4,
        width - 16,
        "Polarity:",
        f"{LED_FLAT} {LED_LEAD_LENGTH} {LED_LEAD_SOURCE}",
        "warn",
        bottom=bottom + 3,
    )
    low, high = LED_PART.diode_reading
    _draw_paragraph(
        c,
        x + 8,
        note_bottom - 8,
        width - 16,
        f"Confirm with the meter's diode test before soldering: red on the anode, black on the cathode: it glows "
        f"faintly or reads about {low:g} to {high:g} V; reversed, nothing. {LED_NO_READING}",
        leading=9.6,
        bottom=bottom + 3,
    )


def _page3_resistor_card(c: canvas.Canvas, x: float, top: float, width: float, bottom: float) -> None:
    """Draw card 4: R1 with its colour bands, what each band means, and the check with the meter.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        width: Width.
        bottom: Bottom edge.

    Raises:
        ValueError: If a band's colour is not in the colour code.

    """
    content_top: float = _draw_card(c, x, top, width, bottom, f"4. R1, the {RESISTOR_PART.value} resistor")
    s: float = _PAGE3_RESISTOR_SCALE
    span: float = RESISTOR_PART.body_length * s + 28
    y: float = content_top - 14
    _draw_resistor(c, (x + width / 2 - span / 2, y), (x + width / 2 + span / 2, y), s)
    for name, _ in RESISTOR_PART.bands:
        if name not in _PAGE3_BAND_CODE:
            raise ValueError(f"Page 3: no colour code for a {name} band")
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (str(index), Swatch(colour, name), _PAGE3_BAND_CODE[name])
        for index, (name, colour) in enumerate(RESISTOR_PART.bands, 1)
    )
    table_x: float = x + (width - sum(column.width for column in _PAGE3_BAND_COLUMNS)) / 2
    table_bottom: float = _draw_table(c, table_x, y - 14, _PAGE3_BAND_COLUMNS, rows, bottom=bottom + 4)
    digits: list[str] = [_PAGE3_BAND_CODE[name] for name, _ in RESISTOR_PART.bands[:3]]
    check: MeterCheck = meter_check("resistor")
    _draw_paragraph(
        c,
        x + 8,
        table_bottom - 10,
        width - 16,
        f"Read from the end where three bands sit close together: {digits[0]}, {digits[1]}, {digits[2]} = "
        f"{RESISTOR_PART.value}. It goes in either way round; the meter reads about {RESISTOR_PART.value} across it "
        f"(check {check.key}, {page_ref('meter-checks')}).",
        bottom=bottom + 4,
    )


def _page3_plug_card(c: canvas.Canvas, x: float, top: float, width: float, bottom: float) -> None:
    """Draw card 5: the PA plug's five cavities, numbered, each with its core in its colour.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        width: Width.
        bottom: Bottom edge.

    """
    content_top: float = _draw_card(c, x, top, width, bottom, "5. The CN105 plug and its cores")
    pitch: float = _PAGE3_PLUG_PITCH * _PAGE3_PLUG_SCALE
    pins: list[Cn105Pin] = sorted(CN105_PINS, key=lambda item: item.pin)
    housing_w: float = len(pins) * pitch + 8
    housing_h: float = 15.0
    left: float = x + (width - housing_w) / 2
    housing_top: float = content_top - 12
    c.saveState()
    c.setFillColor(colors.HexColor("#f5f5f4"))
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(0.8)
    c.roundRect(left, housing_top - housing_h, housing_w, housing_h, 2, stroke=1, fill=1)
    c.restoreState()
    centres: list[float] = [left + 4 + pitch * (index + 0.5) for index in range(len(pins))]
    for pin, cx in zip(pins, centres, strict=True):
        _text(c, cx, housing_top + 3.0, str(pin.pin), "Helvetica-Bold", MIN_BODY_SIZE, INK, "centre")
        c.saveState()
        c.setFillColor(colors.HexColor(BOARD_FILL))
        c.rect(cx - 0.3 * pitch, housing_top - housing_h + 3.0, 0.6 * pitch, housing_h - 6, stroke=0, fill=1)
        c.restoreState()
        _draw_route(c, ((cx, housing_top - housing_h + 3.0), (cx, housing_top - housing_h - 9)), pin.core_hex, 2.0)
        c.saveState()
        c.translate(cx + 2.4, housing_top - housing_h - 11)
        c.rotate(90)
        _text(c, 0, 0, pin.core, "Helvetica-Bold", LABEL_SIZE, INK, "right")
        c.restoreState()
    _text(c, left - 5, housing_top - housing_h / 2 - 2.6, "cavity", "Helvetica", MIN_BODY_SIZE, MUTED, "right")
    longest: float = max(pdfmetrics.stringWidth(pin.core, "Helvetica-Bold", LABEL_SIZE) for pin in pins)
    text_top: float = housing_top - housing_h - 11 - longest - 8
    _draw_paragraph(
        c,
        x + 8,
        text_top,
        width - 16,
        f"Cavity n takes the core of CN105 pin n; all {number_word(len(pins))} are used. The drawing does not show "
        "which end of the real housing is cavity 1: mark it against the 1 printed beside CN105 before seating a "
        f"contact ({page_ref('cable-measure')}, {page_ref('cable')}). "
        f"Plugged in, the {pins[0].core} core must enter on the side of that 1 ({page_ref('install')}). "
        f"{shared_colours_text()}",
        leading=9.5,
        bottom=bottom + 3,
    )


def _page3_tools_card(c: canvas.Canvas, bottom: float) -> None:
    """Draw card 6: the tools and supplies the build needs, besides the parts of card 1.

    Args:
        c: ReportLab canvas.
        bottom: Bottom edge of the card.

    """
    top: float = PAGE3_ROW_B_BOTTOM - 6
    content_top: float = _draw_card(c, MARGIN, top, PAGE3_HEADER_W, bottom, "6. Tools and supplies")
    *always, only_if = tools()
    _draw_paragraph(
        c,
        MARGIN + 8,
        content_top - 10,
        PAGE3_HEADER_W - 12,
        "; ".join(always) + ". " + only_if + ".",
        leading=9.4,
        bottom=bottom + 3,
    )


def _page3_wires_card(c: canvas.Canvas, bottom: float) -> None:
    """Draw card 7: the seven wires to the Pi, each cut from one end of a female-to-female jumper, in its colour.

    Args:
        c: ReportLab canvas.
        bottom: Bottom edge of the card.

    """
    left: float = MARGIN + PAGE3_HEADER_W + 6
    width: float = PAGE_W - MARGIN - left
    wires: list[PiWire] = sorted(BOARD_LAYOUT.pi_wires, key=lambda item: item.pin)
    count: str = number_word(len(wires))
    content_top: float = _draw_card(c, left, PAGE3_ROW_B_BOTTOM - 6, width, bottom, f"7. The {count} wires to the Pi")
    y: float = _draw_paragraph(
        c,
        left + 8,
        content_top - 10,
        width - 16,
        f"Jumpers from {_PAGE3_JUMPER_SOURCE}, cut to length ({page_ref('wire-prep')}); the female end goes on the Pi.",
        leading=9.4,
        bottom=bottom + 3,
    )
    row_h: float = 9.2
    housing_w: float = 8.0
    wire_w: float = 22.0
    per_column: int = (len(wires) + 1) // 2
    column_w: float = (width - 16) / 2
    for index, wire in enumerate(wires):
        row_y: float = y + 0.5 - (index % per_column) * row_h
        x0: float = left + 8 + (index // per_column) * column_w
        c.saveState()
        c.setFillColor(colors.HexColor(BOARD_FILL))
        c.roundRect(x0, row_y - 2.6, housing_w, 5.2, 1, stroke=0, fill=1)
        c.restoreState()
        _draw_route(c, ((x0 + housing_w, row_y), (x0 + housing_w + wire_w, row_y)), wire.colour_hex, 2.4)
        c.saveState()
        c.setStrokeColor(colors.HexColor("#9ca3af"))
        c.setLineWidth(1.2)
        c.line(x0 + housing_w + wire_w + 1, row_y, x0 + housing_w + wire_w + 5, row_y)
        c.restoreState()
        text_x: float = x0 + housing_w + wire_w + 8
        label_w: float = _text(c, text_x, row_y - 2.6, f"Pi pin {wire.pin}:", "Helvetica-Bold", MIN_BODY_SIZE, INK)
        _text(c, text_x + label_w + 2.5, row_y - 2.6, wire.colour, "Helvetica", MIN_BODY_SIZE, INK)
    cable_only: list[str] = [pin.core for pin in CN105_PINS if pin.core not in {wire.colour for wire in wires}]
    listed: str = ", ".join(cable_only[:-1]) + f" or {cable_only[-1]}" if len(cable_only) > 1 else cable_only[0]
    supply: Cn105Pin = cn105_pin(core_for_net("VIN").pin)
    _draw_paragraph(
        c,
        left + 8,
        y + 0.5 - per_column * row_h - 1.5,
        width - 16,
        f"No wire to the Pi is {listed}: those are the cable's colours, and its {supply.core} core carries "
        f"{supply.signal.lstrip('+')}.",
        leading=9.6,
        bottom=bottom + 3,
    )


def _draw_page_3(c: canvas.Canvas) -> None:
    """Draw page 3 (Step 1): sort the parts of one controller and tell look-alike faces and colours apart.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE3_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 2:",
        "Parts sorted. Choose F1 only after the load test. Identify LV, the LED's flat cathode and all seven wires.",
    )
    _page3_parts_card(c)
    _page3_modules_card(c)
    top: float = PAGE3_ROW_A_BOTTOM - 6
    left: float = MARGIN
    widths: tuple[float, ...] = _PAGE3_ROW_B_WIDTHS
    if abs(sum(widths) + 6 * (len(widths) - 1) - (PAGE_W - 2 * MARGIN)) > 0.01:
        raise ValueError("Page 3: the LED, R1 and plug cards must fill the row")
    for width, card in zip(widths, (_page3_led_card, _page3_resistor_card, _page3_plug_card), strict=True):
        card(c, left, top, width, PAGE3_ROW_B_BOTTOM)
        left += width + 6
    _page3_tools_card(c, bottom)
    _page3_wires_card(c, bottom)


PAGE4_KEY: str = "pi-setup"


def pi_draw_check() -> str:
    """Say what the USB power meter's reading means on CN105, and which check decides.

    Returns:
        The sentences, their page reference written when the page is drawn.

    """
    return (
        "With the power meter in the supply, note its highest current in boot and setup: on CN105 the Pi takes about "
        "that times 5 V, plus a quarter for the buck. Mitsubishi's CN105 accessories draw at most 2 W (0.3 A here). "
        "This estimate gives neither the CN105 current limit nor a fuse rating."
    )


PAGE4_POWER_SOCKET: str = "PWR IN"
PAGE4_SERIAL_CHECK: str = f"ls -l {UART_DEVICE}"
PAGE4_SERIAL_TARGET: str = "ttyAMA0"
PAGE4_LINK_DOWN: str = "No valid 0x7A handshake reply"
PAGE4_PORT_FAULT: str = "Cannot open CN105 UART"
PAGE4_IMAGER: tuple[tuple[str, str], ...] = (
    ("Device", PI_BOARD.model),
    ("Operating system", "Raspberry Pi OS (other) > Raspberry Pi OS Lite (64-bit)"),
    ("Storage", "your microSD card"),
    ("Hostname", "a name for this unit, such as ac-living-room"),
    ("Localisation", "your capital city; it also sets the Wi-Fi country"),
    ("User", f"{PI_USER}, with a password; keep the password for sudo"),
    ("Wi-Fi", "your network's name and password"),
    ("Remote access", "Enable SSH; Use public key authentication; paste your ~/.ssh/id_ed25519.pub"),
)
PAGE4_IMAGER_BEFORE_CUSTOMISATION: int = 3
PAGE4_SCRIPT_STEPS: tuple[str, ...] = (
    "Hardware UART on: enable_uart=1 and dtoverlay=disable-bt in config.txt.",
    "Serial console removed from cmdline.txt.",
    f"One CPU core: {ONE_CORE_SETTING} in cmdline.txt, so the Pi draws about what a Zero W does.",
    "Audio, camera and display detection off: dtparam=audio=off, camera_auto_detect=0, display_auto_detect=0.",
    "Installs python3-serial, python3-gpiozero and rsync.",
    f"The {PI_USER} account joins the dialout and gpio groups and may restart the agent without a password.",
    "The agent goes into /opt/ac-control/rpi_agent; ac-rpi-agent and ac-wifi-watchdog start at boot.",
    "Setup complete: it asks for one reboot.",
)
PAGE4_LEFT_W: float = 250.0


def _page4_command(command_item: Command, before: str = "", after: str = "") -> tuple[Page1Block, ...]:
    """Lay out one command: where to type it, the command, and what it should do.

    Args:
        command_item: The command from the model.
        before: Words before what it should do.
        after: Sentences after it.

    Returns:
        The blocks.

    """
    return (
        Page1Text(f"{capitalized(command_item.where)}:", "Helvetica-Bold"),
        Page1Code(command_item.text),
        Page1Text(f"{capitalized(before + command_item.expect)}. {after}".strip()),
    )


def _page4_before_blocks() -> tuple[Page1Block, ...]:
    """Write what the reader needs before starting Step 2, the header first.

    Returns:
        The blocks.

    """
    return (
        Page1List(
            (
                f"A {PI_BOARD.model} with its {PI_HEADER} pin header fitted. A Pi sold without a header needs one "
                f"soldered first: a {PI_HEADER}, 2.54 mm male header in its {PI_HEADER_PINS} holes, the plastic base "
                "and the pins on the top (the side with the processor), each pin soldered from underneath. Look for "
                "bridges between neighbouring pins.",
                "A microSD card.",
                "A computer with a card reader, Raspberry Pi Imager, make, rsync and ssh, an SSH key "
                f"(~/.ssh/id_ed25519.pub) and the ac-control folder, a copy of {REPOSITORY_URL}.",
                "A USB power supply and a micro-USB cable, for this page only, and a USB power meter between them "
                "if you have one (card 5).",
                f"The name and password of your {WIFI_BAND} Wi-Fi network: the Pi has no other band.",
            )
        ),
    )


def _page4_imager_blocks(width: float) -> tuple[Page1Block, ...]:
    """Write the Raspberry Pi Imager settings.

    Args:
        width: The card's width.

    Returns:
        The blocks.

    """
    inner: float = width - 2 * PAGE1_CARD_PAD
    columns: tuple[Column, ...] = (Column("Setting", 70.0), Column("Choose", inner - 70.0))
    before: tuple[tuple[str, str], ...] = PAGE4_IMAGER[:PAGE4_IMAGER_BEFORE_CUSTOMISATION]
    after: tuple[tuple[str, str], ...] = PAGE4_IMAGER[PAGE4_IMAGER_BEFORE_CUSTOMISATION:]
    return (
        Page1Text("With the card in your computer, in Raspberry Pi Imager choose:"),
        Page1Table(columns, before),
        Page1Text("Then, in the Customisation step:"),
        Page1Table(columns, after),
    )


def _page4_boot_blocks() -> tuple[Page1Block, ...]:
    """Write the first boot on USB power and what `<pi>` stands for.

    Returns:
        The blocks.

    """
    return (
        Page1Text(
            f"Write the card and put it in the Pi. Plug the USB supply into the micro-USB socket marked "
            f"{PAGE4_POWER_SOCKET}. Nothing goes on the header. The first boot can take several minutes; the Pi joins "
            "your Wi-Fi by itself, with no screen or keyboard."
        ),
        Page1Text(
            "In the commands on this page, <pi> is the Pi's name on your network: the hostname with .local, such as "
            "ac-living-room.local, or with .lan if your router registers names so, or its IP address."
        ),
    )


def _page4_script_blocks(width: float) -> tuple[Page1Block, ...]:
    """Write the setup script: the command, what each of its steps changes, the one-core warning and the reboot.

    Args:
        width: The card's width.

    Returns:
        The blocks.

    """
    inner: float = width - 2 * PAGE1_CARD_PAD
    columns: tuple[Column, ...] = (Column("Step", 34.0), Column("What it changes on the Pi", inner - 34.0))
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (f"[{number}/{BOOTSTRAP_STEPS}]", text) for number, text in enumerate(PAGE4_SCRIPT_STEPS, 1)
    )
    return (
        *_page4_command(
            command("bootstrap"),
            "It copies the agent to the Pi; then ",
            "The script runs with sudo: type the Pi's password when asked.",
        ),
        Page1Table(columns, rows),
        Page1Note(
            f"Do not set {ALL_CORES_OPT_OUT}.",
            "That setting makes the script skip the one-core limit, which must stay on: this Pi runs from the "
            "indoor unit.",
            "warn",
        ),
        *_page4_command(command("reboot")),
    )


def _page4_check_blocks() -> tuple[Page1Block, ...]:
    """Write the checks after the reboot: one core, the UART, and the agent's health reply.

    Returns:
        The blocks.

    """
    cores: Command = command("cores")
    health: Command = command("health")
    return (
        Page1Text(f"Give the Pi a minute. Log in with ssh {PI_USER}@<pi>, then type:", "Helvetica-Bold"),
        Page1Code(cores.text),
        Page1Text(f"It {cores.expect}: Linux runs on one core."),
        Page1Code(PAGE4_SERIAL_CHECK),
        Page1Text(f"It points to {PAGE4_SERIAL_TARGET}: the hardware UART is set up."),
        Page1Text(f"{capitalized(health.where)} (type exit to leave the Pi):", "Helvetica-Bold"),
        Page1Code(health.text),
        Page1Text(
            f'The reply shows {health.expect}. "connected": false is right here, as no indoor unit is attached; '
            f'"link_error" begins "{PAGE4_LINK_DOWN}", not "{PAGE4_PORT_FAULT}". If a check fails, run the '
            "script again, reboot and check again."
        ),
    )


def _page4_off_blocks() -> tuple[Page1Block, ...]:
    """Write the power-off, the end of USB power, and the hostname note.

    Returns:
        The blocks.

    """
    return (
        Page1Text(pi_draw_check()),
        *_page4_command(command("poweroff")),
        Page1Text(
            "Leave the card in. Record hostname and peak current in the "
            f"log ({page_ref('troubleshooting')}); units.yaml needs the hostname ({page_ref('commissioning')})."
        ),
    )


def _draw_page_4(c: canvas.Canvas) -> None:
    """Draw page 4 (Step 2): set the bare Pi up on the desk on USB power, check it, power it off and unplug USB.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE4_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 3:",
        "nproc = 1, /dev/serial0 -> ttyAMA0, /api/health mock_mode false, green light stopped and USB unplugged.",
    )
    width: float = PAGE_W - 2 * MARGIN
    note_bottom: float = _draw_note(
        c,
        MARGIN,
        CONTENT_TOP,
        width,
        "USB power is for this page only.",
        f"Never combine USB, bench or CN105 power. Safety rule 2 ({page_ref('overview')}): {SAFETY_RULES[1]}",
        "stop",
    )
    top: float = note_bottom - 3.5
    right_x: float = MARGIN + PAGE4_LEFT_W + PAGE1_GAP
    right_w: float = PAGE_W - MARGIN - right_x
    left: list[tuple[str, tuple[Page1Block, ...]]] = [
        ("Before you start", _page4_before_blocks()),
        ("1. Flash the card with Raspberry Pi Imager", _page4_imager_blocks(PAGE4_LEFT_W)),
        ("2. Boot it on USB power", _page4_boot_blocks()),
    ]
    right: list[tuple[str, tuple[Page1Block, ...]]] = [
        ("3. Run the setup script", _page4_script_blocks(right_w)),
        ("4. Check it on the desk", _page4_check_blocks()),
    ]
    lowest: float = top
    for x, column_w, cards in ((MARGIN, PAGE4_LEFT_W, left), (right_x, right_w, right)):
        y: float = top
        for title, blocks in cards:
            y = _page1_block_card(c, x, y, column_w, title, blocks, bottom) - 3.5
        lowest = min(lowest, y)
    _page1_block_card(c, MARGIN, lowest, width, "5. Power it off and unplug USB", _page4_off_blocks(), bottom)


PAGE5_KEY: str = "board"
PAGE6_ROW_BOTTOM: float = 382.0
PAGE6_CHECK_W: float = 240.0
PAGE6_CHECK_VIEW: BoardView = BoardView(x=MARGIN + 110.0, y=618.0, scale=mm, underside=False)
PAGE6_TOP_VIEW: BoardView = BoardView(x=MARGIN + 178.0, y=208.0, scale=2.2 * mm, underside=False)
PAGE6_TABLE_COLUMNS: tuple[Column, ...] = (Column("Hole", 46.0), Column("What goes in it", 166.0), Column("Net", 74.0))


def _page6_strip_check(layout: BoardLayout) -> str:
    """Write the meter check of the bare board's strips, using holes of the build.

    Args:
        layout: The board layout.

    Returns:
        One hole against another on its strip (beeps), across the centre gap and on the next row (both silent).

    """
    ground: str = wire_for_net("GND", layout).hole
    buck_ground: str = hole_of("BUCK.GND", layout)
    row: int = split_hole(buck_ground)[1]
    across: str = f"{BOARD_COLUMNS[5]}{row}"
    supply: str = wire_for_net("5V_PI", layout).hole
    return (
        f"Then the meter, on continuity: {ground} to {buck_ground} beeps (one strip, {BOARD_COLUMNS[0]} to "
        f"{BOARD_COLUMNS[4]} of row {row}); {buck_ground} to {across} stays silent (nothing joins "
        f"{BOARD_COLUMNS[0]}-{BOARD_COLUMNS[4]} to {BOARD_COLUMNS[5]}-{BOARD_COLUMNS[-1]}); {ground} to {supply} "
        "stays silent (the next row). If not, this board is not joined like the drawing: do not use it."
    )


def _page6_check_card(c: canvas.Canvas) -> None:
    """Draw card 1 of Step 3: the bare board at actual size, how to check it before printing, and the strip check.

    Args:
        c: ReportLab canvas.

    Raises:
        ValueError: If the drawing or the text does not fit the card.

    """
    left, top, bottom = MARGIN, CONTENT_TOP, PAGE6_ROW_BOTTOM
    content_top: float = _draw_card(c, left, top, PAGE6_CHECK_W, bottom, "1. Check the bare board (actual size)")
    extent: Box = _draw_board_actual_size(c, PAGE6_CHECK_VIEW, left + PAGE6_CHECK_W - 6)
    if extent[3] > content_top - 3 or extent[0] < left + 4 or extent[2] > left + PAGE6_CHECK_W - 4:
        raise ValueError("Board page card 1: the actual-size drawing does not fit its card; move PAGE6_CHECK_VIEW.")
    text_x: float = left + 10
    width: float = PAGE6_CHECK_W - 20
    y: float = _draw_paragraph(
        c,
        text_x,
        extent[1] - 11,
        width,
        'Print this page at 100 % (not "fit to page") and lay a bare ElectroCookie mini on the drawing, printed '
        "side up: every hole should line up. These are ElectroCookie's drawing values; no board has been measured "
        f"for this guide. If a hole is out by more than about {BOARD_TOLERANCE:g} mm, measure it before printing "
        f"the case ({page_ref('case-print')}).",
        bottom=bottom + 6,
    )
    caption_y: float = _draw_scale_bar(c, text_x, y - 3)
    y = _draw_paragraph(c, text_x, caption_y - 12, width, _page6_strip_check(BOARD_LAYOUT), bottom=bottom + 5)
    screw_rows: str = join_words([str(row) for row in (1, MINI_BOARD.rows)])
    _draw_paragraph(
        c,
        text_x,
        y - 3,
        width,
        f"The board's two M2.5 screws go through the {MINI_BOARD.center_hole_diameter:g} mm holes beside rows "
        f"{screw_rows}. Rows {join_words([str(row) for row in EMPTY_ROWS])} carry nothing; a dash for a net in card 2 "
        "means the pin only holds its module.",
        bottom=bottom + 4,
    )


def _page6_table_rows(layout: BoardLayout) -> tuple[tuple[TableCell, ...], ...]:
    """Build the hole table: the modules' pins, R1, the LED, the link, the Pi wires and the cable cores.

    Args:
        layout: The board layout.

    Returns:
        One row per part or wire, `(holes, what goes in it, nets)`.

    """
    rows: list[tuple[TableCell, ...]] = []

    def nets(terminals: list[str]) -> str:
        """Name the nets of several terminals, a dash for an unconnected one.

        Args:
            terminals: Terminal names.

        Returns:
            The nets, comma separated.

        """
        return ", ".join(net_of(terminal) or "-" for terminal in terminals)

    llc: ModulePlacement = layout.level_converter
    for prefix in ("LV", "HV"):
        pads: list[tuple[str, str]] = [
            (key, hole) for key, hole in llc.holes if key.startswith(prefix) or key == f"GND_{prefix}"
        ]
        labels: list[str] = [next(pad.label for pad in llc.module.pads if pad.key == key) for key, _ in pads]
        holes: tuple[str, ...] = tuple(hole for _, hole in pads)
        rows.append(
            (
                hole_range(holes),
                f"{llc.module.name} {', '.join(labels)}",
                nets([f"{llc.module.key}.{key}" for key, _ in pads]),
            )
        )
    buck: ModulePlacement = layout.buck
    buck_holes: tuple[str, ...] = tuple(hole for _, hole in buck.holes)
    body_rows: list[int] = sorted(split_hole(hole)[1] for hole in buck_holes)
    rows.append(
        (
            hole_range(buck_holes),
            f"buck {', '.join(pad.label for pad in buck.module.pads)}; its body lies over rows {body_rows[0]} to "
            f"{body_rows[-1]}, towards column {BOARD_COLUMNS[-1]}",
            nets([f"{buck.module.key}.{key}" for key, _ in buck.holes]),
        )
    )
    rows.append(
        (
            join_words(list(layout.resistor)),
            f"R1, {RESISTOR_PART.value}, lying flat along column {split_hole(layout.resistor[0])[0]} "
            "(either way round)",
            nets(["R1.a", "R1.b"]),
        )
    )
    rows.append((layout.led_anode, "LED anode (the round side of the rim)", nets(["LED.A"])))
    rows.append((layout.led_cathode, "LED cathode (the flat side of the rim)", nets(["LED.K"])))
    rows.append((join_words(list(layout.link)), "insulated link", "GND"))
    for wire in layout.pi_wires:
        rows.append(
            (wire.hole, Swatch(wire.colour_hex, f"wire to Pi pin {wire.pin}, {wire.signal}"), nets([f"PI.{wire.pin}"]))
        )
    for core in sorted(layout.cores, key=lambda item: item.pin):
        pin: Cn105Pin = cn105_pin(core.pin)
        rows.append(
            (core.hole, Swatch(pin.core_hex, f"cable core {pin.core}: CN105 pin {pin.pin} ({pin.signal})"), pin.net)
        )
    return tuple(rows)


def _page6_table_card(c: canvas.Canvas) -> None:
    """Draw card 2: every used hole and what goes in it.

    Args:
        c: ReportLab canvas.

    Raises:
        ValueError: If the table does not fit the card.

    """
    left: float = MARGIN + PAGE6_CHECK_W + 6
    width: float = PAGE_W - MARGIN - left
    content_top: float = _draw_card(c, left, CONTENT_TOP, width, PAGE6_ROW_BOTTOM, "2. Every hole that is used")
    columns: tuple[Column, ...] = PAGE6_TABLE_COLUMNS
    if sum(column.width for column in columns) > width - 16:
        raise ValueError("Board page card 2: the table is wider than its card.")
    table_bottom: float = _draw_table(
        c, left + 8, content_top - 5, columns, _page6_table_rows(BOARD_LAYOUT), bottom=PAGE6_ROW_BOTTOM + 6
    )
    joints: int = len(solder_joints(BOARD_LAYOUT))
    _draw_paragraph(
        c,
        left + 8,
        table_bottom - 10,
        width - 16,
        f"{capitalized(number_word(joints))} holes are soldered under the board, and "
        f"{number_word(top_pad_count(BOARD_LAYOUT))} pads on top of the two modules.",
        bottom=PAGE6_ROW_BOTTOM + 4,
    )


def _page6_legend(layout: BoardLayout) -> tuple[tuple[str, str], ...]:
    """Write the legend of the enlarged view.

    Args:
        layout: The board layout.

    Returns:
        `(kind, text)` pairs; the kind picks the legend's symbol.

    """
    lv: str = split_hole(dict(layout.level_converter.holes)["LV1"])[0]
    hv: str = split_hole(dict(layout.level_converter.holes)["HV1"])[0]
    buck_holes: tuple[str, ...] = tuple(hole for _, hole in layout.buck.holes)
    flat_row: int = MINI_BOARD.rows if split_hole(layout.led_cathode)[1] > split_hole(layout.led_anode)[1] else 1
    empty: str = join_words([str(row) for row in EMPTY_ROWS])
    return (
        ("pill", f"A used hole and its name. Holes under a part stay empty; rows {empty} carry nothing."),
        ("llc", f"Level converter: LV row in column {lv}, nearest the Pi; HV row in column {hv}."),
        ("buck", f"Buck converter: pins in {hole_range(buck_holes)}, body towards column {BOARD_COLUMNS[-1]}."),
        (
            "led",
            f"LED: the flat of the rim (cathode) in {layout.led_cathode}, towards row {flat_row}. Go by the flat, "
            "not the lead length.",
        ),
        ("disc", f"Wire to the Pi: the disc gives the Pi pin. Cut lengths on {page_ref('wire-prep')}."),
        ("core", f"Cable cores in their colours, from the jacket end at the row-{MINI_BOARD.rows} end."),
    )


def _page6_draw_legend_symbol(c: canvas.Canvas, kind: str, x: float, y: float) -> None:
    """Draw one legend symbol, centred on a point.

    Args:
        c: ReportLab canvas.
        kind: `pill`, `llc`, `buck`, `led`, `disc` or `core`.
        x: Centre x.
        y: Centre y.

    Raises:
        ValueError: If the kind is unknown.

    """
    if kind == "pill":
        example: PiWire = wire_for_net("PI_TX")
        _draw_pill(c, x, y, example.hole, example.colour_hex)
    elif kind in ("llc", "buck"):
        module: Module = LEVEL_CONVERTER if kind == "llc" else BUCK_CONVERTER
        c.saveState()
        c.setFillColor(colors.HexColor(module.colour))
        c.setFillAlpha(0.8)
        c.roundRect(x - 7, y - 5, 14, 10, 2, stroke=0, fill=1)
        c.restoreState()
    elif kind == "led":
        _draw_led(c, (x - 2.0, y), (x + 2.0, y), 2.1, 0.55)
    elif kind == "disc":
        wire: PiWire = wire_for_net("PI_TX")
        _draw_disc(c, x, y, 6.2, str(wire.pin), wire.colour_hex)
    elif kind == "core":
        for index, pin in enumerate(CN105_PINS):
            _draw_route(c, ((x - 7, y + 4 - index * 2), (x + 7, y + 4 - index * 2)), pin.core_hex, 1.0)
    else:
        raise ValueError(f"Unknown legend symbol {kind!r}")


def _page6_layout_card(c: canvas.Canvas, bottom: float) -> None:
    """Draw card 3: the board enlarged, component side up, every part in its holes and every used hole named.

    Args:
        c: ReportLab canvas.
        bottom: Bottom edge of the card.

    Raises:
        ValueError: If the drawing leaves its card, runs into the legend, or two of its labels overlap.

    """
    top: float = PAGE6_ROW_BOTTOM - 6
    view: BoardView = PAGE6_TOP_VIEW
    title: str = f"3. Where everything goes: component side up, drawn {round(view.scale / mm, 2):g}x actual size"
    content_top: float = _draw_card(c, MARGIN, top, PAGE_W - 2 * MARGIN, bottom, title)
    extent, labels = _draw_board_top(c, view, BOARD_LAYOUT)
    _require_apart(labels, "Board page enlarged view")
    if extent[3] > content_top - 3 or extent[1] < bottom + 3 or extent[0] < MARGIN + 4:
        raise ValueError(f"Board page card 3: the drawing {extent} leaves its card; move PAGE6_TOP_VIEW.")
    legend_x: float = extent[2] + 12
    legend_w: float = PAGE_W - MARGIN - 8 - legend_x
    y: float = _draw_paragraph(
        c,
        legend_x,
        content_top - 13,
        legend_w,
        f"Row 1 at the left, row {MINI_BOARD.rows} at the right, column {BOARD_COLUMNS[0]} at the bottom (the Pi "
        "side). Yellow row numbers hold parts.",
        font="Helvetica-Bold",
    )
    symbol_w: float = 18.0
    for kind, text in _page6_legend(BOARD_LAYOUT):
        y -= 4.5
        _page6_draw_legend_symbol(c, kind, legend_x + symbol_w / 2 - 2, y + 2.6)
        y = _draw_paragraph(c, legend_x + symbol_w + 2, y, legend_w - symbol_w - 2, text, bottom=bottom + 4)


def _draw_page_5(c: canvas.Canvas) -> None:
    """Draw page 5 (Step 3): check the bare board at actual size BEFORE printing the case, and map every hole.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE5_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 4:",
        f"100 % print: the 50 mm bar measures 50 mm, bare board holes line up within {BOARD_TOLERANCE:g} mm, and strip "
        "checks passed.",
    )
    _page6_check_card(c)
    _page6_table_card(c)
    _page6_layout_card(c, bottom)


PAGE6_CASE_KEY: str = "case-print"
PAGE5_PROJECT: str = "enclosure/output/case/ac_control_case.3mf"
PAGE5_STLS: tuple[str, str] = ("case_base.stl", "case_lid.stl")
PAGE5_PRESETS: str = (
    "a Bambu Lab H2C with a 0.4 mm nozzle, the 0.20 mm High Quality process, Generic PETG and the Textured PEI Plate: "
    "2 walls, 15 % grid infill, no supports"
)
PAGE5_PLAN_W: float = 306.0
PAGE5_PLAN_INSET: float = 10.0


class Page5Holes(NamedTuple):
    """One group of tapped pilot holes and the screws they take.

    Attributes:
        name: What the plan's legend calls the post.
        plural: The posts in a sentence, such as `Pi posts`.
        screw: The screws, from `CASE_SCREWS`.
        where: Where the holes are, in words.
        post: The post or boss they are printed in.
        pilot_depth: Depth of each pilot below its post's top, in mm.
        diameter: The post's diameter in mm, for the legend.
        colour: The post's colour in the plan.

    """

    name: str
    plural: str
    screw: Screw
    where: str
    post: str
    pilot_depth: float
    diameter: float
    colour: str


def _page5_screw(word: str) -> Screw:
    """Find the screws that hold one thing.

    Args:
        word: A word of what they hold, such as `lid`.

    Returns:
        The one entry of `CASE_SCREWS` whose `holds` names it.

    Raises:
        ValueError: If not exactly one entry names it.

    """
    found: list[Screw] = [screw for screw in CASE_SCREWS if word in screw.holds.split()]
    if len(found) != 1:
        raise ValueError(f"CASE_SCREWS has {len(found)} entries that hold the {word}")
    return found[0]


PAGE5_HOLES: tuple[Page5Holes, ...] = (
    Page5Holes(
        "Lid screw boss",
        "lid screw bosses",
        _page5_screw("lid"),
        "in the corners",
        f"{CASE.lid_boss_diameter:g} mm bosses up to the rim",
        7.5,
        CASE.lid_boss_diameter,
        LID_BOSS_FILL,
    ),
    Page5Holes(
        "Pi post",
        "Pi posts",
        _page5_screw("Pi"),
        "under the Pi's holes",
        f"{CASE.pi_post_diameter:g} mm posts, {round(CASE.pi_post_top - CASE.floor, 2):g} mm tall",
        5.4,
        CASE.pi_post_diameter,
        PI_POST_FILL,
    ),
    Page5Holes(
        "Board post",
        "board posts",
        _page5_screw("board"),
        f"under the board's {MINI_BOARD.center_hole_diameter:g} mm holes, beside rows 1 and {MINI_BOARD.rows}",
        f"{MINI_BOARD.post_diameter:g} mm posts, {round(CASE.board_post_top - CASE.floor, 2):g} mm tall",
        5.4,
        MINI_BOARD.post_diameter,
        BOARD_POST_FILL,
    ),
)


def _page5_plan_centre() -> Point:
    """Place the actual-size plan in card 1, under its title.

    Returns:
        The page point of the case's centre.

    """
    return (
        MARGIN + PAGE5_PLAN_INSET + CASE.length / 2 * mm,
        CONTENT_TOP - CARD_TITLE_H - PAGE5_PLAN_INSET - CASE.width / 2 * mm,
    )


def _page5_legend(c: canvas.Canvas, x: float, top: float, width: float) -> float:
    """Draw the plan's legend: the three kinds of tapped post and the rests, each at actual size, in two columns.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        width: Width.

    Returns:
        The legend's bottom edge.

    """
    rest_count: int = len(_mounting_holes()[1])
    entries: list[tuple[str, str, float, str, bool]] = [
        (
            holes.name,
            f"{capitalized(number_word(holes.screw.count))}, {holes.where}; tap M2.5.",
            holes.diameter,
            holes.colour,
            True,
        )
        for holes in PAGE5_HOLES
    ]
    entries.append(
        (
            "Board rest",
            f"{capitalized(number_word(rest_count))}, as tall as the board posts, under the board's corner holes; no "
            "hole, no screw.",
            MINI_BOARD.post_diameter,
            REST_FILL,
            False,
        )
    )
    column_w: float = (width - 8) / 2
    symbol_w: float = CASE.lid_boss_diameter * mm + 4
    leading: float = round(BODY_SIZE * 1.25, 2)
    bottom: float = top
    for index, (name, text, diameter, colour, pilot) in enumerate(entries):
        cell_x: float = x + (index % 2) * (column_w + 8)
        cell_top: float = top - (index // 2) * 35.0
        _draw_post(c, (cell_x + symbol_w / 2, cell_top - symbol_w / 2), diameter, mm, pilot, colour)
        text_x: float = cell_x + symbol_w + 4
        baseline: float = cell_top - 0.78 * BODY_SIZE
        _text(c, text_x, baseline, name, "Helvetica-Bold", BODY_SIZE, INK)
        end: float = _draw_paragraph(
            c, text_x, baseline - leading, x + width - text_x if index % 2 else column_w - symbol_w - 4, text
        )
        bottom = min(bottom, end + leading - 0.22 * BODY_SIZE, cell_top - symbol_w)
    return bottom


def _page5_plan_card(c: canvas.Canvas) -> float:
    """Draw card 1: the base from above at actual size, its scale check, its legend and how to lay a Pi and board on it.

    Args:
        c: ReportLab canvas.

    Returns:
        The card's bottom edge.

    Raises:
        ValueError: If the plan leaves its card.

    """
    cx, cy = _page5_plan_centre()
    left: float = MARGIN
    text_x: float = left + PAGE5_PLAN_INSET
    width: float = PAGE5_PLAN_W - 2 * PAGE5_PLAN_INSET
    lay: str = (
        f"Lay your Pi on the plan, header towards the board, pin 1 over the outlined corner; then the bare board, "
        f"row 1 at the left, column {BOARD_COLUMNS[0]} towards the Pi."
    )
    plan_bottom: float = cy - CASE.width / 2 * mm
    bar_y: float = plan_bottom - 10
    legend_top: float = bar_y - 23
    legend_h: float = 2 * 35.0
    lay_h: float = _paragraph_height(lay, width)
    card_bottom: float = legend_top - legend_h - 4 - lay_h - PAGE5_PLAN_INSET + 4
    _draw_card(c, left, CONTENT_TOP, PAGE5_PLAN_W, card_bottom, "1. The base from above, at actual size")
    extent: Box = _draw_case_plan(c, cx, cy, mm)
    if extent[2] > left + PAGE5_PLAN_W - 4 or extent[0] < left + 4:
        raise ValueError(f"Case page card 1: the plan {extent} leaves its card.")
    _draw_scale_bar(c, text_x, bar_y)
    legend_bottom: float = _page5_legend(c, text_x, legend_top, width)
    _draw_paragraph(c, text_x, legend_bottom - 5 - 0.78 * BODY_SIZE, width, lay, bottom=card_bottom + 4)
    return card_bottom


def _page5_check_note() -> Page1Note:
    """Confirm Step 3's board check before printing the case.

    Returns:
        The note.

    """
    return Page1Note(
        "Board checked in Step 3:",
        f"Your bare mini matched the 100 % drawing on {page_ref('board')}. If any hole was out by more than "
        f"{BOARD_TOLERANCE:g} mm, first rebuild the case to your measurements (enclosure/README.md).",
        "info",
    )


def _page5_print_blocks(width: float) -> tuple[Page1Block, ...]:
    """Write card 2: which file to open, its settings, the slicer's estimates and the openings.

    Args:
        width: The card's width.

    Returns:
        The blocks.

    """
    inner: float = width - 2 * PAGE1_CARD_PAD
    columns: tuple[Column, ...] = (
        Column("Slice", inner - 128.0),
        Column("Filament", 44.0),
        Column("Length", 38.0),
        Column("Time", 46.0),
    )
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (item.what, f"{item.grams:.2f} g", f"{item.metres:.2f} m", item.time) for item in CASE_SLICES
    )
    base, lid = PAGE5_STLS
    check: PrintCheck = H2C_CHECK
    return (
        Page1Text("Open in Bambu Studio, as a project:", "Helvetica-Bold"),
        Page1Code(PAGE5_PROJECT),
        Page1Text(
            f"Both parts on one plate, set up for {PAGE5_PRESETS}. Check the printer, nozzle, filament and plate "
            "against yours, use Slice plate and look at the first layer in the preview before you print."
        ),
        Page1Table(columns, rows),
        Page1Text(
            f"These are {CASE_SLICER}'s total estimates, the printer's own start and end included; it reports no "
            f"supports and no warnings. With another slicer, print {base} floor down and {lid} outer face down, "
            f"from the same folder, with supports off: the only slopes are the tie groove's {check.overhang:g} degree "
            "ones under the floor, and support there would block the tie."
        ),
        Page1Text(
            f"Checked for the H2C: both parts fit its build volume. As they lie on the plate, no face is flatter than "
            f"{check.overhang:g} degrees but the {check.bridge:g} mm top of the tie groove under the floor, a short "
            f"bridge; the thinnest wall is {check.wall:g} mm and the smallest gap {check.gap:g} mm, against a "
            f"{check.line:g} mm line. With automatic supports switched on, Bambu Studio adds none. That is geometry "
            "and the slicer's word: the case has not been printed yet."
        ),
        Page1Text(
            "The walls have one opening, the cable slot. There is no USB opening and no button hole: the indoor unit "
            f"powers the Pi. The lid is closed but for one {CASE.led_opening:g} mm opening "
            f"straight above the LED, {number_word(len(CASE.vent_xs))} vents over the Pi and "
            f"{number_word(_page5_screw('lid').count)} screw holes."
        ),
    )


def _page5_tap_blocks(width: float) -> tuple[Page1Block, ...]:
    """Write card 3: tapping the ten pilot holes, and the screws they take.

    Args:
        width: The card's width.

    Returns:
        The blocks.

    """
    inner: float = width - 2 * PAGE1_CARD_PAD
    columns: tuple[Column, ...] = (
        Column("Holes", 34.0),
        Column("Where", 150.0),
        Column("Printed in", 140.0),
        Column("Pilot depth", 54.0),
        Column("Screws", 66.0),
        Column("They hold", inner - 444.0),
    )
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (
            str(holes.screw.count),
            holes.where,
            holes.post,
            f"{holes.pilot_depth:g} mm",
            holes.screw.size,
            holes.screw.holds,
        )
        for holes in PAGE5_HOLES
    )
    sizes: dict[str, int] = {}
    for screw in CASE_SCREWS:
        sizes[screw.size] = sizes.get(screw.size, 0) + screw.count
    shopping: str = join_words([f"{number_word(count)} {size}" for size, count in sizes.items()])
    return (
        Page1Text(
            f"All {number_word(TAPPED_HOLES)} screw holes are printed {CASE.pilot_diameter:g} mm pilots, and none goes "
            "through the bottom. In the empty base, before anything is fitted, cut an M2.5 thread in each one with a "
            "tap in a tap wrench, straight down to its depth (mark the depth on the tap with a strip of tape), and "
            "blow the chips out."
        ),
        Page1Table(columns, rows),
        Page1Text(
            f"So you need {shopping} screws. Start each one by hand and stop when it is snug: the thread is plastic. "
            f"The screws go in on {page_ref('assembly')}; the lid's go in last of all, on {page_ref('commissioning')}."
        ),
    )


def _page5_check_list() -> Page1List:
    """Write card 4: what to measure on the print, and how the lid sits on the base.

    Returns:
        The list.

    """
    lid_holes: Page5Holes = PAGE5_HOLES[0]
    return Page1List(
        (
            f"Peel off any brim. With calipers, the base is {CASE.length:g} x {CASE.width:g} mm outside and "
            f"{CASE.tray_height:g} mm tall, and the lid is {CASE.lid:g} mm thick. Stand the base on this page, printed "
            f"at 100 %: its outline covers the plan. The cable slot is {CASE.cable_slot_width:g} mm wide and open at "
            f"the top, for the finished cable ({page_ref('assembly')}).",
            f"Push a {CABLE_TIE_WIDTH:g} mm cable tie down one floor slot, along the groove underneath and up the "
            "other slot, then pull it out. Cut away any PETG strings there, in the vents and in the lid's opening. "
            "Check with the calipers' depth rod that each pilot is open to its depth (card 4).",
            f"Lay the lid on the base the way it will go, {LID_OUTER_FACE} (its textured face): vents over the Pi's "
            "place, the "
            f"{CASE.led_opening:g} mm opening over the board near the cable slot, the "
            f"{number_word(lid_holes.screw.count)} {2 * CASE.screw_clearance_radius:g} mm holes over the "
            f"{lid_holes.plural}. It takes no tapping. Keep it and its screws aside: it goes on last "
            f"({page_ref('commissioning')}).",
        )
    )


def _draw_page_6(c: canvas.Canvas) -> None:
    """Draw page 6 (Step 4): print the case, check it at actual size, and tap all ten M2.5 pilot holes.

    Args:
        c: ReportLab canvas.

    Raises:
        ValueError: If the tapped holes on the page are not the case's.

    """
    _draw_page_frame(c, PAGE6_CASE_KEY)
    if sorted(holes.screw for holes in PAGE5_HOLES) != sorted(CASE_SCREWS):
        raise ValueError("Case page must list every entry of CASE_SCREWS once")
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 5:",
        "Base and lid are printed and checked, all ten M2.5 blind holes are tapped and blown clean, and Pi and board "
        "fit flat.",
    )
    plan_bottom: float = _page5_plan_card(c)
    right_x: float = MARGIN + PAGE5_PLAN_W + PAGE1_GAP
    right_w: float = PAGE_W - MARGIN - right_x
    note: Page1Note = _page5_check_note()
    note_bottom: float = _page1_draw_block(c, right_x, CONTENT_TOP, right_w, note, bottom)
    print_bottom: float = _page1_block_card(
        c, right_x, note_bottom - 4.5, right_w, "2. Print it", _page5_print_blocks(right_w), bottom
    )
    width: float = PAGE_W - 2 * MARGIN
    # The print is checked before the pilots are tapped: card 3 sees that each pilot is open to its depth.
    check_bottom: float = _page1_block_card(
        c,
        MARGIN,
        min(plan_bottom, print_bottom) - 4.5,
        width,
        "3. Check the print and the lid",
        (_page5_check_list(),),
        bottom,
    )
    _page1_block_card(
        c,
        MARGIN,
        check_bottom - 4.5,
        width,
        f"4. Tap the {number_word(TAPPED_HOLES)} holes; the screws",
        _page5_tap_blocks(width),
        bottom,
    )


PAGE7_PREP_KEY: str = "wire-prep"
PAGE7_WIRE_COLUMNS: tuple[Column, ...] = (
    Column("Pi pin", 36.0),
    Column("Signal", 82.0),
    Column("Hole", 34.0),
    Column("Colour", 64.0),
    Column("Cut to", 48.0),
)


def _page7_wire_rows(layout: BoardLayout) -> tuple[tuple[TableCell, ...], ...]:
    """Build the cut list of the Pi wires, in soldering order.

    Args:
        layout: The board layout.

    Returns:
        One row per wire: pin, signal, hole, colour, cut length.

    """
    return tuple(
        (str(wire.pin), wire.signal, wire.hole, Swatch(wire.colour_hex, wire.colour), f"{wire.cut_length:g} mm")
        for wire in layout.pi_wires
    )


def _page7_prep_diagram(c: canvas.Canvas, left: float, top: float, width: float, bottom: float) -> None:
    """Draw Card 2 of Step 5: enlarged diagrams of the B6-B10 ground link and how to measure a female jumper.

    Args:
        c: ReportLab canvas.
        left: Card left x.
        top: Card top y.
        width: Card width.
        bottom: Card bottom y.

    """
    content_top: float = _draw_card(c, left, top, width, bottom, "2. How to measure the link and each jumper")
    x0: float = left + 12
    _text(
        c, x0, content_top - 14, "A. Ground link (B6 to B10, 10.16 mm hole spacing)", "Helvetica-Bold", BODY_SIZE, INK
    )
    link_y: float = content_top - 42
    # Drawn to scale: the insulation and the two bare ends of the cut link, in proportion.
    link_scale: float = 10.4
    ins_w: float = LINK_INSULATION * link_scale
    tinned_w: float = LINK_BARE_END * link_scale
    ins_left: float = x0 - 4 + tinned_w
    c.saveState()
    c.setStrokeColor(colors.HexColor("#9ca3af"))
    c.setLineWidth(2.2)
    c.line(ins_left - tinned_w, link_y, ins_left + ins_w + tinned_w, link_y)
    c.setFillColor(colors.HexColor(LINK_COLOUR))
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(0.7)
    c.roundRect(ins_left, link_y - 3.5, ins_w, 7.0, 2.0, stroke=1, fill=1)
    c.restoreState()
    _draw_dimension(
        c,
        (ins_left, link_y + 4),
        (ins_left + ins_w, link_y + 4),
        link_y + 15,
        f"about {LINK_INSULATION:g} mm insulation",
    )
    end_label: str = f"about {LINK_BARE_END:g} mm, tinned"
    _text(c, ins_left - tinned_w / 2, link_y - 12, end_label, "Helvetica", MIN_BODY_SIZE, MUTED, "centre")
    _text(c, ins_left + ins_w + tinned_w / 2, link_y - 12, end_label, "Helvetica", MIN_BODY_SIZE, MUTED, "centre")

    jumper_title_y: float = link_y - 32
    _text(
        c,
        x0,
        jumper_title_y,
        "B. Female-to-female jumper (measure with housing included)",
        "Helvetica-Bold",
        BODY_SIZE,
        INK,
    )
    jy: float = jumper_title_y - 30
    housing_w: float = 48.0
    wire_w: float = 156.0
    strip_w: float = 24.0
    c.saveState()
    c.setFillColor(colors.HexColor(BOARD_FILL))
    c.roundRect(x0 + 4, jy - 5.5, housing_w, 11.0, 1.5, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(PAD_FILL))
    c.rect(x0 + 6, jy - 1.8, 7.0, 3.6, stroke=0, fill=1)
    c.restoreState()
    _draw_route(c, ((x0 + 4 + housing_w, jy), (x0 + 4 + housing_w + wire_w, jy)), "#2563eb", 3.4)
    c.saveState()
    c.setStrokeColor(colors.HexColor("#9ca3af"))
    c.setLineWidth(2.2)
    c.line(x0 + 4 + housing_w + wire_w, jy, x0 + 4 + housing_w + wire_w + strip_w, jy)
    c.restoreState()
    _draw_dimension(
        c,
        (x0 + 4, jy + 6),
        (x0 + 4 + housing_w + wire_w + strip_w, jy + 6),
        jy + 17,
        "Cut to the length in Card 3 (open end to cut tip)",
    )
    _text(c, x0 + 4 + housing_w / 2, jy - 15, "plugs onto Pi pin", "Helvetica", MIN_BODY_SIZE, MUTED, "centre")
    _text(
        c,
        x0 + 4 + housing_w + wire_w + strip_w / 2,
        jy - 15,
        f"strip {CABLE.core_strip:g} mm, tin",
        "Helvetica",
        MIN_BODY_SIZE,
        MUTED,
        "centre",
    )
    _draw_paragraph(
        c,
        x0,
        jy - 31,
        width - 24,
        "Measure from the open tip of one black female housing, housing included; discard the rest of the jumper.",
        bottom=bottom + 4,
    )


def _draw_page_7(c: canvas.Canvas) -> None:
    """Draw page 7 (Step 5): cut, strip and tin the B6-B10 ground link and the seven jumper wires to the Pi.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE7_PREP_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 6:",
        "You have one tinned link (about 9 mm insulation) and seven tinned female jumpers matching Card 3's colours "
        "and lengths; none is red, yellow or white.",
    )
    left_w: float = 262.0
    right_x: float = MARGIN + left_w + 6.0
    right_w: float = PAGE_W - MARGIN - right_x

    content_top: float = _draw_card(c, MARGIN, CONTENT_TOP, left_w, bottom, "1. Cut, strip and tin before soldering")
    x: float = MARGIN + 8
    tw: float = left_w - 16
    wire_colours: set[str] = {wire.colour for wire in BOARD_LAYOUT.pi_wires}
    cable_only: list[str] = [pin.core for pin in CN105_PINS if pin.core not in wire_colours]
    not_used: str = ", ".join(cable_only[:-1]) + f" or {cable_only[-1]}"
    y: float = _draw_note(
        c,
        x,
        content_top - 6,
        tw,
        "You need:",
        f"About {LINK_OFFCUT:g} mm of {LINK_WIRE}, and "
        f"{number_word(len(BOARD_LAYOUT.pi_wires))} female-to-female jumpers from {_PAGE3_JUMPER_SOURCE}. Tools: "
        f"flush cutters, {CABLE.awg} AWG stripper, steel rule, soldering iron (330 to 370 °C), stand, rosin-core "
        "solder, magnifier, eye protection and fume extraction.",
        "info",
        bottom=bottom + 6,
    )
    steps: tuple[str, ...] = (
        "Leave all power leads disconnected. Put on eye protection and start fume extraction. Set the iron in its "
        "stand. When hot, clean the tip and coat it with a little solder.",
        f"Make the ground link ({BOARD_LAYOUT.link[0]} to {BOARD_LAYOUT.link[1]}): cut about {LINK_OFFCUT:g} mm of "
        f"wire, strip both ends so about {LINK_INSULATION:g} mm of insulation remains in the middle (drawing A). "
        "Twist each bundle of strands together. Replace a wire if the stripper cuts any strands.",
        "Tin both bare ends in turn. Support the insulated wire and heat the copper from below. Touch solder to the "
        "strands above the tip. As soon as it flows along the strands, remove the solder, then the iron. Hold the "
        "wire still until cool.",
        f"Pick the {number_word(len(BOARD_LAYOUT.pi_wires))} jumpers in Card 3's exact colours: "
        f"{join_words([wire.colour for wire in BOARD_LAYOUT.pi_wires])}. Put any {not_used} jumpers back in the kit.",
        f"Check the housing length. If longer than {JUMPER_HOUSING:g} mm, add twice the difference to Card 3's cut "
        "length to cover the taller housing and the extra rise. "
        "Measure from the open end of one housing (drawing B) and cut. That female end goes on the Pi; discard "
        "the rest of the jumper.",
        f"Strip the cut end {CABLE.core_strip:g} mm, twist the strands tight and tin it lightly with solder so no "
        "strand splays when pushed into the board. Keep heat away from the female housing.",
        "Under a magnifier, check that the insulation is intact and each tinned end is slim enough to slip through "
        "its hole without force. If solder forms a ball or the insulation has shrunk back, remake that wire.",
    )
    y = _draw_steps(c, x, y - 13, tw, steps, gap=5.0, bottom=bottom + 6)
    _draw_note(
        c,
        x,
        y - 8,
        tw,
        "Keep cable colours apart:",
        f"Never use {not_used} for a Pi wire: those belong to the CN105 cable, whose red core carries +12 V one row "
        f"from the Pi's 5 V wire. {shared_colours_text()}",
        "warn",
        bottom=bottom + 4,
    )

    diag_bottom: float = 490.0
    _page7_prep_diagram(c, right_x, CONTENT_TOP, right_w, diag_bottom)
    table_top: float = diag_bottom - 6.0
    t_content: float = _draw_card(c, right_x, table_top, right_w, bottom, "3. Cut list: the seven wires to the Pi")
    tx: float = right_x + 8
    ty: float = _draw_paragraph(
        c,
        tx,
        t_content - 12,
        right_w - 16,
        f"{capitalized(number_word(len(BOARD_LAYOUT.pi_wires)))} female-to-female jumpers, none {not_used} "
        "(the cable's colours). Listed in Step 7's soldering order:",
        bottom=bottom + 6,
    )
    table_end: float = _draw_table(c, tx, ty - 4, PAGE7_WIRE_COLUMNS, _page7_wire_rows(BOARD_LAYOUT), bottom=bottom + 6)
    _draw_paragraph(
        c,
        tx,
        table_end - 12,
        right_w - 16,
        f"Each cut includes a {JUMPER_HOUSING:g} mm housing and a {CABLE.core_strip:g} mm bare end, leaving at "
        f"least {WIRE_MARGIN:g} mm of calculated slack. Set the seven tinned wires aside in order. Step 7 "
        f"({page_ref('solder-wires')}) solders these seven wires.",
        bottom=bottom + 4,
    )


PAGE8_SOLDER_KEY: str = "soldering"
PAGE7_LEFT_W: float = 268.0
PAGE7_UNDER_BOTTOM: float = 438.0
PAGE7_UNDER_VIEW: BoardView = BoardView(x=MARGIN + PAGE7_LEFT_W + 6.0 + 137.0, y=540.0, scale=1.65 * mm, underside=True)
PAGE7_SECTION_SCALE: float = 3.6
PAGE7_BRIDGE_TITLE: str = "+12 V between the Pi's 5 V and the buck's En."


PAGE7_TAIL: float = 4.2
_PAGE7_SPACER: float = 2.5
_PAGE7_PIN: float = 0.64
_PAGE7_MODULE_PCB: float = 1.6


def _page7_lead(step: SolderStep, layout: BoardLayout) -> str:
    """Write a step's bold lead-in: its title and the joints it makes underneath, as the underside view numbers them.

    Args:
        step: The step.
        layout: The board layout.

    Returns:
        Such as `Buck converter, joints 5 to 8:`.

    """
    numbers: list[int] = [joint.number for joint in solder_joints(layout) if joint.step == step.number]
    if len(numbers) == 1:
        return f"{step.title}, joint {numbers[0]}:"
    span: str = f"{numbers[0]} and {numbers[1]}" if len(numbers) == 2 else f"{numbers[0]} to {numbers[-1]}"
    return f"{step.title}, joints {span}:"


def _page7_lead_paragraph(
    c: canvas.Canvas, x: float, y: float, width: float, lead: str, text: str, bottom: float
) -> float:
    """Draw a paragraph that starts with a bold lead-in on its first line, and link its page references.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        y: Baseline of the first line.
        width: Line width.
        lead: The bold lead-in.
        text: The text after it.
        bottom: Lowest page y the descenders of the last line may reach.

    Returns:
        The baseline below the last line.

    Raises:
        ValueError: If the paragraph runs below `bottom`.

    """
    size: float = BODY_SIZE
    step: float = round(size * 1.25, 2)
    lead_w: float = _text(c, x, y, lead, "Helvetica-Bold", size, INK, max_width=width) + pdfmetrics.stringWidth(
        " ", "Helvetica", size
    )
    lines: tuple[str, ...] = _wrap_words(text, "Helvetica", size, width, first_width=width - lead_w)
    if y - (len(lines) - 1) * step - 0.22 * size < bottom:
        raise ValueError(f"Soldering step {lead!r} runs below its card")
    for index, line in enumerate(lines):
        line_x: float = x + lead_w if index == 0 else x
        _text(c, line_x, y, line, "Helvetica", size, INK)
        _link_page_refs(c, line, line_x, y, "Helvetica", size)
        y -= step
    return y


def _page7_bridge_text(layout: BoardLayout) -> str:
    """Write the red box: the +12 V row between the Pi's 5 V row and the buck's En row, and what checks them.

    Args:
        layout: The board layout.

    Returns:
        The box's text after its title.

    """
    vin, pi_5v = core_for_net("VIN", layout).hole, wire_for_net("5V_PI", layout).hole
    buck_vin, buck_5v, enable = hole_of("BUCK.Vin", layout), hole_of("BUCK.5V", layout), hole_of("BUCK.En", layout)
    rows: dict[str, int] = {name: split_hole(hole)[1] for name, hole in (("12v", vin), ("5v", pi_5v), ("en", enable))}
    buck_step: SolderStep = next(
        step for step in SOLDER_STEPS if set(step.holes) == {hole for _, hole in layout.buck.holes}
    )
    checks: tuple[MeterCheck, MeterCheck] = (meter_check("12v-to-5v"), meter_check("12v-to-en"))
    return (
        f"Row {rows['12v']} {BOARD_COLUMNS[0]}-{BOARD_COLUMNS[4]} ({buck_vin}, {vin}) carries the unit's +12 V, "
        f"between the Pi's 5 V (row {rows['5v']}: {buck_5v}, {pi_5v}) and the buck's En (row {rows['en']}: "
        f"{enable}); on top of the buck, Vin sits between 5V and En. A bridge to row {rows['5v']} puts 12 V on the "
        f"Pi and destroys it; one to row {rows['en']}, or Vin to En on top, destroys the buck and can short the "
        f"unit's 12 V supply. Keep these joints small (part {buck_step.number} here and {page_ref('solder-cores')}); "
        f"{checks[0].key} and {checks[1].key} ({page_ref('meter-checks')}) check them."
    )


def _page7_section(
    c: canvas.Canvas, x: float, y: float, scale: float, placement: ModulePlacement, row: int
) -> tuple[float, float]:
    """Draw a module on its header, cut across the board through one row: column A at the left, J at the right.

    Args:
        c: ReportLab canvas.
        x: Page x of the board's column-A edge.
        y: Page y of the board's underside.
        scale: Points per millimetre.
        placement: The module and its pad holes.
        row: The row the cut goes through; it must hold some of the module's pins.

    Returns:
        The page x of the cut pin nearest column A and of the one nearest column J.

    Raises:
        ValueError: If no pin of the module is in that row.

    """
    half: float = MINI_BOARD.width / 2
    board_top_mm: float = MINI_BOARD.thickness
    module: Module = placement.module
    pads: dict[str, Pad] = {pad.key: pad for pad in module.pads}
    cut: list[tuple[Pad, str]] = [(pads[key], hole) for key, hole in placement.holes if split_hole(hole)[1] == row]
    if not cut:
        raise ValueError(f"No pin of the {module.name} is in row {row}")

    def at(across: float, height: float) -> Point:
        """Map board mm across the board and mm above its underside to the page.

        Args:
            across: Board mm from the centre line, column A negative.
            height: Millimetres above the board's underside.

        Returns:
            Page coordinates.

        """
        return x + (across + half) * scale, y + height * scale

    spacer_top: float = board_top_mm + _PAGE7_SPACER
    pcb_top: float = spacer_top + _PAGE7_MODULE_PCB
    tip: float = board_top_mm + module.height
    outline: Box = module_outline(placement)
    c.saveState()
    c.setFillColor(colors.HexColor(BOARD_FILL))
    c.rect(*at(-half, 0.0), MINI_BOARD.width * scale, board_top_mm * scale, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(module.colour))
    c.rect(*at(outline[1], spacer_top), (outline[3] - outline[1]) * scale, _PAGE7_MODULE_PCB * scale, stroke=0, fill=1)
    for _, hole in cut:
        across: float = hole_mm(hole)[1]
        c.setFillColor(colors.HexColor("#111827"))
        c.rect(*at(across - MINI_BOARD.pitch / 2, board_top_mm), MINI_BOARD.pitch * scale, _PAGE7_SPACER * scale, 0, 1)
        c.setFillColor(colors.HexColor("#9ca3af"))
        for base, rise in ((pcb_top, 0.8), (0.0, -0.9)):
            fillet = c.beginPath()
            fillet.moveTo(*at(across - 0.9, base))
            fillet.lineTo(*at(across + 0.9, base))
            fillet.lineTo(*at(across + _PAGE7_PIN / 2, base + rise))
            fillet.lineTo(*at(across - _PAGE7_PIN / 2, base + rise))
            fillet.close()
            c.drawPath(fillet, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#e5c158"))
        c.setStrokeColor(colors.HexColor("#78350f"))
        c.setLineWidth(0.4)
        c.rect(*at(across - _PAGE7_PIN / 2, -PAGE7_TAIL), _PAGE7_PIN * scale, (tip + PAGE7_TAIL) * scale, 1, 1)
    c.restoreState()
    for pad, hole in cut:
        px, _ = at(hole_mm(hole)[1], 0.0)
        _text(c, px, at(0.0, tip)[1] + 3.0, pad.label, "Helvetica-Bold", LABEL_SIZE, INK, "centre")
        _text(c, px, at(0.0, -PAGE7_TAIL)[1] - 8.5, split_hole(hole)[0], "Helvetica-Bold", LABEL_SIZE, MUTED, "centre")
    end_y: float = at(0.0, board_top_mm)[1] + 2.5
    _text(c, x, end_y, f"column {BOARD_COLUMNS[0]}", "Helvetica-Bold", LABEL_SIZE, MUTED)
    _text(c, at(half, 0.0)[0], end_y, f"column {BOARD_COLUMNS[-1]}", "Helvetica-Bold", LABEL_SIZE, MUTED, "right")
    pins: list[float] = [at(hole_mm(hole)[1], 0.0)[0] for _, hole in cut]
    return min(pins), max(pins)


def _page7_callout(c: canvas.Canvas, label_x: float, label_y: float, target: Point, text: str) -> Box:
    """Write a short label and draw a thin leader from it to the feature it names.

    Args:
        c: ReportLab canvas.
        label_x: Left end of the label.
        label_y: Its baseline.
        target: Page point of the feature.
        text: The label.

    Returns:
        The label's box.

    """
    width: float = _text(c, label_x, label_y, text, "Helvetica-Bold", LABEL_SIZE, INK)
    c.saveState()
    c.setStrokeColor(colors.HexColor("#64748b"))
    c.setLineWidth(0.5)
    c.line(label_x - 2, label_y + 2.2, *target)
    c.restoreState()
    return label_x, label_y - 1.6, label_x + width, label_y + LABEL_SIZE


# The LED's side view: drawn at this scale, with a 1 mm rim and the 5 mm body of a 5 mm LED under its round tip; the
# board and the lid are shown this far either side of the LED's centre. The LED's own beam is drawn in this colour, as
# wide as its viewing angle, from the middle of its tip to this far past the lid's outer face.
PAGE7_LED_SCALE: float = 3.0 * mm
_PAGE7_LED_RIM: float = 1.0
_PAGE7_LED_BODY: float = 5.0
_PAGE7_LED_REACH: float = 6.0
PAGE8_BEAM_FILL: str = "#fecaca"
_PAGE8_BEAM_PAST: float = 0.6
# Room left of the drawing for the value of the rim's height, in pt.
_PAGE8_SIDE_LEFT: float = 33.0


def _page8_short_dimension(c: canvas.Canvas, line_x: float, low: float, high: float, label: str) -> Box:
    """Draw a vertical dimension too short to hold its arrowheads: they point in from outside, the value to the left.

    Args:
        c: ReportLab canvas.
        line_x: Page x of the dimension line.
        low: Page y of the lower feature.
        high: Page y of the upper feature.
        label: The value.

    Returns:
        The value's box.

    """
    c.saveState()
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setFillColor(colors.HexColor("#334155"))
    c.setLineWidth(0.45)
    for tip, out in ((low, -1.0), (high, 1.0)):
        c.line(line_x, tip, line_x, tip + out * 7.0)
        head = c.beginPath()
        head.moveTo(line_x, tip)
        head.lineTo(line_x - 1.4, tip + out * 4.0)
        head.lineTo(line_x + 1.4, tip + out * 4.0)
        head.close()
        c.drawPath(head, stroke=0, fill=1)
    c.restoreState()
    label_y: float = (low + high) / 2 - 2.6
    width: float = _text(c, line_x - 3.0, label_y, label, "Helvetica-Bold", MIN_BODY_SIZE, "#334155", "right")
    return line_x - 3.0 - width, label_y - 1.6, line_x - 3.0, label_y + MIN_BODY_SIZE


def _page7_led_side_view(c: canvas.Canvas, x: float, top: float, width: float) -> float:
    """Draw the LED from the side as it is soldered, low on the board, the lid as it sits later, and the LED's beam.

    Seen from column A: the anode's leg (row 15) is on the left and the cathode's (row 16, the flat) on the right. The
    beam is as wide as the LED's viewing angle, from the middle of its tip: it leaves through the opening clear of the
    lid.

    Args:
        c: ReportLab canvas.
        x: Left edge of the drawing's area.
        top: Top edge of the drawing's area.
        width: Width of the drawing's area.

    Returns:
        The lowest page y the drawing and its labels reach.

    Raises:
        ValueError: If the drawing or its labels run out of their area, two labels meet, or the beam meets the lid.

    """
    s: float = PAGE7_LED_SCALE
    reach: float = _PAGE7_LED_REACH
    rim_r: float = LED_PART.rim_diameter / 2
    body_r: float = _PAGE7_LED_BODY / 2
    half_lead: float = LED_PART.lead_spacing / 2
    rim: float = LED_RIM_ABOVE_BOARD
    tip: float = rim + LED_PART.height
    lid_low: float = CASE.tray_height - board_top()
    lid_high: float = lid_low + CASE.lid
    half_open: float = CASE.led_opening / 2
    board: float = MINI_BOARD.thickness
    spread: float = math.tan(math.radians(LED_PART.viewing_angle / 2))
    beam_top: float = lid_high + _PAGE8_BEAM_PAST
    if spread * (lid_high - tip) >= half_open:
        raise ValueError("Step 6: the LED's beam meets the lid in its side view.")
    ox: float = x + _PAGE8_SIDE_LEFT + reach * s
    oy: float = top - 22.0 - lid_high * s

    def at(along: float, up: float) -> Point:
        """Map mm along the rows from the LED's centre, and mm above the board's top, to the page.

        Args:
            along: Millimetres, row 1's side negative.
            up: Millimetres above the board's top.

        Returns:
            Page coordinates.

        """
        return ox + along * s, oy + up * s

    def box(x0: float, z0: float, x1: float, z1: float, fill: str, stroke: str | None = None) -> None:
        """Fill a rectangle given in mm.

        Args:
            x0: Left, mm.
            z0: Bottom, mm.
            x1: Right, mm.
            z1: Top, mm.
            fill: Fill colour.
            stroke: Outline colour, or None for none.

        """
        low: Point = at(x0, z0)
        c.saveState()
        c.setFillColor(colors.HexColor(fill))
        if stroke:
            c.setStrokeColor(colors.HexColor(stroke))
            c.setLineWidth(0.5)
        c.rect(low[0], low[1], (x1 - x0) * s, (z1 - z0) * s, stroke=1 if stroke else 0, fill=1)
        c.restoreState()

    # The beam first, so that the LED and the lid are drawn over it.
    beam = c.beginPath()
    beam.moveTo(*at(0.0, tip))
    beam.lineTo(*at(-spread * (beam_top - tip), beam_top))
    beam.lineTo(*at(spread * (beam_top - tip), beam_top))
    beam.close()
    c.saveState()
    c.setFillColor(colors.HexColor(PAGE8_BEAM_FILL))
    c.drawPath(beam, stroke=0, fill=1)
    c.restoreState()
    box(-reach, -board, reach, 0.0, BOARD_FILL)
    for side in (-1.0, 1.0):
        box(side * half_lead - 0.25, -board - 1.0, side * half_lead + 0.25, rim, "#9ca3af")
        box(side * half_lead - 0.7, -board - 0.4, side * half_lead + 0.7, -board, "#9ca3af")
    # The rim, cut short on the cathode's side where its flat is, then the body and its round tip.
    box(-rim_r, rim, rim_r - 0.5, rim + _PAGE7_LED_RIM, LED_COLOUR)
    box(-body_r, rim + _PAGE7_LED_RIM, body_r, tip - body_r, LED_COLOUR)
    dome_low: Point = at(-body_r, tip - 2 * body_r)
    dome_high: Point = at(body_r, tip)
    dome = c.beginPath()
    dome.moveTo(*at(body_r, tip - body_r))
    dome.arcTo(dome_low[0], dome_low[1], dome_high[0], dome_high[1], 0, 180)
    dome.close()
    c.saveState()
    c.setFillColor(colors.HexColor(LED_COLOUR))
    c.drawPath(dome, stroke=0, fill=1)
    c.restoreState()
    for side in (-1.0, 1.0):
        near, far = sorted((side * half_open, side * reach))
        box(near, lid_low, far, lid_high, LID_BOSS_FILL, "#334155")
    labels: list[tuple[str, Box]] = []
    # The rim's height: an extension line from the rim's underside, and the board's top edge, to a line left of both.
    line_x: float = at(-reach - 1.0, 0.0)[0]
    c.saveState()
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setLineWidth(0.45)
    for start, up in ((-rim_r, rim), (-reach, 0.0)):
        c.line(at(start, up)[0] - 1.5, at(0.0, up)[1], line_x - 2.5, at(0.0, up)[1])
    c.restoreState()
    rim_label: str = f"{rim:g} mm"
    labels.append((rim_label, _page8_short_dimension(c, line_x, at(0.0, 0.0)[1], at(0.0, rim)[1], rim_label)))
    # The tip's distance under the lid, on the same line: from the top of the tip and the lid's underside.
    _draw_dimension(c, at(0.0, tip), at(-reach, lid_low), line_x, f"{led_tip_gap():.1f} mm", vertical=True)
    _draw_dimension(
        c,
        at(-half_open, lid_high),
        at(half_open, lid_high),
        at(0.0, lid_high)[1] + 11.0,
        f"{CASE.led_opening:g} mm opening",
        label_outside=True,
    )
    label_x: float = at(reach, 0.0)[0] + 10.0
    beam_up: float = lid_low - 3.0
    callouts: tuple[tuple[str, Point, float], ...] = (
        ("the lid, screwed on last", at(reach - 1.0, (lid_low + lid_high) / 2), (lid_low + lid_high) / 2 - 0.5),
        (
            f"its brightest {LED_PART.viewing_angle:g} degrees",
            at(spread * (beam_up - tip), beam_up),
            beam_up - 0.5,
        ),
        (f"tip: about {led_tip_gap():.1f} mm under the lid", at(0.8, tip - 0.3), tip - 0.6),
    )
    for text, target, up in callouts:
        labels.append((text, _page7_callout(c, label_x, at(0.0, up)[1], target, text)))
    # The beam's label goes on to a second line, under the first, with no leader of its own.
    beam_box: Box = labels[-2][1]
    second_y: float = beam_box[1] + 1.6 - LABEL_SIZE - 2.0
    second: str = "pass through the opening"
    second_w: float = _text(c, label_x, second_y, second, "Helvetica-Bold", LABEL_SIZE, INK)
    labels.append((second, (label_x, second_y - 1.6, label_x + second_w, second_y + LABEL_SIZE)))
    under: float = at(0.0, -board - 1.0)[1] - LABEL_SIZE - 3.0
    anode_x: float = at(-half_lead, 0.0)[0] - 2.0
    cathode_x: float = at(half_lead, 0.0)[0] + 2.0
    for text, edge, align in (
        (f"anode, {BOARD_LAYOUT.led_anode}", anode_x, "right"),
        (f"cathode, {BOARD_LAYOUT.led_cathode}: the flat", cathode_x, "left"),
    ):
        label_w: float = _text(c, edge, under, text, "Helvetica-Bold", LABEL_SIZE, INK, align)
        left: float = edge - label_w if align == "right" else edge
        labels.append((text, (left, under - 1.6, left + label_w, under + LABEL_SIZE)))
    if max(item[1][2] for item in labels) > x + width or min(item[1][0] for item in labels) < x:
        raise ValueError("Step 6: the LED's side view is wider than its card.")
    _require_apart(labels, "Step 6 LED side view labels")
    return under - 3.0


def _draw_page_8(c: canvas.Canvas) -> None:
    """Draw page 8 (Step 6): solder the five components onto the interface board (joints 1 to 22).

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE8_SOLDER_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 7:",
        "All 16 module pads on top and joints 1 to 22 underneath are soldered; link, R1 and LED leads are trimmed; "
        "LED flat faces row 17; E11, E12 and E13 have no bridge.",
    )
    layout: BoardLayout = BOARD_LAYOUT
    left, width = MARGIN, PAGE7_LEFT_W
    content_top: float = _draw_card(c, left, CONTENT_TOP, width, bottom, "1. Solder the five parts (joints 1 to 22)")
    x: float = left + 8
    text_w: float = width - 16
    y: float = _draw_paragraph(
        c,
        x,
        content_top - 12,
        text_w,
        "Parts sit on the printed side. You need the checked bare "
        f"board ({page_ref('board')}), the tinned link ({page_ref('wire-prep')}), R1, the buck converter with a "
        f"4-pin header, the level converter with two 6-pin headers, and the LED. {SOLDERING_CARE} "
        "With power off, solder the link, R1 and LED underneath in the order below. Heat the lead and pad together. "
        "Feed solder to their junction until it spreads over both. Remove solder, then iron. Hold still until cool.",
        bottom=bottom + 6,
    )
    indent: float = 19.0
    for step in SOLDER_STEPS[:5]:
        y -= 6
        _draw_disc(c, x + 7, y + 2.7, 7.0, str(step.number), STEP_COLOURS[step.number - 1])
        extra: str = LED_POLARITY[LED_POLARITY.index("Do not go by lead length") :] if step.title == "LED" else ""
        text: str = f"{step.text} {extra}".strip()
        y = _page7_lead_paragraph(c, x + indent, y, text_w - indent, _page7_lead(step, layout), text, bottom + 6)
    heading: str = (
        f"The LED from the side, {PAGE7_LED_SCALE / mm:g} x actual size, seen from column {BOARD_COLUMNS[0]}:"
    )
    _text(c, x, y - 6, heading, "Helvetica-Bold", BODY_SIZE, INK, max_width=text_w)
    if _page7_led_side_view(c, x, y - 10, text_w) < bottom + 4:
        raise ValueError("Step 6: the LED's side view runs below its card.")

    right_x: float = MARGIN + PAGE7_LEFT_W + 6
    right_w: float = PAGE_W - MARGIN - right_x
    u_top: float = _draw_card(
        c, right_x, CONTENT_TOP, right_w, PAGE7_UNDER_BOTTOM, "2. Joints 1 to 22, seen from below"
    )
    uy: float = _draw_paragraph(
        c,
        right_x + 8,
        u_top - 12,
        right_w - 16,
        "Board turned over left to right: row 1 is on the right. Only this step's 22 joints are shown; each "
        "module's pads on top are soldered before its pins (parts 3 and 4).",
        bottom=PAGE7_UNDER_BOTTOM + 4,
    )
    view: BoardView = PAGE7_UNDER_VIEW
    s: float = view.scale
    reach_x: float = (MINI_BOARD.length / 2 + 1.8) * s + 4
    reach_up: float = (MINI_BOARD.width / 2 + 1.8) * s + 5
    if view.y + reach_up > uy - 2 or view.y - MINI_BOARD.width / 2 * s < PAGE7_UNDER_BOTTOM + 4:
        raise ValueError("Step 6 card 2: the underside view runs into its caption or out of its card.")
    if view.x - reach_x < right_x + 4 or view.x + reach_x > right_x + right_w - 4:
        raise ValueError("Step 6 card 2: the underside view is wider than its card.")
    _draw_board_underside(c, view, layout, active_steps=frozenset({1, 2, 3, 4, 5}))

    h_top: float = _draw_card(c, right_x, PAGE7_UNDER_BOTTOM - 6, right_w, bottom, "3. A module on its header")
    hs: float = PAGE7_SECTION_SCALE
    hx: float = right_x + 10
    llc, buck = layout.level_converter, layout.buck
    llc_row: int = split_hole(dict(llc.holes)["LV1"])[1]
    buck_row: int = split_hole(dict(buck.holes)["GND"])[1]
    labels: list[tuple[str, Box]] = []
    callout_x: float = hx + MINI_BOARD.width * hs + 12
    hy: float = h_top - 12
    for placement, row in ((llc, llc_row), (buck, buck_row)):
        heading: str = f"{capitalized(placement.module.name)}, cut across row {row}"
        _text(c, hx, hy, heading, "Helvetica-Bold", BODY_SIZE, INK, max_width=right_w - 20)
        base: float = hy - 4 - (MINI_BOARD.thickness + placement.module.height) * hs - 11
        _, last = _page7_section(c, hx, base, hs, placement, row)
        board_top_y: float = base + MINI_BOARD.thickness * hs
        pcb_top: float = board_top_y + (_PAGE7_SPACER + _PAGE7_MODULE_PCB) * hs
        module_right: float = hx + (module_outline(placement)[3] + MINI_BOARD.width / 2) * hs
        if placement is llc:
            tip: float = board_top_y + placement.module.height * hs
            callouts: tuple[tuple[str, Point, float], ...] = (
                ("short pin end: solder on top", (last + 1.5, tip - 2.5), tip + 1),
                ("module, labels up", (module_right, pcb_top - 3), pcb_top - 8),
                ("long pin end: solder underneath", (last + 1.5, base - 2.5), base - 15),
            )
        else:
            callouts = ((f"body towards column {BOARD_COLUMNS[-1]}", (module_right, pcb_top - 3), pcb_top - 2),)
        for label, target, label_y in callouts:
            labels.append((label, _page7_callout(c, callout_x, label_y, target, label)))
        hy = base - PAGE7_TAIL * hs - 22
    _require_apart(labels, "Step 6 card 3 callouts")
    tail_room: float = round(CASE.board_post_top - CASE.floor, 1)
    after: float = _draw_paragraph(
        c,
        hx - 2,
        hy + 3,
        right_w - 16,
        "Use rosin-core solder, iron stand, fume extraction, magnifier and flush cutters. "
        "Tack one top pad. Check the module sits level and the pins are upright before finishing the row. "
        f"Seated, the level converter stands about {LEVEL_CONVERTER.height:g} mm above the board and the buck "
        f"about {BUCK_CONVERTER.height:g} mm. Under the board, trim the link, R1 and LED leads short but leave the "
        f"header pins: their tails reach about {PAGE7_TAIL:g} mm and the case leaves {tail_room:g} mm. "
        "Catch each offcut with the flush cutters pointed away from you. Clear all clippings.",
        bottom=bottom + 4,
    )
    _draw_note(
        c, hx - 2, after - 4, right_w - 16, PAGE7_BRIDGE_TITLE, _page7_bridge_text(layout), "stop", bottom=bottom + 4
    )


PAGE9_WIRES_KEY: str = "solder-wires"
PAGE9_WIRES_TOP_VIEW: BoardView = BoardView(x=MARGIN + 210.0 + 6.0 + 166.0, y=556.0, scale=2.2 * mm, underside=False)
PAGE9_WIRES_UNDER_VIEW: BoardView = BoardView(x=MARGIN + 210.0 + 6.0 + 166.0, y=193.0, scale=1.80 * mm, underside=True)


def _draw_board_pi_wires(c: canvas.Canvas, view: BoardView, layout: BoardLayout) -> tuple[Box, list[tuple[str, Box]]]:
    """Draw the component side with soldered parts and ONLY the seven Pi wires routed to discs below column A.

    Args:
        c: ReportLab canvas.
        view: Component-side view.
        layout: Board layout.

    Returns:
        Drawing extent and `(name, box)` labels.

    """
    extent, _ = _draw_board_top(c, view, layout, pills=False, routes=False)
    board_bottom: float = _board_point(view, 0.0, -MINI_BOARD.width / 2)[1]
    disc_r: float = 6.2
    disc_y: float = board_bottom - 9 - disc_r
    labels: list[tuple[str, Box]] = []
    for wire in layout.pi_wires:
        route: list[Point] = [_board_point(view, *point) for point in pi_wire_board_route(wire)]
        _draw_route(c, (*route, (route[-1][0], disc_y)), wire.colour_hex, 2.2)
    for wire in layout.pi_wires:
        exit_x: float = _board_point(view, *pi_wire_board_route(wire)[-1])[0]
        labels.append((f"pin {wire.pin}", _draw_disc(c, exit_x, disc_y, disc_r, str(wire.pin), wire.colour_hex)))
        hx, hy = _hole_point(view, wire.hole)
        labels.append((wire.hole, _draw_pill(c, hx, hy, wire.hole, wire.colour_hex)))
    _draw_board_labels(c, view, frozenset(split_hole(wire.hole)[1] for wire in layout.pi_wires), chips=True)
    return (extent[0], disc_y - disc_r, extent[2], extent[3]), labels


def _page9_joint_examples(c: canvas.Canvas, left: float, top: float, width: float, bottom: float) -> None:
    """Show separate fillets beside a solder bridge between two strips.

    Args:
        c: ReportLab canvas.
        left: Card left edge.
        top: Card top edge.
        width: Full card width.
        bottom: Lowest edge of the card.

    """
    y: float = _draw_card(c, left, top, width, bottom, "4. Inspect each joint as it cools")
    x: float = left + 8
    tw: float = width - 16
    y = _draw_paragraph(c, x, y - 13, tw, "Side view of adjacent strips, solder side up.", bottom=bottom)
    pad_y: float = y - 30
    for offset, label, colour in ((0.25, "PASS   Clear gap", TEAL), (0.75, "STOP   Bridge", STOP)):
        centre: float = left + offset * width
        c.saveState()
        c.setFillColor(colors.HexColor(BOARD_FILL))
        c.rect(centre - 39, pad_y - 11, 78, 8, stroke=0, fill=1)
        c.setStrokeColor(colors.HexColor(MUTED))
        c.setLineWidth(0.8)
        for lead in (centre - 17, centre + 17):
            c.setFillColor(colors.HexColor(PAD_FILL))
            c.rect(lead - 13, pad_y - 3, 26, 3, stroke=1, fill=1)
            c.rect(lead - 2, pad_y - 11, 4, 35, stroke=1, fill=1)
            c.setFillColor(colors.HexColor("#cbd5e1"))
            joint = c.beginPath()
            joint.moveTo(lead - 12, pad_y)
            joint.curveTo(lead - 4, pad_y + 2, lead - 3, pad_y + 7, lead - 2, pad_y + 16)
            joint.lineTo(lead + 2, pad_y + 16)
            joint.curveTo(lead + 3, pad_y + 7, lead + 4, pad_y + 2, lead + 12, pad_y)
            joint.close()
            c.drawPath(joint, stroke=1, fill=1)
        if colour == STOP:
            c.setFillColor(colors.HexColor("#fca5a5"))
            c.setStrokeColor(colors.HexColor(STOP))
            bridge = c.beginPath()
            bridge.moveTo(centre - 13, pad_y)
            bridge.curveTo(centre - 12, pad_y + 12, centre + 12, pad_y + 12, centre + 13, pad_y)
            bridge.close()
            c.drawPath(bridge, stroke=1, fill=1)
        c.restoreState()
        _text(c, centre, pad_y - 24, label, "Helvetica-Bold", BODY_SIZE, colour, "centre", max_width=tw / 2)
    y = _draw_steps(
        c,
        x,
        pad_y - 42,
        tw,
        (
            "Check for a smooth slope from wire to pad. A ball sitting on the wire with a gap at the pad needs "
            "reheating. Touch the iron to both surfaces until the solder flows, then let it cool undisturbed.",
            "If solder joins adjacent strips, lay clean desoldering braid on the bridge. Heat through the braid. "
            "As solder soaks in, lift the braid and iron together. If stuck, reheat before lifting.",
            "Let the board cool. Use the magnifier to check for a clear gap and loose strands. Gently tug each "
            "insulated wire. Rework any joint that moves.",
        ),
        gap=5,
        bottom=bottom + 4,
    )
    _draw_note(
        c,
        x,
        y - 6,
        tw,
        "Stop for damage.",
        "Repair lifted pads or damaged insulation before power.",
        "stop",
        bottom=bottom + 4,
    )


def _draw_page_9(c: canvas.Canvas) -> None:
    """Draw page 9 (Step 7): solder the seven Pi wires into the board (joints 23 to 29) and tape their female ends.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE9_WIRES_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 8:",
        "Joints 23 to 29 are soldered cleanly, all seven wires leave the column-A edge as drawn, and all seven "
        "female housings are covered with masking tape.",
    )
    layout: BoardLayout = BOARD_LAYOUT
    left_w: float = 210.0
    right_x: float = MARGIN + left_w + 6.0
    right_w: float = PAGE_W - MARGIN - right_x

    inspect_top: float = 359.0
    work_bottom: float = inspect_top + 6
    content_top: float = _draw_card(c, MARGIN, CONTENT_TOP, left_w, work_bottom, "1. Solder joints 23 to 29")
    x: float = MARGIN + 8
    tw: float = left_w - 16
    wire_step: SolderStep = SOLDER_STEPS[5]
    y: float = _draw_note(
        c,
        x,
        content_top - 6,
        tw,
        "You need:",
        f"Board ({page_ref('soldering')}), seven tinned jumpers ({page_ref('wire-prep')}), masking tape, iron, solder. "
        "Use a stand, fume extraction, eye protection, magnifier and desoldering braid.",
        "info",
        bottom=bottom + 6,
    )
    steps: tuple[str, ...] = (
        "Keep the board unpowered and the Pi separate. Work one wire at a time in the table order.",
        f"Push each tinned end down from the top side ({wire_step.text}) and solder underneath, joints 23 to 29. "
        "Keep insulation just above the board. Heat the wire and pad together, feed solder and hold still as it cools.",
        "Lead A3-A11 off column A. Lead grey (I9) along row 9 and brown (J16) along row 14, over holes that hold "
        "nothing, off column A.",
        "Keep joint 27 (orange A11, 5 V) small; check under a magnifier that nothing nears row 12 (+12 V).",
        f"Tape all seven female ends. Only the power pair comes off for Step 14 ({page_ref('bench-load')}).",
    )
    y = _draw_steps(c, x, y - 10, tw, steps, gap=3.5, bottom=bottom + 6)
    cols: tuple[Column, ...] = (
        Column("#", 20.0),
        Column("Hole", 26.0),
        Column("Colour", 52.0),
        Column("Pin", 24.0),
        Column("Signal", tw - 122.0),
    )
    joints_by_hole: dict[str, int] = {joint.hole: joint.number for joint in solder_joints(layout)}
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (
            str(joints_by_hole[wire.hole]),
            wire.hole,
            Swatch(wire.colour_hex, wire.colour),
            str(wire.pin),
            wire.signal,
        )
        for wire in layout.pi_wires
    )
    _draw_table(c, x, y - 8, cols, rows, bottom=work_bottom + 4)
    _page9_joint_examples(c, MARGIN, inspect_top, left_w, bottom)

    split_y: float = 376.0
    top_card: float = _draw_card(c, right_x, CONTENT_TOP, right_w, split_y, "2. Wire routes on the top side")
    extent, labels = _draw_board_pi_wires(c, PAGE9_WIRES_TOP_VIEW, layout)
    _require_apart(labels, "Step 7 top wire routes")
    if extent[3] > top_card - 3 or extent[1] < split_y + 16:
        raise ValueError(f"Step 7 card 2: board {extent} leaves its card.")
    _draw_paragraph(
        c,
        right_x + 8,
        extent[1] - 10,
        right_w - 16,
        "Component side up: each disc gives the Pi header pin that female end will plug onto in Step 18.",
        bottom=split_y + 4,
    )

    u_card: float = _draw_card(c, right_x, split_y - 6, right_w, bottom, "3. Joints 23 to 29, seen from below")
    _draw_paragraph(
        c,
        right_x + 8,
        u_card - 12,
        right_w - 16,
        "Turned over left to right (row 1 on the right): joints 23 to 29 in teal; joints 1 to 22 from Step 6 in grey.",
        bottom=bottom + 4,
    )
    _draw_board_underside(
        c,
        PAGE9_WIRES_UNDER_VIEW,
        layout,
        active_steps=frozenset({6}),
        done_steps=frozenset({1, 2, 3, 4, 5}),
    )


PAGE10_MEASURE_KEY: str = "cable-measure"
_BADGE_W: float = 54.0
_BADGE_H: float = 17.0
_OFF: str = "OFF"
_ON: str = "ON"
_ON_OFF: str = "ON, THEN OFF"
_BADGE_FILL: dict[str, str] = {_OFF: TEAL, _ON: STOP, _ON_OFF: STOP}
BADGE_LEGEND: str = "Each badge gives the breaker's state. Red: the unit has power."


def _draw_breaker_badge(c: canvas.Canvas, x: float, top: float, state: str) -> Box:
    """Draw the breaker's state during a step: red while the unit has power, teal while it has none.

    Args:
        c: ReportLab canvas.
        x: Left edge.
        top: Top edge.
        state: `OFF`, `ON` or `ON, THEN OFF`.

    Returns:
        The badge's box.

    """
    c.saveState()
    c.setFillColor(colors.HexColor(_BADGE_FILL[state]))
    c.roundRect(x, top - _BADGE_H, _BADGE_W, _BADGE_H, 3, stroke=0, fill=1)
    c.restoreState()
    centre: float = x + _BADGE_W / 2
    _text(c, centre, top - 6.6, "BREAKER", "Helvetica-Bold", 6.0, "#ffffff", "centre")
    _text(c, centre, top - 14.2, state, "Helvetica-Bold", 7.0, "#ffffff", "centre", _BADGE_W - 4)
    return x, top - _BADGE_H, x + _BADGE_W, top


def _badge_step_bottom(top: float, text: str, width: float) -> float:
    """Give where the next step starts under the taller of a step's breaker badge and its text.

    Args:
        top: The step's top.
        text: Its text.
        width: The text's width.

    Returns:
        The next step's top.

    """
    leading: float = round(BODY_SIZE * 1.25, 2)
    last_baseline: float = top - 8.6 - (len(_wrap_words(text, "Helvetica", BODY_SIZE, width)) - 1) * leading
    return min(top - _BADGE_H, last_baseline - 0.22 * BODY_SIZE - 1) - 4.5


def _draw_unit_spot_diagram(c: canvas.Canvas, left: float, top: float, width: float, bottom: float) -> None:
    """Draw Card 2 of Step 8: where the case goes on the indoor unit's side, and where it must not go.

    Args:
        c: ReportLab canvas.
        left: Card left x.
        top: Card top y.
        width: Card width.
        bottom: Card bottom y.

    """
    content_top: float = _draw_card(c, left, top, width, bottom, "2. Where the case sits on the unit")
    ux, uy, uw, uh = left + 26.0, content_top - 108.0, 152.0, 74.0
    c.saveState()
    c.setFillColor(colors.HexColor("#ffffff"))
    c.setStrokeColor(colors.HexColor("#475569"))
    c.setLineWidth(1.0)
    c.roundRect(ux, uy, uw, uh, 8, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#e2e8f0"))
    c.rect(ux + 12, uy + uh - 10, uw - 24, 6, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#fecaca"))
    c.setStrokeColor(colors.HexColor(STOP))
    c.setLineWidth(0.8)
    c.roundRect(ux + 14, uy - 20, uw - 28, 16, 3, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#dcfce7"))
    c.setStrokeColor(colors.HexColor("#15803d"))
    c.setLineWidth(1.0)
    c.roundRect(ux + uw + 6, uy + 18, 42, 40, 4, stroke=1, fill=1)
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(2.0)
    c.line(ux + uw - 18, uy + 38, ux + uw + 6, uy + 38)
    c.restoreState()
    _text(c, ux + uw / 2, uy + uh - 20, "intake grille (keep clear)", "Helvetica", MIN_BODY_SIZE, MUTED, "centre")
    _text(c, ux + uw / 2, uy + 38, "Mitsubishi indoor unit", "Helvetica-Bold", BODY_SIZE, INK, "centre")
    _text(c, ux + uw / 2, uy + 8, "outlet & vanes", "Helvetica", MIN_BODY_SIZE, MUTED, "centre")
    _text(
        c,
        ux + uw / 2,
        uy - 14.5,
        "NO: cold air & drips under vanes",
        "Helvetica-Bold",
        LABEL_SIZE,
        STOP,
        "centre",
    )
    _text(c, ux + uw + 27, uy + 42, "YES:", "Helvetica-Bold", LABEL_SIZE, "#166534", "centre")
    _text(c, ux + uw + 27, uy + 33, "unit", "Helvetica-Bold", LABEL_SIZE, "#166534", "centre")
    _text(c, ux + uw + 27, uy + 24, "side", "Helvetica-Bold", LABEL_SIZE, "#166534", "centre")
    _draw_paragraph(
        c,
        left + 8,
        uy - 32,
        width - 16,
        "MiniSplitPi fixed its case to the outside of the unit, on the side or underneath. The closed lid is why the "
        "case may go outside: once it is on, no adult's finger can reach the powered board and nothing can drop onto "
        f"it, and the only openings left are {lid_openings()}. Push nothing through them and keep the case out of "
        "children's reach: whether CN105 is isolated from the mains is not documented (safety rule 3). Under a wall "
        "unit are its outlet and vanes, whose cold air and drips can still reach those openings, so pick a spot on "
        "the side where the front panel still opens. "
        f"The case goes on {CASE_SLOT_DOWN}: drips run off the cable before they reach the slot, and the lid faces "
        "out.",
        bottom=bottom + 4,
    )


def _draw_cavity1_diagram(c: canvas.Canvas, left: float, top: float, width: float, bottom: float) -> None:
    """Draw Card 3 of Step 8: holding the empty PAP-05V-S housing over CN105 to paint-mark Cavity 1.

    Args:
        c: ReportLab canvas.
        left: Card left x.
        top: Card top y.
        width: Card width.
        bottom: Card bottom y.

    """
    content_top: float = _draw_card(c, left, top, width, bottom, "3. Marking Cavity 1 over CN105")
    cx: float = left + width / 2
    pcb_y: float = content_top - 72.0
    pitch: float = 18.0
    first_x: float = cx - 2 * pitch
    c.saveState()
    c.setFillColor(colors.HexColor("#166534"))
    c.roundRect(cx - 86, pcb_y - 14, 172, 48, 4, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#dc2626"))
    c.setStrokeColor(colors.HexColor("#7f1d1d"))
    c.setLineWidth(0.8)
    c.roundRect(first_x - 10, pcb_y - 4, 4 * pitch + 20, 22, 2, stroke=1, fill=1)
    c.rect(cx - 14, pcb_y + 18, 28, 4, stroke=1, fill=1)
    for idx in range(5):
        px: float = first_x + idx * pitch
        c.setFillColor(colors.HexColor(PAD_FILL))
        c.rect(px - 2, pcb_y + 4, 4, 6, stroke=0, fill=1)
    c.restoreState()
    _text(c, first_x - 15, pcb_y + 4, "1", "Helvetica-Bold", 9.0, "#ffffff", "right")
    _text(c, first_x + 4 * pitch + 15, pcb_y + 4, "5", "Helvetica-Bold", 9.0, "#ffffff")
    _text(
        c,
        cx,
        pcb_y - 11,
        "indoor board: red CN105 header (lock at top)",
        "Helvetica-Bold",
        LABEL_SIZE,
        "#ffffff",
        "centre",
    )

    hy: float = pcb_y - 58.0
    c.saveState()
    c.setFillColor(colors.HexColor("#f5f5f4"))
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(0.9)
    c.roundRect(first_x - 10, hy, 4 * pitch + 20, 24, 2, stroke=1, fill=1)
    c.rect(cx - 12, hy + 24, 24, 4, stroke=1, fill=1)
    for idx in range(5):
        px = first_x + idx * pitch
        c.setFillColor(colors.HexColor(BOARD_FILL))
        c.rect(px - 4, hy + 5, 8, 14, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#ef4444"))
    c.circle(first_x - 5, hy + 19, 3.2, stroke=0, fill=1)
    c.restoreState()
    _text(c, first_x, hy - 9, "Cavity 1 (paint dot)", "Helvetica-Bold", LABEL_SIZE, STOP, "centre")
    _text(c, first_x + 4 * pitch, hy - 9, "Cavity 5", "Helvetica-Bold", LABEL_SIZE, MUTED, "centre")
    _draw_paragraph(
        c,
        left + 8,
        hy - 23,
        width - 16,
        f"Hold the empty {CABLE.housing} housing over CN105, wire side up, latch on the side of the header's lock: "
        "the cavity over the printed 1 is Cavity 1. Put a dot of paint on that end: the dot, not any number moulded "
        "on the housing, decides where the red core goes.",
        bottom=bottom + 4,
    )


def _draw_page_10(c: canvas.Canvas) -> None:
    """Draw page 10 (Step 8): choose the case spot, open the dead unit to mark Cavity 1 and measure/cut the cable.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE10_MEASURE_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 9:",
        "The indoor unit is closed again, Cavity 1 on your empty PAP-05V-S housing has a paint dot, and your cable "
        f"is cut to measured run + {CABLE.spare_length:g} mm (plus a {PRACTICE_SCRAP:g} mm scrap for practice crimps); "
        "the breaker is back on.",
    )
    left_w: float = 286.0
    right_x: float = MARGIN + left_w + 6.0
    right_w: float = PAGE_W - MARGIN - right_x

    content_top: float = _draw_card(c, MARGIN, CONTENT_TOP, left_w, bottom, "1. Visit the indoor unit once")
    x: float = MARGIN + 8
    tw: float = left_w - 16
    y: float = _draw_note(
        c,
        x,
        content_top - 6,
        tw,
        "You need:",
        f"Service manual of your exact indoor unit, screwdriver to open the unit, one empty {CABLE.housing} housing, "
        f"paint (for a dot of paint), a tape measure, {CABLE.product} cable, wire cutters, and paper and masking tape "
        "for a note on the breaker.",
        "info",
        bottom=bottom + 6,
    )
    text_x: float = x + _BADGE_W + 16.0
    step_w: float = x + tw - text_x
    steps: tuple[tuple[str, str], ...] = (
        (
            _ON,
            "With the unit still closed, choose the case's place on the side of the indoor unit (Card 2), for a case "
            f"{CASE.length:g} x {CASE.width:g} mm and {CASE.tray_height + CASE.lid:g} mm deep with its lid "
            f"({page_ref('case-print')}): where the "
            "cable reaches CN105 without a tight bend or a pull on the plug, clear of the intake grille, the front "
            f"panel, and the outlet and vanes underneath, and where you can face the lid: {led_seen()}.",
        ),
        (
            _OFF,
            "Switch the unit off with its remote and wait until its vane has closed. Then switch off the breaker that "
            "feeds it (often the outdoor unit's): the remote alone is not enough. Tape a note over the breaker so "
            "that nobody else switches it on while you work. Check that the unit is dead: its lamps stay dark and "
            "it does not beep at the remote. Wait five minutes.",
        ),
        (
            _OFF,
            "Open the unit as its service manual describes. Touch a metal part of the frame first to discharge "
            "static; stay clear of the mains terminal block (208/230 V AC) and indoor power board (about 300 V DC). "
            "Find the red five-pin CN105 connector and the 1 and 5 printed beside it; if no 1 is printed there, stop. "
            f"If the manual gives its pins, they must read {cn105_pinout()} (card 3 on {page_ref('circuit')}); if "
            "they differ, stop. From here on handle only CN105, the housing and the tape measure, kept clear of the "
            "terminal block and the power board.",
        ),
        (
            _OFF,
            "Find cavity 1 before you seat any contact: a seated contact is hard to get out. Hold the empty "
            f"{CABLE.housing} housing over CN105, wire side up, its latch on the side of the header's lock: the "
            "cavity over the 1 printed beside CN105 is cavity 1. Mark that end with a dot of paint (Card 3).",
        ),
        (
            _OFF,
            f"Find a place near CN105 for the {FUSE_NAME} holder and its two joints ({page_ref('fuse')}), clear of "
            "mains wiring, moving parts and moisture with the panel closed. Write down its length ______, width "
            "______ and depth ______ mm.",
        ),
        (
            _OFF,
            "Measure the cable's way from CN105 out through an existing gap in the casing (never cut it) to where "
            "the case's cable slot will be, coming up into the slot from below, as it faces down (Card 2). If that "
            "way needs a tight bend, choose the place again. Close the unit before the breaker goes back on. Cut the "
            f"cable {CABLE.spare_length:g} mm longer, for its ends inside the case, plus a {PRACTICE_SCRAP:g} mm "
            "scrap piece for Step 9's practice crimps.",
        ),
        (
            _ON,
            "With the unit closed, take the note off the breaker and switch it back on: the unit runs as before "
            f"until Step 17 ({page_ref('install')}) switches it off again.",
        ),
    )
    cur_top: float = y - 8
    for number, (state, text) in enumerate(steps, 1):
        _draw_breaker_badge(c, x, cur_top, state)
        baseline: float = cur_top - 8.6
        _text(c, text_x - 4, baseline, str(number), "Helvetica-Bold", BODY_SIZE, TEAL, "right")
        _draw_paragraph(c, text_x, baseline, step_w, text, bottom=bottom + 4)
        cur_top = _badge_step_bottom(cur_top, text, step_w)
    _draw_paragraph(c, x, cur_top - 4, tw, BADGE_LEGEND, bottom=bottom + 4)

    split_y: float = 398.0
    _draw_unit_spot_diagram(c, right_x, CONTENT_TOP, right_w, split_y)
    _draw_cavity1_diagram(c, right_x, split_y - 6, right_w, bottom)


PAGE11_CABLE_KEY: str = "cable"
_PAGE8_LEFT_W: float = 280.0
_PAGE8_RIGHT_X: float = MARGIN + _PAGE8_LEFT_W + 6.0
_PAGE8_RIGHT_W: float = PAGE_W - MARGIN - _PAGE8_RIGHT_X
_PAGE8_PLUG_JACKET: float = 20.0
_PAGE8_CRIMP_TOOL: str = JST_CRIMP_TOOL
_PAGE8_FIRST_CRIMPER: str = FIRST_CRIMPER
_PAGE8_METAL: str = "#cbd5e1"
_PAGE8_INSULATION: str = "#0f766e"
_PAGE8_COPPER: str = "#b45309"
_PAGE8_LINE: str = "#1e293b"
_PAGE8_MINISPLITPI_CORES: tuple[str, ...] = ("red", "black", "yellow", "green", "blue")
_PAGE8_TABLE_COLUMNS: tuple[Column, ...] = (
    Column("Cavity", 34.0),
    Column("Core", 52.0),
    Column("Signal", 38.0),
    Column("Hole", 30.0),
    Column("Free core", 46.0),
)


def _page8_leader(c: canvas.Canvas, start: Point, end: Point) -> None:
    """Draw a thin leader line from a label to what it names.

    Args:
        c: ReportLab canvas.
        start: Page point at the label.
        end: Page point at the feature.

    """
    c.saveState()
    c.setStrokeColor(colors.HexColor(_PAGE8_LINE))
    c.setLineWidth(0.6)
    c.line(*start, *end)
    c.restoreState()


def _page8_label(c: canvas.Canvas, x: float, y: float, text: str, align: str = "centre") -> Box:
    """Print a drawing label at body size and give its box.

    Args:
        c: ReportLab canvas.
        x: Anchor x, as `align` says.
        y: Baseline.
        text: The label.
        align: `left`, `centre` or `right`.

    Returns:
        The label's box.

    """
    width: float = _text(c, x, y, text, "Helvetica", MIN_BODY_SIZE, _PAGE8_LINE, align)
    left: float = {"left": x, "centre": x - width / 2, "right": x - width}[align]
    return left, y - 0.22 * MIN_BODY_SIZE, left + width, y + 0.74 * MIN_BODY_SIZE


def _page8_figure_a(c: canvas.Canvas, x: float, y: float) -> list[tuple[str, Box]]:
    """Draw drawing A: a contact cut open lengthways before crimping, with the stripped core laid in it.

    Args:
        c: ReportLab canvas.
        x: Page x of the drawing's left edge.
        y: Page y of its lowest label's baseline.

    Returns:
        `(name, box)` for every label.

    """
    low, high = CABLE.crimp_strip
    c.saveState()
    c.setStrokeColor(colors.HexColor(_PAGE8_LINE))
    c.setLineWidth(0.8)
    c.setFillColor(colors.HexColor(_PAGE8_METAL))
    c.rect(x + 6, y + 22, 146, 4, stroke=1, fill=1)
    c.roundRect(x + 2, y + 22, 46, 18, 2, stroke=1, fill=1)
    c.rect(x + 74, y + 26, 26, 16, stroke=1, fill=1)
    c.rect(x + 114, y + 26, 30, 20, stroke=1, fill=1)
    c.setFillColor(colors.HexColor(_PAGE8_INSULATION))
    c.setStrokeColor(colors.HexColor(_PAGE8_INSULATION))
    c.rect(x + 108, y + 29, 76, 10, stroke=1, fill=1)
    c.setStrokeColor(colors.HexColor(_PAGE8_COPPER))
    c.setLineWidth(1.15)
    for strand_y in (31.5, 34.0, 36.5):
        c.line(x + 68, y + strand_y, x + 108, y + strand_y)
    c.restoreState()
    labels: list[tuple[str, Box]] = []
    for text, label_x, label_y, target in (
        (f"bare strands, {low:.1f} to {high:.1f} mm", x + 70, y + 54, (x + 88, y + 38)),
        ("insulation", x + 160, y + 54, (x + 160, y + 39)),
        ("mating box", x + 25, y, (x + 25, y + 22)),
        ("front wings", x + 87, y, (x + 87, y + 26)),
        ("rear wings", x + 143, y, (x + 129, y + 26)),
    ):
        box: Box = _page8_label(c, label_x, label_y, text)
        start_y: float = box[1] - 1 if label_y > target[1] else box[3] + 1
        _page8_leader(c, (min(max(target[0], box[0] + 2), box[2] - 2), start_y), target)
        labels.append((text, box))
    return labels


def _page8_conductor_barrel(c: canvas.Canvas, x: float, y: float) -> None:
    """Draw the front wings seen from the end after crimping: curled in onto the seven strands.

    Args:
        c: ReportLab canvas.
        x: Page x of the drawing's left edge.
        y: Page y of its bottom.

    """
    c.saveState()
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setLineWidth(2)
    c.setFillColor(colors.HexColor("#f5c792"))
    barrel = c.beginPath()
    barrel.moveTo(x + 20, y + 12)
    barrel.curveTo(x + 19, y + 29, x, y + 29, x, y + 14)
    barrel.curveTo(x, y, x + 39, y, x + 39, y + 14)
    barrel.curveTo(x + 39, y + 29, x + 21, y + 29, x + 20, y + 12)
    c.drawPath(barrel, stroke=1, fill=1)
    c.setFillColor(colors.HexColor("#a65d1a"))
    for strand_x, strand_y in ((8, 16), (13, 19), (11, 11), (18, 8), (26, 11), (26, 18), (32, 15)):
        c.circle(x + strand_x, y + strand_y, 1.7, stroke=0, fill=1)
    c.restoreState()


def _page8_insulation_barrel(c: canvas.Canvas, x: float, y: float) -> None:
    """Draw the rear wings seen from the end after crimping: wrapped round the core's insulation, which is whole.

    Args:
        c: ReportLab canvas.
        x: Page x of the drawing's left edge.
        y: Page y of its bottom.

    """
    c.saveState()
    c.setFillColor(colors.HexColor("#c6ede7"))
    c.ellipse(x + 7, y + 6, x + 35, y + 27, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#b77938"))
    c.ellipse(x + 15, y + 12, x + 27, y + 21, stroke=0, fill=1)
    c.setStrokeColor(colors.HexColor("#334155"))
    c.setLineWidth(2)
    wings = c.beginPath()
    wings.moveTo(x + 16, y + 27)
    wings.curveTo(x + 1, y + 25, x, y + 5, x + 17, y + 4)
    wings.curveTo(x + 38, y, x + 45, y + 25, x + 23, y + 28)
    c.drawPath(wings, stroke=1, fill=0)
    c.restoreState()


def _page8_figure_b(c: canvas.Canvas, x: float, y: float) -> list[tuple[str, Box]]:
    """Draw drawing B: both pairs of wings seen from the end after crimping, each with what a good crimp shows.

    Args:
        c: ReportLab canvas.
        x: Page x of the drawing's left edge.
        y: Page y of its lowest label's baseline.

    Returns:
        `(name, box)` for every label.

    """
    _page8_conductor_barrel(c, x + 30, y + 22)
    _page8_insulation_barrel(c, x + 136, y + 22)
    labels: list[tuple[str, Box]] = []
    for text, label_x, label_y in (
        ("front wings curled in,", x + 50, y + 9),
        ("every strand inside", x + 50, y),
        ("rear wings round the", x + 158, y + 9),
        ("insulation, not cut", x + 158, y),
    ):
        labels.append((text, _page8_label(c, label_x, label_y, text)))
    return labels


def _page8_figure_c(c: canvas.Canvas, x: float, y: float) -> list[tuple[str, Box]]:
    """Draw drawing C: the housing from the side and a crimped contact going in from the wire side, box first.

    Args:
        c: ReportLab canvas.
        x: Page x of the drawing's left edge.
        y: Page y of its lowest label's baseline.

    Returns:
        `(name, box)` for every label.

    """
    c.saveState()
    housing = c.beginPath()
    for index, (px, py) in enumerate(((6, 12), (100, 12), (100, 40), (70, 40), (70, 47), (56, 47), (48, 40), (6, 40))):
        if index == 0:
            housing.moveTo(x + px, y + py)
        else:
            housing.lineTo(x + px, y + py)
    housing.close()
    c.setFillColor(colors.HexColor("#e2e8f0"))
    c.setStrokeColor(colors.HexColor(_PAGE8_LINE))
    c.setLineWidth(0.8)
    c.drawPath(housing, stroke=1, fill=1)
    c.setStrokeColor(colors.HexColor("#64748b"))
    c.setDash(3, 2)
    c.line(x + 10, y + 26, x + 99, y + 26)
    c.setDash()
    c.setStrokeColor(colors.HexColor(_PAGE8_INSULATION))
    c.setLineWidth(2)
    c.line(x + 124, y + 26, x + 104, y + 26)
    c.line(x + 104, y + 26, x + 110, y + 30)
    c.line(x + 104, y + 26, x + 110, y + 22)
    c.setStrokeColor(colors.HexColor(_PAGE8_LINE))
    c.setLineWidth(0.8)
    c.setFillColor(colors.HexColor(_PAGE8_METAL))
    c.roundRect(x + 128, y + 21, 24, 10, 1, stroke=1, fill=1)
    c.rect(x + 152, y + 22, 16, 8, stroke=1, fill=1)
    c.setStrokeColor(colors.HexColor(_PAGE8_INSULATION))
    c.setLineWidth(4)
    c.line(x + 168, y + 26, x + 204, y + 26)
    c.restoreState()
    labels: list[tuple[str, Box]] = []
    for text, label_x, label_y, align in (
        ("latch", x + 63, y + 51, "centre"),
        ("mating face", x + 6, y, "left"),
        ("wire side", x + 100, y, "right"),
        ("box end first", x + 140, y + 36, "centre"),
        ("until it clicks", x + 140, y + 9, "centre"),
    ):
        labels.append((text, _page8_label(c, label_x, label_y, text, align)))
    return labels


def _page8_figures(c: canvas.Canvas, x: float, top: float) -> float:
    """Draw drawings A, B and C one under another, each under its bold title.

    Args:
        c: ReportLab canvas.
        x: Page x of the drawings' left edge.
        top: Page y of the first title's top.

    Returns:
        The page y under the last drawing.

    Raises:
        ValueError: If two labels of a drawing overlap.

    """
    labels: list[tuple[str, Box]] = []
    y: float = top - 9
    for title, draw, height in (
        ("A. Before crimping: the core in the open contact (cut open)", _page8_figure_a, 70.0),
        ("B. After crimping, seen from the end: what passes", _page8_figure_b, 61.0),
        ("C. Seating a contact in the housing (side view)", _page8_figure_c, 64.0),
    ):
        _text(c, x, y, title, "Helvetica-Bold", MIN_BODY_SIZE, INK, max_width=_PAGE8_RIGHT_W - 16)
        labels += draw(c, x + 2, y - height)
        y -= height + 15
    _require_apart(labels, "Step 9 crimp drawings")
    return y + 9


def _page8_table_rows(layout: BoardLayout) -> tuple[tuple[TableCell, ...], ...]:
    """Build the cavity table: each cavity's core colour, CN105 signal, board hole and free core length.

    Args:
        layout: The board layout.

    Returns:
        One row per cavity, cavity 1 first.

    """
    return tuple(
        (
            str(pin.pin),
            Swatch(pin.core_hex, pin.core),
            pin.signal,
            cable_core(pin.pin, layout).hole,
            f"{cable_core(pin.pin, layout).free_length:g} mm",
        )
        for pin in CN105_PINS
    )


def _page8_fallback() -> str:
    """Write what to do if crimping fails.

    Returns:
        The note's text.

    """
    return (
        f"use {CABLE.fallback}. Their wire is all one colour, so do one cavity at a time: seat a pigtail, then splice "
        "it to that cavity's core (heat-shrink on the core first, solder, shrink it over the joint)."
    )


def _page11_plug_steps() -> tuple[str, ...]:
    """Write the linear plug-crimping and seating steps for Step 9.

    Returns:
        The four plug-end steps in order.

    """
    low, high = CABLE.crimp_strip
    strip: str = f"{low:.1f} to {high:.1f} mm"
    seating: str = join_words([f"{pin.core} in {pin.pin}" for pin in CN105_PINS])
    inspect: str = (
        "Look at it under a magnifier (drawing B): the socket straight, every strand inside the front wings with a "
        "short tip just past them, the rear wings round the insulation without cutting it. Hold the contact by its "
        f"mating box in pliers, not by the crimp, and hang a weight of {pull_test_mass()} from the core (a bag with "
        f"{pull_test_kg():g} litres of water will do) "
        "for a few seconds, without jerking: that pulls a little over JST's minimum of "
        f"{CABLE.pull_force:g} N. The core must not slip or come out. Throw the pulled sample away and practise "
        f"until one passes. With a crimp micrometer, the front wings' crimp height is {CABLE.crimp_height:.2f} ± "
        f"{CABLE.crimp_height_tolerance:.2f} mm (JST); calipers cannot measure it."
    )
    return (
        f"Practise on the scrap cable from Step 8 ({page_ref('cable-measure')}) first. Strip one core {strip} (keep "
        f"every strand; no solder). Put a contact in the crimp tool's {CABLE.awg} AWG station: try the "
        f"{_PAGE8_FIRST_CRIMPER} first (not JST's tooling, and not yet tried on this contact), and "
        f"{_PAGE8_CRIMP_TOOL}, the tool JST lists, if its crimps fail step 2. Keep the mating box clear of the jaws, "
        "lay the core in as drawing A shows and close the tool fully.",
        inspect,
        f"At the plug end of the cut cable, strip about {_PAGE8_PLUG_JACKET:g} mm of jacket, strip each core {strip} "
        "and crimp a contact on each. Check each as in step 2, without the pull test; redo any with a stray strand, "
        "cut insulation or a bent socket.",
        f"Starting from the painted Cavity 1 end marked in Step 8 ({page_ref('cable-measure')}), seat each contact "
        f"from the wire side, straight in (drawing C), until it clicks: {seating}. A contact goes in only one way "
        "round: if it will not click, pull it out, turn it over and try again; never force it. Tug each core "
        "gently: it must stay in.",
    )


def _draw_page_11(c: canvas.Canvas) -> None:
    """Draw page 11 (Step 9): practise crimping, pull-test, crimp the five cores and seat them into the PA plug.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE11_CABLE_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 10:",
        "All five cavities of the PAP-05V-S plug are clicked in and tug-tested: seen from the wire side starting at "
        "the painted Cavity 1 end, the colours run red, black, yellow, white, blue.",
    )
    left: float = MARGIN
    width: float = _PAGE8_LEFT_W
    content_top: float = _draw_card(c, left, CONTENT_TOP, width, bottom, "1. Crimp and seat the five contacts")
    y: float = _draw_note(
        c,
        left + 8,
        content_top - 6,
        width - 16,
        "Parts and tools:",
        f"The cut {CABLE.product} cable + practice scrap and painted {CABLE.housing} housing from Step 8 "
        f"({page_ref('cable-measure')}), {number_word(CABLE.cores)} {CABLE.contact} contacts plus practice pieces, "
        f"{CABLE.awg} AWG stripper, jacket knife, crimp tool, magnifier and {pull_test_mass()} weight.",
        "info",
        bottom=bottom + 6,
    )
    y = _draw_steps(c, left + 6, y - 12, width - 14, _page11_plug_steps(), gap=5.0, bottom=bottom + 6)
    _draw_note(c, left + 8, y - 8, width - 16, "If crimping fails:", _page8_fallback(), "warn", bottom=bottom + 4)

    fig_bottom: float = 432.0
    rx, rw = _PAGE8_RIGHT_X, _PAGE8_RIGHT_W
    f_top: float = _draw_card(c, rx, CONTENT_TOP, rw, fig_bottom, "2. The contact, enlarged")
    under: float = _page8_figures(c, rx + 8, f_top - 6)
    if under < fig_bottom + 3:
        raise ValueError("Step 9 card 2: the crimp drawings run out of their card.")

    t_top: float = _draw_card(c, rx, fig_bottom - 6, rw, bottom, "3. Cavity, core and hole")
    t_under: float = _draw_table(
        c, rx + 8, t_top - 6, _PAGE8_TABLE_COLUMNS, _page8_table_rows(BOARD_LAYOUT), bottom=bottom + 6
    )
    _draw_paragraph(
        c,
        rx + 8,
        t_under - 12,
        rw - 16,
        "Cavity n of the plug meets CN105 pin n; all five cavities of the plug are used. MiniSplitPi's schematic "
        f"draws the five lines {join_words(list(_PAGE8_MINISPLITPI_CORES))} in pin order; this cable has white where "
        "it has green.",
        bottom=bottom + 4,
    )


PAGE12_CORES_KEY: str = "solder-cores"
_PAGE8_CORE_VIEW: BoardView = BoardView(x=MARGIN + 270.0 + 6.0 + 112.0, y=542.0, scale=4.0, underside=False)
_PAGE12_CORES_UNDER_VIEW: BoardView = BoardView(
    x=MARGIN + 270.0 + 6.0 + 136.0, y=195.0, scale=1.68 * mm, underside=True
)


def _page8_length_groups(layout: BoardLayout) -> str:
    """Say how long each core is cut, colours of the same length together, in soldering order.

    Args:
        layout: The board layout.

    Returns:
        Such as `black and red 55 mm; yellow, white and blue 105 mm`.

    """
    groups: dict[float, list[str]] = {}
    for core in layout.cores:
        groups.setdefault(core.free_length, []).append(cn105_pin(core.pin).core)
    return "; ".join(f"{join_words(names)} {length:g} mm" for length, names in groups.items())


def _page8_draw_cores(c: canvas.Canvas, view: BoardView, layout: BoardLayout) -> tuple[Box, list[tuple[str, Box]]]:
    """Draw the board with its parts plain, the five cores from the jacket to their holes, and the core holes named.

    Args:
        c: ReportLab canvas.
        view: A component-side view.
        layout: The board layout.

    Returns:
        The drawing's extent, and `(name, box)` for every label.

    """
    s: float = view.scale
    extent, _ = _draw_board_top(c, view, layout, pills=False, routes=False)
    for core in layout.cores:
        _draw_route(c, tuple(_board_point(view, *point) for point in core_route(core)), cn105_pin(core.pin).core_hex)
    end: Point = jacket_end()
    jacket_left, jacket_low = _board_point(view, end[0], end[1] - CABLE.jacket / 2)
    jacket_w: float = 4.0 * s
    c.saveState()
    c.setFillColor(colors.HexColor("#111827"))
    c.roundRect(jacket_left, jacket_low, jacket_w, CABLE.jacket * s, 1.2 * s, stroke=0, fill=1)
    c.restoreState()
    labels: list[tuple[str, Box]] = []
    caption: str = "to CN105"
    caption_w: float = _text(c, jacket_left, jacket_low - 9, caption, "Helvetica-Bold", LABEL_SIZE, INK)
    labels.append((caption, (jacket_left, jacket_low - 11, jacket_left + caption_w, jacket_low - 2)))
    if jacket_left < _board_point(view, MINI_BOARD.length / 2, 0.0)[0]:
        raise ValueError("Step 10: the jacket's caption would run under the board's labels.")
    for core in layout.cores:
        x, y = _hole_point(view, core.hole)
        labels.append((core.hole, _draw_pill(c, x, y, core.hole, cn105_pin(core.pin).core_hex)))
    _draw_board_labels(c, view, frozenset(split_hole(core.hole)[1] for core in layout.cores), chips=True)
    top: float = max(_board_point(view, 0.0, core.lane)[1] for core in layout.cores) + 2.5
    right: float = max(extent[2], jacket_left + jacket_w, jacket_left + caption_w)
    return (extent[0], min(extent[1], jacket_low - 11), right, max(extent[3], top)), labels


def _draw_page_12(c: canvas.Canvas) -> None:
    """Draw page 12 (Step 10): strip the board end, continuity-check the plug and solder joints 30 to 34.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE12_CORES_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 11:",
        "All 34 underside joints are soldered; yellow, white and blue run around row 17 off the board; under a "
        "magnifier, red C12 (+12 V) has no stray strand near rows 11 or 13.",
    )
    layout: BoardLayout = BOARD_LAYOUT
    left_w: float = 270.0
    right_x: float = MARGIN + left_w + 6.0
    right_w: float = PAGE_W - MARGIN - right_x

    content_top: float = _draw_card(
        c, MARGIN, CONTENT_TOP, left_w, bottom, "1. Strip, check the plug and solder joints 30 to 34"
    )
    x: float = MARGIN + 8
    tw: float = left_w - 16
    y: float = _draw_note(
        c,
        x,
        content_top - 6,
        tw,
        "You need:",
        f"Board from Step 7 ({page_ref('solder-wires')}), crimped cable from Step 9 ({page_ref('cable')}), jacket "
        f"knife, steel rule, {CABLE.awg} AWG stripper, {CABLE.test_header} test header, multimeter, soldering iron "
        "and magnifier. Use cutters, stand, rosin-core solder, fume extraction, eye protection and braid.",
        "info",
        bottom=bottom + 6,
    )
    on_board: list[str] = [cn105_pin(core.pin).core for core in layout.cores if abs(core.lane) < MINI_BOARD.width / 2]
    off_board: list[CableCore] = [core for core in layout.cores if abs(core.lane) >= MINI_BOARD.width / 2]
    off_names: str = join_words([cn105_pin(core.pin).core for core in off_board])
    edge: str = BOARD_COLUMNS[-1]
    end_row: int = MINI_BOARD.rows
    red_row: int = split_hole(core_for_net("VIN", layout).hole)[1]
    strip_of_red: str = f"row {red_row}, {BOARD_COLUMNS[0]} to {BOARD_COLUMNS[4]}"
    order: str = join_words([f"{cn105_pin(core.pin).core} {core.hole}" for core in layout.cores])
    blue_core: CableCore = core_for_net("UNIT_RX", layout)
    blue_wire: PiWire = next(wire for wire in layout.pi_wires if wire.colour == "blue")
    probe_rests: tuple[str, ...] = seat_holes("BUCK.Vin", layout) + seat_holes("BUCK.5V", layout)
    steps: tuple[str, ...] = (
        "Keep the cable off the unit and the Pi wires taped. Disconnect all power. "
        f"At the board end, strip the jacket back {CABLE.jacket_strip:g} mm. Reject nicked insulation. "
        "Cut each core to its free length from "
        f"the jacket's end: {_page8_length_groups(layout)}. Strip each {CABLE.core_strip:g} mm, twist the strands and "
        f"tin them. Allow at least {CORE_MARGIN:g} mm of slack past the case's floor tie ({page_ref('assembly')}).",
        f"Check the plug before soldering: seen from the wire side, colours run "
        f"{', '.join(pin.core for pin in CN105_PINS)} from cavity 1. On continuity, probe each contact through the "
        f"{CABLE.test_header} test header (nothing else goes into the plug: a probe can spread its contacts) to its "
        "tinned core end: each beeps. Keep the five bare ends apart. Then probe every pair of contacts: none beeps.",
        "Remove the test header. Support the jacket so it cannot pull on a joint. "
        f"{capitalized(join_words(on_board))} lie on the board "
        f"between hole rows, clear of {join_words(list(probe_rests))} (probe holes at the unit). "
        f"{capitalized(off_names)} go round the row-{end_row} end, off the board, along the column-{edge} edge so "
        f"they never cross the screw beside row {end_row} or the +12 V strip ({strip_of_red}).",
        f"Push each core in from the top and solder underneath in this order: {order} (blue in {blue_core.hole}, not "
        f"{blue_wire.hole}, which holds the blue Pi wire). Keep insulation just above the board. Heat the pad and wire "
        "together, feed solder and let each joint cool before moving it. Pause after the red wire.",
        f"After red, look under a magnifier for stray strands reaching {stray_strand_holes(layout)}. A strand to "
        f"row {strip_of(hole_of('BUCK.5V', layout))[0]} puts 12 V on the Pi. A strand to row "
        f"{strip_of(hole_of('BUCK.En', layout))[0]} puts it on the buck's En ({page_ref('soldering')}). "
        f"Fix any fault before soldering {off_names}.",
        "Let the board cool. Gently tug each core. Under magnification, check all 34 underside joints and the "
        "16 module pads on top. "
        "Remove stray strands and clippings. Wick away any solder joining separate strips, then inspect again. "
        "Leave all power disconnected for the meter checks.",
    )
    y = _draw_steps(c, x, y - 11, tw, steps, gap=4.0, bottom=bottom + 6)
    cols: tuple[Column, ...] = (
        Column("Joint", 30.0),
        Column("CN105", 34.0),
        Column("Core", 58.0),
        Column("Hole", 30.0),
        Column("Free core", tw - 152.0),
    )
    joints_by_hole: dict[str, int] = {joint.hole: joint.number for joint in solder_joints(layout)}
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (
            str(joints_by_hole[core.hole]),
            f"{core.pin} ({cn105_pin(core.pin).signal})",
            Swatch(cn105_pin(core.pin).core_hex, cn105_pin(core.pin).core),
            core.hole,
            f"{core.free_length:g} mm",
        )
        for core in layout.cores
    )
    _draw_table(c, x, y - 6, cols, rows, bottom=bottom + 4)

    split_y: float = 388.0
    c_top: float = _draw_card(c, right_x, CONTENT_TOP, right_w, split_y, "2. The cores on the board (top side)")
    extent, labels = _page8_draw_cores(c, _PAGE8_CORE_VIEW, layout)
    _require_apart(labels, "Step 10 cores on the board")
    if extent[3] > c_top - 3 or extent[0] < right_x + 4 or extent[2] > right_x + right_w - 4:
        raise ValueError(f"Step 10 card 2: the drawing {extent} leaves its card.")
    _draw_paragraph(
        c,
        right_x + 8,
        extent[1] - 10,
        right_w - 16,
        f"Component side up: row 1 at the left, column {BOARD_COLUMNS[0]} at the bottom. "
        "Yellow row numbers hold a core.",
        bottom=split_y + 4,
    )

    u_card: float = _draw_card(c, right_x, split_y - 6, right_w, bottom, "3. Joints 30 to 34, seen from below")
    _draw_paragraph(
        c,
        right_x + 8,
        u_card - 12,
        right_w - 16,
        "Turned over left to right (row 1 on the right): joints 30 to 34 in dark ink; earlier joints 1 to 29 in grey.",
        bottom=bottom + 4,
    )
    _draw_board_underside(
        c,
        _PAGE12_CORES_UNDER_VIEW,
        layout,
        active_steps=frozenset({7}),
        done_steps=frozenset({1, 2, 3, 4, 5, 6}),
    )


PAGE13_CHECKS_KEY: str = "meter-checks"
PAGE9_ROW_BOTTOM: float = 450.0
PAGE9_TEXT_W: float = 205.0
PAGE9_VIEW: BoardView = BoardView(
    x=PAGE_W - MARGIN - 8.0 - MINI_BOARD.length / 2 * 2.18 * mm, y=571.0, scale=2.18 * mm, underside=False
)
PAGE9_COLUMNS: tuple[Column, ...] = (
    Column("", 22.0),
    Column("Where the probes go", 196.0),
    Column("Expect", 142.0),
    Column("If not, look for", 172.0),
)
PAGE9_STRIP_COLOUR: str = "#facc15"


def _page9_holes(text: str) -> list[str]:
    """List the board holes a sentence names, in order, each once.

    Args:
        text: A meter check's text.

    Returns:
        Hole names such as `C12`.

    """
    found: list[str] = []
    for hole in re.findall(r"\b[A-J](?:1[0-7]|[1-9])\b", text):
        if hole not in found:
            found.append(hole)
    return found


def _page9_test_holes() -> list[str]:
    """List every hole the meter checks name, in the order the checks name them.

    The resistance check is left out: it tests two of the level converter's joints, so a probe on the module's pin
    would bypass the joint.

    Returns:
        Hole names.

    """
    found: list[str] = []
    for check in METER_CHECKS:
        if check.name == "resistor":
            continue
        found += [hole for hole in _page9_holes(check.check) if hole not in found]
    return found


def _page9_alternatives(layout: BoardLayout) -> tuple[str, ...]:
    """Name, module by module, the labelled pin on the strip of each hole the checks use, where there is one.

    Args:
        layout: The board layout.

    Returns:
        One sentence per module.

    """
    sentences: list[str] = []
    for placement in (layout.buck, layout.level_converter):
        labels: dict[str, str] = {pad.key: pad.label for pad in placement.module.pads}
        holes_by_label: dict[str, list[str]] = {}
        for hole in _page9_test_holes():
            for pad_key, pad_hole in placement.holes:
                if pad_hole != hole and strip_of(pad_hole) == strip_of(hole):
                    holes_by_label.setdefault(labels[pad_key], []).append(hole)
        parts: list[str] = [
            f"{join_words(holes)} {'are' if len(holes) > 1 else 'is'} {label}"
            for label, holes in holes_by_label.items()
        ]
        if parts:
            sentences.append(f"{capitalized(placement.module.name)}: {', '.join(parts)}.")
    return tuple(sentences)


def _page9_draw_strips(c: canvas.Canvas, view: BoardView, layout: BoardLayout) -> list[tuple[int, str]]:
    """Tint each strip on which a hole the checks use can be probed at a labelled module pin instead.

    Args:
        c: ReportLab canvas.
        view: The component-side view the board was drawn in.
        layout: The board layout.

    Returns:
        The strips tinted, as `(row, 'A-E' or 'F-J')`.

    """
    strips: list[tuple[int, str]] = []
    for hole in _page9_test_holes():
        if probe_text(hole, layout) != hole and strip_of(hole) not in strips:
            strips.append(strip_of(hole))
    c.saveState()
    c.setFillColor(colors.HexColor(PAGE9_STRIP_COLOUR))
    c.setFillAlpha(0.38)
    for row, half in strips:
        first, last = (f"{BOARD_COLUMNS[0]}{row}", f"{BOARD_COLUMNS[4]}{row}")
        if half != "A-E":
            first, last = f"{BOARD_COLUMNS[5]}{row}", f"{BOARD_COLUMNS[-1]}{row}"
        x, low = _hole_point(view, first)
        _, high = _hole_point(view, last)
        r: float = 1.05 * view.scale
        c.roundRect(x - r, low - r, 2 * r, high - low + 2 * r, r, stroke=0, fill=1)
    c.restoreState()
    return strips


def _page9_intro_card(c: canvas.Canvas, layout: BoardLayout) -> None:
    """Draw card 1 of Step 11: what must be true before the checks, the meter's modes and where to probe.

    Args:
        c: ReportLab canvas.
        layout: The board layout.

    """
    bottom: float = PAGE9_ROW_BOTTOM
    content_top: float = _draw_card(
        c, MARGIN, CONTENT_TOP, PAGE_W - 2 * MARGIN, bottom, "1. Before you start, and where to probe"
    )
    x: float = MARGIN + 8
    width: float = PAGE9_TEXT_W
    wires: str = number_word(len(layout.pi_wires))
    resistance: str = next(check.key for check in METER_CHECKS if check.check.startswith("Resistance"))
    y: float = _draw_paragraph(c, x, content_top - 12, width, "Before you start:", font="Helvetica-Bold")
    y = _draw_steps(
        c,
        x,
        y,
        width,
        (
            f"All 34 joints are finished ({page_ref('soldering')}, {page_ref('solder-wires')}, "
            f"{page_ref('solder-cores')}).",
            "The cable is not plugged into the indoor unit.",
            f"The {wires} wires are off the Pi, ends taped ({page_ref('solder-wires')}); for K9 and K12 untape an "
            "end, probe, re-tape. Pin "
            + ", ".join(f"{wire.pin} {wire.colour}" for wire in sorted(layout.pi_wires, key=lambda item: item.pin))
            + ".",
        ),
        gap=1.6,
        bottom=bottom + 4,
        marker="bullet",
    )
    y = _draw_paragraph(
        c,
        x,
        y - 4,
        width,
        "Disconnect USB and the bench supply. Check on DC volts that the rails are discharged. Touch the tips "
        f"together on continuity to hear a beep. Follow each row. Use ohms for {resistance}. Diode mode reads "
        "a drop in volts or OL (open).",
        bottom=bottom + 4,
    )
    y = _draw_paragraph(
        c,
        x,
        y - 4,
        width,
        f"{PLUG_CONTACT_NOTE} Cavity n holds the core of CN105 pin n: "
        + ", ".join(f"{pin.pin} {pin.core}" for pin in CN105_PINS)
        + ".",
        bottom=bottom + 4,
    )
    y = _draw_paragraph(
        c,
        x,
        y - 4,
        width,
        "With no power, the top joint of a labelled module pin (tinted yellow) reads the same as its strip; with "
        f"power on, use only the empty holes {page_ref('install')} and {page_ref('commissioning')} name:",
        bottom=bottom + 4,
    )
    _draw_steps(c, x, y, width, _page9_alternatives(layout), gap=1.5, bottom=bottom + 3, marker="bullet")
    view: BoardView = PAGE9_VIEW
    extent, labels = _draw_board_top(c, view, layout, pills=True, routes=False)
    _require_apart(labels, "Step 11 test points")
    if extent[0] < x + width + 8 or extent[3] > content_top - 3 or extent[1] < bottom + 3:
        raise ValueError(f"Step 11 card 1: the board {extent} leaves its place; move PAGE9_VIEW.")
    _page9_draw_strips(c, view, layout)


def _page9_rows() -> tuple[tuple[TableCell, ...], ...]:
    """Build the table of the twelve checks from the model.

    Returns:
        One row per check: its key, where the probes go, what to expect and what a wrong reading means.

    """
    rows: list[tuple[TableCell, ...]] = []
    for check in METER_CHECKS:
        expect: str = f"{capitalized(check.expect)}."
        if check.worked_out:
            expect += " Worked out."
        rows.append((check.key, f"{check.check}.", expect, f"{capitalized(check.catches)}."))
    return tuple(rows)


def _draw_page_13(c: canvas.Canvas) -> None:
    """Draw page 13 (Step 11): what to have ready, where to probe, and all twelve meter checks before any power.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE13_CHECKS_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 12:",
        "All twelve checks K1 to K12 passed (cable unplugged, wires off Pi); fix any fault and repeat all twelve.",
    )
    _page9_intro_card(c, BOARD_LAYOUT)
    title: str = f"2. The {number_word(len(METER_CHECKS))} checks, in order"
    content_top: float = _draw_card(c, MARGIN, PAGE9_ROW_BOTTOM - 6, PAGE_W - 2 * MARGIN, bottom, title)
    x: float = MARGIN + 8
    table_bottom: float = _draw_table(
        c, x, content_top - 3.5, PAGE9_COLUMNS, _page9_rows(), leading=7.9, bottom=bottom + 4
    )
    worked: list[str] = [check.key for check in METER_CHECKS if check.worked_out]
    _draw_paragraph(
        c,
        x,
        table_bottom - 8.0,
        PAGE_W - 2 * MARGIN - 16,
        f"Worked out, not measured: the readings in {join_words(worked)} come from the modules' schematics. If any "
        "check fails, power nothing: fix the fault and do all twelve again.",
        leading=8.8,
        bottom=bottom + 2,
    )


PAGE14_ASSEMBLY_KEY: str = "assembly"
PAGE10_ROW_BOTTOM: float = 342.0
PAGE10_SCALE: float = 1.45 * mm
PAGE10_PLAN_X: float = MARGIN + 10.0 + CASE.length / 2 * PAGE10_SCALE
PAGE10_PLAN_Y: float = CONTENT_TOP - CARD_TITLE_H - 6.0 - CASE.width / 2 * PAGE10_SCALE
PAGE10_STUB: float = 8.0
PAGE10_SCREW_HEAD: float = 4.5
PAGE20_HEADER: HeaderDetail = HeaderDetail(x=MARGIN + 64.0, y=598.0, pitch=19.0, pairs=9, cut=MARGIN + 258.0)


def _page10_point(point: Point) -> Point:
    """Convert case mm to page points in the plan.

    Args:
        point: Case mm.

    Returns:
        Page coordinates.

    """
    return _case_point(PAGE10_PLAN_X, PAGE10_PLAN_Y, PAGE10_SCALE, point)


def _page10_screw(c: canvas.Canvas, centre: Point, scale: float) -> None:
    """Draw a screw head seen from above: a disc with a cross.

    Args:
        c: ReportLab canvas.
        centre: Page point.
        scale: Points per millimetre.

    """
    r: float = PAGE10_SCREW_HEAD / 2 * scale
    c.saveState()
    c.setFillColor(colors.HexColor("#94a3b8"))
    c.setStrokeColor(colors.HexColor(INK))
    c.setLineWidth(0.6)
    c.circle(centre[0], centre[1], r, stroke=1, fill=1)
    c.setLineWidth(0.8)
    c.line(centre[0] - 0.6 * r, centre[1], centre[0] + 0.6 * r, centre[1])
    c.line(centre[0], centre[1] - 0.6 * r, centre[0], centre[1] + 0.6 * r)
    c.restoreState()


def _page10_screw_points() -> tuple[Point, ...]:
    """List the case mm of the six screws: the Pi's four on its posts, then the board's two in its 3.2 mm holes.

    Returns:
        Case mm.

    """
    pi: tuple[Point, ...] = tuple(
        (sx * CASE.pi_post_x, CASE.pi_y + sy * CASE.pi_post_dy) for sx in (-1, 1) for sy in (-1, 1)
    )
    board: tuple[Point, ...] = tuple(board_to_case(point) for point in _mounting_holes()[0])
    return (*pi, *board)


def _page10_jacket_box() -> Box:
    """Give the jacket's outline in the plan, in case mm: from its end inside the tie to past the +X wall.

    Returns:
        `(x0, y0, x1, y1)`.

    """
    end_x: float = board_to_case(jacket_end())[0]
    return end_x, CASE.tie_y - CABLE.jacket / 2, CASE.length / 2 + PAGE10_STUB, CASE.tie_y + CABLE.jacket / 2


def _page10_tie_box() -> Box:
    """Give the tie's outline in the plan, in case mm: across the jacket, from one floor slot to the other.

    Returns:
        `(x0, y0, x1, y1)`.

    """
    return (
        CASE.tie_x - CABLE_TIE_WIDTH / 2,
        CASE.tie_y - CASE.tie_span / 2,
        CASE.tie_x + CABLE_TIE_WIDTH / 2,
        CASE.tie_y + CASE.tie_span / 2,
    )


def _page10_rect(c: canvas.Canvas, box: Box, fill: str, stroke: str | None) -> None:
    """Draw a case-mm box in the plan.

    Args:
        c: ReportLab canvas.
        box: `(x0, y0, x1, y1)` in case mm.
        fill: Fill colour.
        stroke: Outline colour, or None for none.

    """
    low: Point = _page10_point((box[0], box[1]))
    high: Point = _page10_point((box[2], box[3]))
    c.saveState()
    c.setFillColor(colors.HexColor(fill))
    if stroke is not None:
        c.setStrokeColor(colors.HexColor(stroke))
        c.setLineWidth(0.6)
    c.rect(low[0], low[1], high[0] - low[0], high[1] - low[1], stroke=1 if stroke else 0, fill=1)
    c.restoreState()


def _page10_zoom_box(detail: HeaderDetail) -> Box:
    """Give the outline, in case mm, of the header pins that Step 18 enlarges.

    Args:
        detail: The enlargement.

    Returns:
        `(x0, y0, x1, y1)`.

    """
    first: Point = header_pin_mm(1)
    last: Point = header_pin_mm(2 * detail.pairs)
    margin: float = HEADER_PITCH * 0.7
    return first[0] - margin, first[1] - margin, last[0] + margin, last[1] + margin


def _page10_plan(c: canvas.Canvas, layout: BoardLayout) -> Box:
    """Draw the case from above with the Pi, the board, the screws, the cable, its tie, the cores and the wires.

    Args:
        c: ReportLab canvas.
        layout: The board layout.

    Returns:
        The drawing's extent, the jacket and its labels included.

    """
    s: float = PAGE10_SCALE
    extent: Box = _draw_case_plan(c, PAGE10_PLAN_X, PAGE10_PLAN_Y, s, labels=False, board=False)
    board_centre: Point = _page10_point((0.0, CASE.board_y))
    _draw_board_top(c, BoardView(board_centre[0], board_centre[1], s, False), layout, pills=False, routes=False)
    for point in _page10_screw_points():
        _page10_screw(c, _page10_point(point), s)
    for core in layout.cores:
        route: tuple[Point, ...] = tuple(_page10_point(board_to_case(point)) for point in core_route(core))
        _draw_route(c, route, cn105_pin(core.pin).core_hex, 0.9)
    _page10_rect(c, _page10_jacket_box(), "#111827", None)
    _page10_rect(c, _page10_tie_box(), "#f1f5f9", "#334155")
    pitch: float = HEADER_PITCH * s
    # The wires are not on the Pi yet: each ends in its taped female housing short of the header, and a ring in its
    # colour marks the pin it goes on at Step 18.
    for wire in layout.pi_wires:
        route: tuple[Point, ...] = pi_wire_route(wire)
        end: Point = taped_end(wire)
        _draw_route(c, tuple(_page10_point(point) for point in (*route[:-1], end)), wire.colour_hex, 1.1)
        end_x, end_y = _page10_point(end)
        side: float = PAGE14_TAPE * s
        c.saveState()
        c.setFillColor(colors.HexColor(PAGE14_TAPE_FILL))
        c.setStrokeColor(colors.HexColor(wire.colour_hex))
        c.setLineWidth(0.8)
        c.rect(end_x - side / 2, end_y - side / 2, side, side, stroke=1, fill=1)
        c.restoreState()
    for wire in layout.pi_wires:
        pin_x, pin_y = _page10_point(header_pin_mm(wire.pin))
        c.saveState()
        c.setStrokeColor(colors.HexColor(wire.colour_hex))
        c.setLineWidth(0.9)
        c.circle(pin_x, pin_y, 0.34 * pitch, stroke=1, fill=0)
        c.restoreState()
    zoom: Box = _page10_zoom_box(PAGE20_HEADER)
    low, high = _page10_point((zoom[0], zoom[1])), _page10_point((zoom[2], zoom[3]))
    c.saveState()
    c.setStrokeColor(colors.HexColor(STOP))
    c.setLineWidth(0.8)
    c.setDash(2, 1.5)
    c.rect(low[0], low[1], high[0] - low[0], high[1] - low[1], stroke=1, fill=0)
    c.restoreState()
    size: float = LABEL_SIZE
    labels: list[tuple[str, Box]] = []
    pin_1: Point = _page10_point(header_pin_mm(1))
    inside: float = (CASE.length / 2 - CASE.wall + MINI_BOARD.length / 2) / 2
    for text, centre in (
        ("pin 1", (pin_1[0], low[1] - size - 1.5)),
        ("row 1", (_page10_point((-inside, CASE.board_y))[0], board_centre[1] - size * 0.36)),
        (f"row {MINI_BOARD.rows}", (_page10_point((inside, CASE.board_y))[0], board_centre[1] - size * 0.36)),
    ):
        width: float = _text(
            c, centre[0], centre[1], text, "Helvetica-Bold", size, STOP if text == "pin 1" else INK, "centre"
        )
        labels.append((text, (centre[0] - width / 2, centre[1] - 1.5, centre[0] + width / 2, centre[1] + size)))
    jacket: Box = _page10_jacket_box()
    wall_x: float = _page10_point((CASE.length / 2, 0.0))[0]
    outer_x, under_y = _page10_point((jacket[2], jacket[1]))
    caption: str = "to CN105"
    caption_x: float = (wall_x + outer_x) / 2
    caption_y: float = under_y - size - 1.5
    caption_w: float = _text(c, caption_x, caption_y, caption, "Helvetica-Bold", size, INK, "centre")
    if caption_x - caption_w / 2 < wall_x + 0.5:
        raise ValueError("Step 12 plan: the jacket's caption runs into the wall; lengthen PAGE10_STUB.")
    labels.append((caption, (caption_x - caption_w / 2, caption_y - 1.5, caption_x + caption_w / 2, under_y)))
    _require_apart(labels, "Step 12 plan labels")
    return extent[0], extent[1], max(extent[2], outer_x), extent[3]


# The meter checks done again once the board is in the case, before first power (the cold read of round 3): bending
# the cores round the row-17 end and driving the screws can bridge the strips beside +12 V or break a ground joint.
PAGE14_RECHECKS: tuple[str, ...] = (
    "cable",
    "contact-pairs",
    "12v-to-5v",
    "12v-to-en",
    "pi-supply",
    "logic-isolation",
    "ground",
)
PAGE14_TAPE: float = 2.2
PAGE14_TAPE_FILL: str = "#fde68a"
# Where page 14 parks the taped ends, in mm above the header's edge row: wires to even pins in one row, wires to odd
# pins in a second row nearer the board, so that no two ends meet.
PAGE14_PARK_EVEN: float = 2.7
PAGE14_PARK_ODD: float = 5.1


def taped_end(wire: PiWire) -> Point:
    """Give where a Pi wire's taped female end lies on page 14: above its pin, between the board and the header.

    Args:
        wire: The wire.

    Returns:
        Case mm: the pin's X, and a Y above the header's edge row.

    """
    pin_x: float = header_pin_mm(wire.pin)[0]
    edge_row_y: float = header_pin_mm(2)[1]
    return pin_x, edge_row_y + (PAGE14_PARK_EVEN if wire.pin % 2 == 0 else PAGE14_PARK_ODD)


def _page10_legend_symbol(c: canvas.Canvas, kind: str, x: float, y: float) -> None:
    """Draw one symbol of the plan's legend, centred on a point.

    Args:
        c: ReportLab canvas.
        kind: `pi`, `screw`, `board`, `cable`, `cores`, `wire`, `boss` or `zoom`.
        x: Centre x.
        y: Centre y.

    Raises:
        ValueError: If the kind is unknown.

    """
    c.saveState()
    if kind == "pi":
        c.setFillColor(colors.HexColor("#dcfce7"))
        c.setStrokeColor(colors.HexColor("#15803d"))
        c.setLineWidth(0.6)
        c.rect(x - 7, y - 4.5, 14, 9, stroke=1, fill=1)
    elif kind == "screw":
        _page10_screw(c, (x, y), 10.0 / PAGE10_SCREW_HEAD)
    elif kind == "board":
        c.setFillColor(colors.HexColor(BOARD_FILL))
        c.roundRect(x - 7, y - 4.5, 14, 9, 1.5, stroke=0, fill=1)
    elif kind == "cable":
        c.setFillColor(colors.HexColor("#111827"))
        c.rect(x - 7, y - 2.5, 14, 5, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#f1f5f9"))
        c.setStrokeColor(colors.HexColor("#334155"))
        c.setLineWidth(0.6)
        c.rect(x - 1.5, y - 5, 3, 10, stroke=1, fill=1)
    elif kind == "cores":
        for index, pin in enumerate(CN105_PINS):
            _draw_route(c, ((x - 7, y + 4 - index * 2), (x + 7, y + 4 - index * 2)), pin.core_hex, 0.8)
    elif kind == "wire":
        wire: PiWire = wire_for_net("PI_TX")
        _draw_route(c, ((x - 8, y - 3), (x - 1, y + 1)), wire.colour_hex, 1.1)
        c.setFillColor(colors.HexColor(PAGE14_TAPE_FILL))
        c.setStrokeColor(colors.HexColor(wire.colour_hex))
        c.setLineWidth(0.8)
        c.rect(x - 3.5, y - 1.5, 5, 5, stroke=1, fill=1)
        c.setLineWidth(0.9)
        c.circle(x + 6, y + 4.5, 2.6, stroke=1, fill=0)
    elif kind == "boss":
        _draw_post(c, (x, y), CASE.lid_boss_diameter, 12.0 / CASE.lid_boss_diameter, True, LID_BOSS_FILL)
    elif kind == "zoom":
        c.setStrokeColor(colors.HexColor(STOP))
        c.setLineWidth(0.8)
        c.setDash(2, 1.5)
        c.rect(x - 7, y - 4, 14, 8, stroke=1, fill=0)
    else:
        c.restoreState()
        raise ValueError(f"Unknown legend symbol {kind!r}")
    c.restoreState()


def _page10_legend() -> tuple[tuple[str, str], ...]:
    """Write the plan's legend.

    Returns:
        `(kind, text)` pairs; the kind picks the symbol.

    """
    pi_screws: Screw = next(screw for screw in CASE_SCREWS if "Pi" in screw.holds)
    board_screws: Screw = next(screw for screw in CASE_SCREWS if "board" in screw.holds)
    lid_screws: Screw = next(screw for screw in CASE_SCREWS if "lid" in screw.holds)
    return (
        ("pi", f"{PI_BOARD.model}."),
        (
            "screw",
            f"{pi_screws.size} screw: {number_word(pi_screws.count)} in the Pi, {number_word(board_screws.count)} "
            "in the board.",
        ),
        ("board", "Interface board, over its two screw posts and four rests."),
        ("cable", "Cable jacket, and the tie round it between the two floor slots."),
        ("cores", "Cable cores, from the jacket's end to their holes."),
        (
            "wire",
            f"Wire to the Pi, its female end taped (square), not on the Pi; the ring marks the pin it goes on at "
            f"{page_ref('wires-on')}.",
        ),
        ("boss", f"Lid screw boss, for one of the {number_word(lid_screws.count)} {lid_screws.size} screws."),
        ("zoom", f"The end of the header that {page_ref('wires-on')} enlarges."),
    )


def _page14_ground_checks(c: canvas.Canvas, y: float, bottom: float) -> None:
    """Show the shared return and the rails to check with the case assembled.

    Args:
        c: ReportLab canvas.
        y: Top of the table below the parts list.
        bottom: Lower edge of the card.

    """
    return_core: CableCore = core_for_net("GND")
    ground: str = wire_for_net("GND").hole
    module_grounds: tuple[str, ...] = tuple(hole_of(pin) for pin in ("BUCK.GND", "LLC.GND_LV", "LLC.GND_HV"))
    rails: tuple[str, ...] = (
        core_for_net("VIN").hole,
        core_for_net("5V_HV").hole,
        wire_for_net("5V_PI").hole,
        wire_for_net("3V3").hole,
    )
    under: float = _draw_table(
        c,
        MARGIN + 8,
        y,
        (Column(f"Black tip on {ground}", 103), Column("Continuity", 75)),
        (
            (f"Plug {return_core.pin}, {return_core.hole}, " + ", ".join(module_grounds), "Each beeps"),
            (", ".join(rails), "No steady beep"),
        ),
        size=8,
        bottom=bottom + 4,
    )
    under = _draw_paragraph(
        c,
        MARGIN + 8,
        under - 12,
        178,
        "After mounting, keep power off. Touch the red tip to each point. A capacitor can cause a "
        "brief chirp. Stop for sustained low resistance on any supply or a broken ground.",
        size=8,
        bottom=bottom + 4,
    )
    _draw_paragraph(c, MARGIN + 8, under - 2, 178, "[ ] Mounted checks passed     Initials ______", bottom=bottom + 4)


def _page14_plug_checks(c: canvas.Canvas, x: float, y: float, width: float) -> None:
    """Keep the pin map and bridge tests beside the assembled board during the recheck.

    Args:
        c: ReportLab canvas.
        x: Left edge of the legend.
        y: Top of the table.
        width: Width of the legend.

    """
    pins: str = ", ".join(f"{core.pin}-{core.hole}" for core in sorted(BOARD_LAYOUT.cores, key=lambda core: core.pin))
    vin: str = core_for_net("VIN").hole
    lv: str = wire_for_net("3V3").hole
    rx: str = wire_for_net("PI_RX").hole
    _draw_table(
        c,
        x,
        y,
        (Column("Red tip first", width - 52), Column("Expect", 52)),
        (
            (pins, "Each beeps"),
            ("All 10 plug pairs, lower pin first", "No steady beep"),
            (f"{vin}-{wire_for_net('5V_PI').hole}, {vin}-{hole_of('BUCK.En')}", "No beep"),
            (f"{lv}-{core_for_net('5V_HV').hole}, {wire_for_net('PI_TX').hole}-{rx}, {rx}-{lv}", "No beep"),
        ),
        bottom=PAGE10_ROW_BOTTOM + 5,
    )


def _draw_page_14(c: canvas.Canvas) -> None:
    """Draw page 14 (Step 12): mount the Pi, the interface board and the cable tie inside the case.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE14_ASSEMBLY_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 13:",
        "Pi (SD card in, Pin 1 marked) and board are screwed snug, tie grips jacket, lid is off, seven wires taped, "
        f"and {join_words([meter_check(name).key for name in PAGE14_RECHECKS])} passed again.",
    )
    layout: BoardLayout = BOARD_LAYOUT
    content_top: float = _draw_card(
        c, MARGIN, CONTENT_TOP, PAGE_W - 2 * MARGIN, PAGE10_ROW_BOTTOM, "1. The case from above, everything in place"
    )
    extent: Box = _page10_plan(c, layout)
    if extent[3] > content_top - 3 or extent[1] < PAGE10_ROW_BOTTOM + 4 or extent[0] < MARGIN + 4:
        raise ValueError(f"Step 12 card 1: the plan {extent} leaves its card.")
    legend_x: float = extent[2] + 14
    legend_w: float = PAGE_W - MARGIN - 8 - legend_x
    y: float = _draw_paragraph(
        c,
        legend_x,
        content_top - 14,
        legend_w,
        f"Drawn at {round(PAGE10_SCALE / mm, 2):g} x actual size, from above, the lid off.",
        font="Helvetica-Bold",
    )
    symbol_w: float = 18.0
    for kind, text in _page10_legend():
        y -= 5
        _page10_legend_symbol(c, kind, legend_x + symbol_w / 2 - 2, y + 2.6)
        y = _draw_paragraph(c, legend_x + symbol_w + 2, y, legend_w - symbol_w - 2, text, bottom=PAGE10_ROW_BOTTOM + 4)
    _page14_plug_checks(c, legend_x, y - 7, legend_w)

    left_w: float = 194.0
    need_top: float = _draw_card(c, MARGIN, PAGE10_ROW_BOTTOM - 6, left_w, bottom, "2. You need for Step 12")
    pi_screws: Screw = next(screw for screw in CASE_SCREWS if "Pi" in screw.holds)
    board_screws: Screw = next(screw for screw in CASE_SCREWS if "board" in screw.holds)
    lid_screws: Screw = next(screw for screw in CASE_SCREWS if "lid" in screw.holds)
    needs: tuple[str, ...] = (
        f"Tapped base from Step 4 ({page_ref('case-print')}); keep the lid and its "
        f"{number_word(lid_screws.count)} {lid_screws.size} screws aside: the lid goes on last "
        f"({page_ref('commissioning')}).",
        f"{PI_BOARD.model} with its flashed microSD card in ({page_ref('pi-setup')}).",
        f"Tested board and cable assembly ({page_ref('meter-checks')}).",
        f"Six {pi_screws.size} screws ({number_word(pi_screws.count)} Pi, {number_word(board_screws.count)} board).",
        f"One nylon cable tie (no wider than {CABLE_TIE_WIDTH:g} mm, {CABLE_TIE_MIN_LENGTH:g} mm or longer).",
        f"Paint, M2.5 screwdriver, flush cutters, multimeter and {CABLE.test_header} test header.",
    )
    under: float = _draw_steps(
        c, MARGIN + 8, need_top - 12, left_w - 16, needs, gap=2.5, bottom=bottom + 4, marker="bullet"
    )
    _page14_ground_checks(c, under - 5, bottom)

    rx: float = MARGIN + left_w + 6.0
    rw: float = PAGE_W - MARGIN - rx
    s_top: float = _draw_card(c, rx, PAGE10_ROW_BOTTOM - 6, rw, bottom, "3. Order of assembly")
    wires: str = number_word(len(layout.pi_wires))
    along: list[str] = [cn105_pin(core.pin).core for core in layout.cores if core.lane < 0]
    around: list[str] = [cn105_pin(core.pin).core for core in layout.cores if core.lane > 0]
    first, last, j = BOARD_COLUMNS[0], MINI_BOARD.rows, BOARD_COLUMNS[-1]
    sy: float = _draw_steps(
        c,
        rx + 8,
        s_top - 12,
        rw - 16,
        (
            "Find pin 1 under the Pi (its pad is square, at the microSD-card end) and put a dot of paint on the "
            "board beside it, on top, not on the pin. Put the Pi, with its card from "
            f"{page_ref('pi-setup')}, on its four posts: header towards "
            f"the board, pin 1 at the left, sockets towards the closed wall. "
            f"{capitalized(number_word(pi_screws.count))} {pi_screws.size} screws, snug.",
            "Lift the base and thread the cable tie down through the floor slot farther from the Pi, along the groove "
            "underneath and up through the other slot. Leave it open, its head inside, away from the Pi.",
            f"Put the board on its posts and rests, parts up: row 1 at the left, column {first} towards the Pi. "
            f"{capitalized(number_word(board_screws.count))} {board_screws.size} screws through the "
            f"{MINI_BOARD.center_hole_diameter:g} mm holes beside rows 1 and {last}.",
            f"Lay the cable into the wall slot from above (its {CABLE.jacket:g} mm jacket in the "
            f"{CASE.cable_slot_width:g} mm slot), the jacket's end just inside the tie. Close the tie round the "
            "jacket, pull it tight and cut its tail off.",
            f"Lay the cores as drawn: {join_words(along)} along the board; {join_words(around)} round the row-{last} "
            f"end, clear of the screw head, and along the column-{j} edge, one above another in the "
            f"{j_edge_gap():.1f} mm gap to the wall. The {wires} wires leave column {first} towards the header.",
            f"With the cable still unplugged, do {join_words([meter_check(name).key for name in PAGE14_RECHECKS])} "
            "again. Use the test header. Check each core to its hole and every contact pair for shorts. "
            f"If one fails, fix it and do all {number_word(len(METER_CHECKS))} again.",
            "Check for stray strands, pinched insulation and screws touching wires. Use both tables. "
            "If gently moving the cable changes continuity, stop and repair the joint.",
        ),
        gap=1.5,
        bottom=bottom + 6,
    )
    _draw_note(
        c,
        rx + 8,
        sy - 3,
        rw - 16,
        "Leave the wires off the Pi.",
        f"Keep all {wires} ends taped through the buck test. Only the power pair goes on for Step 14.",
        "stop",
        bottom=bottom + 4,
    )


PAGE15_BENCH_SUPPLY_KEY: str = "bench-supply"
_BENCH_WIDTH: float = PAGE_W - 2 * MARGIN
_BENCH_VOLTS: str = "12.0 V DC"
_BENCH_POWER: tuple[CableCore, CableCore] = (core_for_net("VIN"), core_for_net("GND"))


def _page15_bench_inputs() -> str:
    """Name the two bench connections and the unused contacts."""
    red, black = _BENCH_POWER
    return (
        f"Connect +12 V to pin {red.pin} ({cn105_pin(red.pin).core}, {red.hole}) and return to pin "
        f"{black.pin} ({cn105_pin(black.pin).core}, {black.hole}). Insulate pins 3 to 5 separately. "
        "Leave them unconnected."
    )


def _page15_probe_map(c: canvas.Canvas, x: float, top: float, width: float) -> None:
    """Ring the two empty strips for the unloaded output check.

    Args:
        c: ReportLab canvas.
        x: Card left edge.
        top: Top of the drawing area.
        width: Width of the card.

    """
    view: BoardView = BoardView(x + width / 2, top - 88, 1.45 * mm, False)
    _draw_board_top(c, view, pills=False, routes=False)
    for index, (terminal, label, colour) in enumerate(
        ((PROBE_GROUND, "Black, ground", INK), ("BUCK.5V", "Red, buck output", STOP))
    ):
        holes: tuple[str, ...] = seat_holes(terminal, BOARD_LAYOUT)
        y: float = top - 183 - index * 16
        c.saveState()
        c.setFillColor(colors.HexColor("#ffffff"))
        c.setStrokeColor(colors.HexColor(colour))
        c.setLineWidth(1.4)
        for hole in holes:
            c.circle(*_hole_point(view, hole), 2.7, stroke=1, fill=1)
        c.circle(x + 26, y + 3, 3, stroke=1, fill=1)
        c.restoreState()
        _text(c, x + 36, y, f"{label} in {either(holes)}", "Helvetica-Bold", 8.5, colour)


def _draw_page_15(c: canvas.Canvas) -> None:
    """Draw Step 13, first power from an isolated source with the Pi disconnected.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE15_BENCH_SUPPLY_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 14:",
        "The supply held its voltage, the buck passed, output is OFF and both rails have discharged. "
        "CN105 and USB are still disconnected.",
    )
    width: float = _BENCH_WIDTH
    x: float = MARGIN + 10
    top: float = _draw_card(c, MARGIN, CONTENT_TOP, width, 613, "1. You need for Step 13")
    y: float = _draw_paragraph(
        c,
        x,
        top - 16,
        width - 20,
        f"Open case with the {number_word(len(BOARD_LAYOUT.pi_wires))} Pi wires taped off, "
        f"{CABLE.test_header} test header, isolated current-limited bench supply, insulated test leads, "
        "multimeter, tape and a pen. Work on a dry insulating surface. Leave protective earth intact on all equipment.",
        size=8.5,
    )
    _draw_note(
        c,
        x,
        y - 2,
        width - 20,
        "Bench only.",
        f"The red core is still continuous for measurement before fitting {FUSE_NAME}. Keep the plug "
        "away from CN105 and leave USB disconnected. Never use the indoor unit as a test supply.",
        "stop",
        size=8.2,
        bottom=618,
    )
    left: float = 293
    top = _draw_card(c, MARGIN, 607, left, 346, "2. Identify the test header tails with power off")
    y = _draw_paragraph(
        c,
        x,
        top - 15,
        left - 20,
        f"Mate only the {CABLE.test_header} to the cable plug. Trace each metal tail to its board hole "
        "on continuity. The table gives electrical connections. The view from the mating face reverses "
        "left and right.",
        size=9,
    )
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (
            str(core.pin),
            Swatch(cn105_pin(core.pin).core_hex, cn105_pin(core.pin).core),
            core.hole,
            {1: "+12 V", 2: "Return"}.get(core.pin, "Isolate"),
        )
        for core in sorted(BOARD_LAYOUT.cores, key=lambda core: core.pin)
    )
    under: float = _draw_table(
        c,
        x,
        y - 4,
        (Column("Tail", 39), Column("Cable core", 84), Column("Hole", 50), Column("Supply lead", 100)),
        rows,
        size=9.3,
        leading=12,
        bottom=350,
    )
    _draw_paragraph(
        c,
        x,
        under - 14,
        left - 20,
        "Mark the two supply tails. Unplug the header, secure insulated leads to those two tails only, "
        "and insulate the others individually. Refit the header and verify both lead ends against the "
        "holes again. No sustained beep between the leads. Keep the leads clear of the adjacent metal tails. "
        "Do not hold loose probes to the header while it has power.",
        size=9,
        bottom=352,
    )
    right: float = MARGIN + left + 6
    right_w: float = width - left - 6
    top = _draw_card(c, right, 607, right_w, 346, "3. Probe holes on the component side")
    _page15_probe_map(c, right, top, right_w)
    _text(c, right + right_w / 2, 358, "Column A faces the Pi. Row 1 is on the left.", "Helvetica", 8, MUTED, "centre")
    top = _draw_card(c, MARGIN, 340, width, bottom, "4. Check the buck converter without the Pi")
    y = _draw_steps(
        c,
        x,
        top - 16,
        width - 20,
        (
            "Confirm isolated outputs in the supply manual. With all gear unplugged and discharged, check from "
            "the supply's negative output to its earth terminal if present. Stop for a low-resistance path. "
            "An open reading alone cannot prove isolation.",
            f"Set {_BENCH_VOLTS} and a low current limit for the unloaded converter. With the supply separate, "
            "check its polarity and setting on DC volts. Turn the output OFF and wait for it to discharge.",
            _page15_bench_inputs(),
            "Keep the meter on DC volts. Seat its tips in the empty holes shown above before applying power. "
            "Secure them so they cannot slip onto the adjacent 12 V strip. Keep the taped Pi ends clear.",
            f"Enable the output. Check the supply settles at {_BENCH_VOLTS} in constant-voltage mode. Read the "
            f"buck output. Expect {FIRST_POWER_READINGS[1].expect}. The unit's 5 V and data lines have no source here.",
            f"Turn the output OFF. Wait for the supply and meter to read below {DEAD_READING:g} V before removing "
            "either probe. Disconnect the supply leads from the supply.",
        ),
        size=9,
        gap=5,
        bottom=bottom + 5,
    )
    under = _draw_note(
        c,
        x,
        y - 2,
        width - 20,
        "Stop and switch off",
        "if the current limit persists, the voltage is wrong or anything heats up. Find the fault with the "
        "power removed. Never raise the limit to force a start.",
        "stop",
        size=8.4,
        bottom=bottom + 5,
    )
    _draw_table(
        c,
        x,
        under - 10,
        (
            Column("Supply setting", 132),
            Column("Current limit", 132),
            Column("Settled input current", 132),
            Column("Buck output", 132),
        ),
        (("________ V", "________ mA", "________ mA", "________ V"),),
        size=8.4,
        bottom=bottom + 6,
    )


PAGE16_BENCH_LOAD_KEY: str = "bench-load"


def _page16_power_map(c: canvas.Canvas, y: float) -> None:
    """Mark only the two supply wires and the two free test pins used on the bench.

    Args:
        c: ReportLab canvas.
        y: Baseline of the first pin row.

    """
    detail: HeaderDetail = HeaderDetail(x=MARGIN + 62, y=y, pitch=20, pairs=8, cut=MARGIN + 216)
    power, _, ground = pi_pin_checks()
    marks: tuple[tuple[int, str], ...] = tuple((check.pin, pi_wire(check.pin).colour_hex) for check in (power, ground))
    _draw_pi_header_detail(c, detail, marks, (power.twin, ground.twin))
    _text(c, MARGIN + 52, y + 51, "Edge towards the interface board", "Helvetica-Bold", 8.4, TEAL)
    _text(c, MARGIN + 52, y - 34, "Pin 1 dot at the microSD end (left)", "Helvetica-Bold", 8.4, TEAL)
    _text(c, MARGIN + 52, y - 49, "Solid = wire     Ring = free test pin", "Helvetica", 8.2, MUTED)


def _page16_power_steps() -> tuple[str, ...]:
    """Give the exact jumper, continuity and voltage checks for the isolated load test."""
    power, _, ground = pi_pin_checks()
    return (
        f"Supply disconnected and both rails discharged. Fit only {pi_wire(ground.pin).colour} ground on "
        f"pin {ground.pin}, then {pi_wire(power.pin).colour} 5 V on pin {power.pin}. Keep the other five "
        "wire ends taped off.",
        f"Check continuity from {ground.hole} to pin {ground.twin} and {power.hole} to pin {power.twin}. "
        "Both must beep. Check both colours against the drawing.",
        f"Switch to DC volts. Secure insulated probes on the free pins, black on pin {ground.twin} and "
        f"red on pin {power.twin}. Keep adjacent pins clear.",
    )


def _page16_shutdown() -> str:
    """Describe a clean bench shutdown and removal of both jumpers."""
    power, _, ground = pi_pin_checks()
    return (
        f"From your computer run {command('shutdown').text} and wait {POWEROFF_WAIT:g} s. Turn the output OFF. "
        f"Once both rails read below {DEAD_READING:g} V, disconnect the supply, recorder and probes. "
        f"Pull off pin {power.pin}'s housing, then pin {ground.pin}'s. Tape both ends."
    )


def _page16_log(c: canvas.Canvas, top: float, bottom: float) -> None:
    """Leave space for sustained input current, transient measurements and delivered voltage.

    Args:
        c: ReportLab canvas.
        top: Top of table.
        bottom: Bottom of the available area.

    """
    _draw_table(
        c,
        MARGIN + 10,
        top,
        (
            Column("12 V input", 122),
            Column("Steady (mA)", 92),
            Column("Peak (mA)", 84),
            Column("Pulse width (ms)", 115),
            Column("Pi minimum (V)", 115),
        ),
        tuple(
            (phase, "________", "________", "________", "________")
            for phase in ("Cold start", "Idle and Wi-Fi transfer")
        ),
        size=8.5,
        bottom=bottom,
    )


def _draw_page_16(c: canvas.Canvas) -> None:
    """Draw Step 14, recording the input current and the voltage delivered to the Pi.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE16_BENCH_LOAD_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 15:",
        "Both traces and the voltage at the Pi are recorded. No resets, current clipping or voltage dips. "
        "All equipment is disconnected, all seven ends taped and the cable plug free.",
    )
    x: float = MARGIN + 10
    w: float = _BENCH_WIDTH - 20
    top: float = _draw_card(c, MARGIN, CONTENT_TOP, _BENCH_WIDTH, 627, "1. You need for Step 14")
    _draw_paragraph(
        c,
        x,
        top - 16,
        w,
        f"Open controller with the configured Pi, {CABLE.test_header} with insulated leads, isolated current-limited "
        "12 V supply, multimeter, insulated clips, tape, computer on the same Wi-Fi and a recorder fast enough to "
        "resolve current pulses and voltage dips. Use a logging supply or a DC current probe and scope for current. "
        "Keep CN105 and USB disconnected. Check the recorder and probes for earth paths. A scope ground clip can "
        "earth the circuit. Use isolated inputs as needed. Never lift protective earth.",
        size=9,
        bottom=633,
    )
    top = _draw_card(c, MARGIN, 621, _BENCH_WIDTH, 463, "2. Connect only the two power wires")
    _page16_power_map(c, top - 69)
    _draw_steps(c, MARGIN + 235, top - 17, _BENCH_WIDTH - 245, _page16_power_steps(), size=8.6, gap=6, bottom=469)
    top = _draw_card(c, MARGIN, 457, _BENCH_WIDTH, 205, "3. Capture a cold start, then exercise Wi-Fi")
    y: float = _draw_steps(
        c,
        x,
        top - 17,
        w,
        (
            f"Set {_BENCH_VOLTS} with the output OFF. Select a current limit suitable for this load and within "
            f"all lead and connector ratings. {_page15_bench_inputs()}",
            "Record input current. If using a probe, zero it before clamping it round the "
            "positive lead alone. Record voltage at the free Pi pins. Arm both channels before power rises. "
            "Save the whole pulse shape, including the time scale. "
            "A meter's average can hide a short peak.",
            f"Enable the supply. Watch the 5 V rail at the Pi. After it rises, it should stay at "
            f"{RUNNING_READINGS[1].expect}. Capture the first input surge, boot and Wi-Fi association. "
            "Record the supply rise time. "
            "Record the settled idle current once the Pi is reachable.",
            f"Replace <pi> with the Pi's name. Run ssh {PI_USER}@<pi> from your computer. Check "
            f"{command('cores').text} prints 1. Transfer a file over Wi-Fi and record the largest pulses. "
            "Exit the SSH session. No indoor unit reply is expected.",
            _page16_shutdown(),
        ),
        size=9.2,
        gap=8,
        bottom=211,
    )
    _draw_note(
        c,
        x,
        y - 3,
        w,
        "Stop on a reset, voltage dip or current limiting.",
        "Turn off immediately for a fault. A clipped peak or a deliberately slowed rise cannot establish the "
        "inrush at CN105. Check the setup and repeat only when the cause is understood.",
        "stop",
        size=8.3,
        bottom=211,
    )
    top = _draw_card(c, MARGIN, 199, _BENCH_WIDTH, bottom, "4. Keep the traces and write down the worst readings")
    _page16_log(c, top - 8, bottom + 6)
    _draw_paragraph(
        c,
        x,
        top - 77,
        w,
        "Supply limit ________ mA     Input rise time ________ ms     Trace file ____________________________"
        "     Date _______________",
        size=8.5,
        bottom=bottom + 6,
    )


PAGE17_FUSE_KEY: str = "fuse"


def _page17_fuse_path(c: canvas.Canvas, top: float) -> None:
    """Draw the series connection and distinguish the unprotected length.

    Args:
        c: ReportLab canvas.
        top: Top of the available area.

    """
    red, black = _BENCH_POWER
    left: float = MARGIN + 10
    right: float = PAGE_W - MARGIN - 10
    y: float = top - 40
    first: float = left + 76
    last: float = right - 62
    _draw_route(c, ((first, y), (last, y)), cn105_pin(red.pin).core_hex, 3)
    _draw_route(c, ((first, y - 33), (last, y - 33)), cn105_pin(black.pin).core_hex, 2)
    for row, core in enumerate((red, black)):
        baseline: float = y - 33 * row - 3
        _text(c, first - 7, baseline, f"CN105 pin {core.pin}", "Helvetica-Bold", 8.5, INK, "right")
        _text(c, last + 7, baseline, f"to {core.hole}", "Helvetica-Bold", 8.5, INK)
    for centre, span, label, fill in (
        (first + 58, 38, "Joint", MUTED),
        (first + 131, 84, f"{FUSE_NAME} in holder", TEAL),
        (first + 204, 38, "Joint", MUTED),
    ):
        c.saveState()
        c.setFillColor(colors.HexColor(fill))
        c.roundRect(centre - span / 2, y - 9, span, 18, 4, stroke=0, fill=1)
        c.restoreState()
        _text(c, centre, y - 3, label, "Helvetica-Bold", 8.5, "#ffffff", "centre")
    _text(c, first + 38, y + 17, "Keep unfused end short", "Helvetica-Bold", 8.1, STOP, "centre")
    _text(c, first + 307, y + 12, "Fused red lead to buck Vin", "Helvetica-Bold", 8.5, INK, "centre")
    _text(c, first + 196, y - 26, "Black return remains continuous", "Helvetica", 8.2, MUTED, "centre")


def _draw_page_17(c: canvas.Canvas) -> None:
    """Draw Step 15, qualify the fuse before modifying the red core.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE17_FUSE_KEY)
    x: float = MARGIN + 10
    w: float = _BENCH_WIDTH - 20
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 16:",
        f"{FUSE_NAME} and holder are verified and recorded. The empty holder is in series near pin 1, "
        "both joints insulated and supported. The plug is free, the Pi wires taped and all power disconnected.",
    )
    top: float = _draw_card(
        c, MARGIN, CONTENT_TOP, _BENCH_WIDTH, 437, f"1. Qualify {FUSE_NAME} before cutting the cable"
    )
    y: float = _draw_note(
        c,
        x,
        top - 8,
        w,
        f"{FUSE_NAME} rating unverified.",
        "STOP unless you can verify all of the following for this indoor unit. No fuse has been selected. "
        "Never short CN105 to measure fault current or bypass the fuse.",
        "stop",
        size=8.5,
        bottom=443,
    )
    y = _draw_steps(
        c,
        x,
        y - 15,
        w,
        (
            "Gather the bench traces, the indoor supply limits and the fuse and holder data sheets. "
            "Get the maximum rail voltage, available current, minimum and maximum fault current, and upstream "
            "protection data from the manufacturer or a qualified engineering assessment.",
            "Confirm the indoor supply can carry this load, including startup, Wi-Fi, the connected circuitry "
            "and concurrent vane movement. A 2 W accessory figure gives neither a CN105 rating nor fault data.",
            "Check both DC voltage ratings against the maximum rail voltage and the fuse's DC interrupt rating "
            "against the maximum prospective fault current. Check continuous current at the installation "
            "temperature and repeated startup pulse energy (I²t) against the maker's limits.",
            "Check the fuse's worst-case total clearing time and energy across the fault range. It must clear "
            "before the cable or board is damaged or upstream protection opens. A current-limited source may "
            "never open a fuse. If coverage is uncertain, stop.",
        ),
        size=8.5,
        gap=5,
        bottom=444,
    )
    y = _draw_table(
        c,
        x,
        y - 5,
        (
            Column("Verify", 83),
            Column("Part or data source", 151),
            Column("DC voltage", 90),
            Column("Current", 86),
            Column("Fault / interrupt data", 118),
        ),
        (
            ("Source", "______________________", "Max _____ V", "Load ____ A", "Min ____ Max ____ A"),
            (FUSE_NAME, "______________________", "________ V", "_______ mA", "Interrupt ______ A"),
            ("Holder", "______________________", "________ V", "________ A", "__________________"),
        ),
        size=8.5,
        bottom=443,
    )
    _draw_paragraph(
        c,
        x,
        y - 15,
        w,
        "Fuse speed ____________    Pulse and clearing calculations _______________________    Verified by __________",
        size=8.5,
        bottom=444,
    )
    top = _draw_card(c, MARGIN, 431, _BENCH_WIDTH, 295, "2. Cut only the red core near the plug")
    _page17_fuse_path(c, top)
    _draw_paragraph(
        c,
        x,
        top - 92,
        w,
        f"{FUSE_NAME} covers downstream overcurrent on red only. The short lead before it, the yellow 5 V wire "
        "and both signal wires are unprotected. A 12 V to 5 V bridge can still destroy the Pi.",
        size=8.3,
        bottom=300,
    )
    top = _draw_card(c, MARGIN, 289, _BENCH_WIDTH, bottom, "3. Fit the insulated holder and leave it empty")
    y = _draw_paragraph(
        c,
        x,
        top - 15,
        w,
        f"You need the verified replaceable DC fuse and holder, two insulated terminations for the "
        f"{CABLE.awg} AWG cable and holder leads, their specified tools, cutters, stripper, insulation, "
        "strain relief, multimeter and test header.",
        size=8.5,
        font="Helvetica-Bold",
        bottom=bottom + 5,
    )
    red: CableCore = _BENCH_POWER[0]
    _draw_steps(
        c,
        x,
        y - 5,
        w,
        (
            f"Keep CN105, USB and bench supply disconnected and all Pi wires taped. Through the unpowered "
            f"{CABLE.test_header} trace pin {red.pin} to {red.hole}. Mark the red core and remove the header.",
            f"Check the empty holder and its two joints against the space you wrote down on "
            f"{page_ref('cable-measure')}. Stop before you cut if they do not fit. Plan the cut as close to pin "
            f"{red.pin} as practical, with enough slack to release the latch. With factory-crimped 22 AWG pigtails, "
            f"fit the holder on the red {CABLE.awg} AWG side of the splice.",
            "Expose only the jacket length needed for the joints. Do not nick the other cores. Cut the marked "
            "core only. Strip each end to the termination maker's length. Join the short "
            "plug end to one holder lead and the cable end to the other using the specified method and tooling.",
            "Inspect and tug each joint. Insulate each separately and restore the cable's outer protection. "
            "Secure the holder so its weight and movement cannot pull on the plug. Keep the fuse out for the "
            "open-circuit check.",
        ),
        size=9.0,
        gap=7,
        bottom=bottom + 5,
    )


PAGE18_FUSE_CHECK_KEY: str = "fuse-check"


def _page18_rechecks() -> tuple[str, str]:
    """Give the plug mapping and isolation tests after the holder is fitted."""
    cable: MeterCheck = meter_check("cable")
    pairs: MeterCheck = meter_check("contact-pairs")
    return (
        f"{cable.key}. {cable.check}. Each must beep.",
        f"{pairs.key}. {pairs.check}. No sustained beep on any of the ten pairs. Pins 1 and 2 may chirp "
        "briefly while a capacitor charges.",
    )


def _draw_page_18(c: canvas.Canvas) -> None:
    """Draw Step 16, prove that the fuse breaks the feed and repeat both isolated tests.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE18_FUSE_CHECK_KEY)
    x: float = MARGIN + 10
    w: float = _BENCH_WIDTH - 20
    red, black = _BENCH_POWER
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 17:",
        f"Verified {FUSE_NAME} is fitted. All tests passed. The supply, test header and probes are removed. "
        "All seven Pi ends are individually taped. USB is disconnected and the indoor unit is still unconnected.",
    )
    top: float = _draw_card(c, MARGIN, CONTENT_TOP, _BENCH_WIDTH, 511, "1. Prove the fuse interrupts the red lead")
    y: float = _draw_paragraph(
        c,
        x,
        top - 15,
        w,
        f"You need the controller, verified {FUSE_NAME}, {CABLE.test_header} test header, isolated current-limited "
        "12 V supply, insulated leads, multimeter, clips, current and voltage recorder, computer on Wi-Fi and tape.",
        size=8.3,
        font="Helvetica-Bold",
        bottom=517,
    )
    y = _draw_steps(
        c,
        x,
        y - 4,
        w,
        (
            f"Leave the Pi disconnected and CN105 and USB clear. Mate the unpowered header to the cable with no "
            f"supply attached. With the holder empty, check pin {red.pin} to {red.hole} on continuity. It must "
            f"stay open. A beep means a path bypasses the holder. Check {red.hole} directly to "
            f"{wire_for_net('GND').hole} for a hidden short. There must be no sustained beep. "
            f"Pin {black.pin} to {black.hole} must beep with or without the fuse.",
            f"Check {FUSE_NAME} against the verified part number. Test the fuse alone for continuity. Fit the "
            f"good fuse and close the holder. Pin {red.pin} to {red.hole} must now beep.",
            *_page18_rechecks(),
        ),
        size=8.6,
        gap=4,
        bottom=516,
    )
    _draw_note(
        c,
        x,
        y - 1,
        w,
        "Stop if a check fails.",
        "Remove all power and find the cause. Never bridge the holder, increase the fuse rating or test by "
        "shorting a supply.",
        "stop",
        size=8.2,
        bottom=516,
    )
    top = _draw_card(c, MARGIN, 505, _BENCH_WIDTH, 397, "2. Test the fused lead with the Pi still disconnected")
    _draw_steps(
        c,
        x,
        top - 14,
        w,
        (
            f"Set {_BENCH_VOLTS} with the same unloaded limit and output OFF. {_page15_bench_inputs()}",
            f"On DC volts, secure black in {either(seat_holes(PROBE_GROUND, BOARD_LAYOUT))} and red in "
            f"{either(seat_holes('BUCK.5V', BOARD_LAYOUT))}. Switch on. Check the supply holds its voltage and "
            f"the buck delivers {FIRST_POWER_READINGS[1].expect}. Record ________ V.",
            f"Switch off. Wait for supply and meter to read below {DEAD_READING:g} V. Disconnect the supply "
            "and remove the probes.",
        ),
        size=8.5,
        gap=5,
        bottom=402,
    )
    top = _draw_card(c, MARGIN, 391, _BENCH_WIDTH, 241, "3. Check the Pi power pins before the loaded run")
    _page16_power_map(c, top - 65)
    _draw_steps(c, MARGIN + 235, top - 14, _BENCH_WIDTH - 245, _page16_power_steps(), size=8.4, gap=4, bottom=246)
    top = _draw_card(c, MARGIN, 235, _BENCH_WIDTH, bottom, "4. Repeat the measurements through the fuse and disconnect")
    y = _draw_steps(
        c,
        x,
        top - 14,
        w,
        (
            "Restore the loaded current limit with output OFF. Reconnect the same supply leads. Arm the recorder "
            "on the red lead and at the Pi, then enable the output. Capture startup, idle and a Wi-Fi file transfer. "
            f"Once up, the Pi supply must stay at {RUNNING_READINGS[1].expect}. Stop on resets, clipped peaks, "
            f"heating or a blown {FUSE_NAME}. Check the readings against the verified limits.",
            _page16_shutdown(),
            "Remove the supply leads. Repeat both plug tests above through the unpowered header. Detach the "
            "header, check the holder is secure and leave the lid off.",
        ),
        size=8.1,
        gap=3,
        bottom=bottom + 5,
    )
    _page16_log(c, y - 1, bottom + 5)


PAGE19_INSTALL_KEY: str = "install"
_PAGE11_READING_COLUMNS: tuple[Column, ...] = (
    Column("Red tip in", 50.0),
    Column("Strip", 58.0),
    Column("Next to it: a slip shorts", 110.0),
    Column("Expect", 110.0),
)
_PAGE11_STOP_TITLE: str = "Any reading outside its band?"
_PAGE11_STOP: str = "Breaker off, note back on it; find out why before you go on."


def _page11_seating(layout: BoardLayout) -> str:
    """Say how the probes rest on a powered board, and where the black one goes.

    Args:
        layout: The board layout.

    Returns:
        The card's opening paragraph.

    """
    ground: tuple[str, ...] = seat_holes(PROBE_GROUND, layout)
    return (
        "Meter on DC volts. Rest each tip in an empty hole of its strip, so that the hole holds it, and lift it "
        "straight out: a tip that slips onto the next strip shorts the two strips, which can put 12 V on the buck's "
        f"En or the Pi's 5 V. Black in {either(ground)}, on ground between {strip_neighbours(ground[0], layout)}, "
        "throughout; red in turn, moved only while the breaker is off (step 4):"
    )


def _page11_readings_rows(layout: BoardLayout) -> tuple[tuple[TableCell, ...], ...]:
    """Build the first-power table: the empty holes for the red tip, the strip and the reading that passes.

    Args:
        layout: The board layout.

    Returns:
        One row per reading.

    """
    return tuple(
        (
            either(seat_holes(reading.terminal, layout)),
            reading.strip,
            strip_neighbours(seat_holes(reading.terminal, layout)[0], layout),
            reading.expect,
        )
        for reading in FIRST_POWER_READINGS
    )


def _draw_probe_holes_card(c: canvas.Canvas, left: float, top: float, width: float, bottom: float) -> None:
    """Draw Card 3 of Step 17: the board from above with the empty probe holes ringed and called out.

    Args:
        c: ReportLab canvas.
        left: Card left x.
        top: Card top y.
        width: Card width.
        bottom: Card bottom y.

    """
    content_top: float = _draw_card(c, left, top, width, bottom, "3. Empty holes to rest probes in")
    view: BoardView = BoardView(x=left + width / 2, y=content_top - 84.0, scale=1.35 * mm, underside=False)
    _draw_board_top(c, view, BOARD_LAYOUT, pills=False, routes=False)
    groups: tuple[tuple[str, str, tuple[str, ...]], ...] = (
        ("#111827", "Black (ground): A6 or C6", seat_holes(PROBE_GROUND, BOARD_LAYOUT)),
        ("#dc2626", "Red (+12 V): A12 or B12", seat_holes("BUCK.Vin", BOARD_LAYOUT)),
        ("#f97316", "Red (Pi 5 V): B11 or C11", seat_holes("BUCK.5V", BOARD_LAYOUT)),
        ("#ca8a04", "Red (unit 5 V): G5, H5 or I5", seat_holes("LLC.HV", BOARD_LAYOUT)),
        ("#7c3aed", "Red (Pi 3.3 V): B5 or C5", seat_holes("LLC.LV", BOARD_LAYOUT)),
    )
    c.saveState()
    c.setLineWidth(1.2)
    for colour, _, holes in groups:
        c.setStrokeColor(colors.HexColor(colour))
        c.setFillColor(colors.HexColor("#ffffff"))
        for hole in holes:
            hx, hy = _hole_point(view, hole)
            c.circle(hx, hy, 2.5, stroke=1, fill=1)
    c.restoreState()
    y: float = view.y - MINI_BOARD.width / 2 * view.scale - 14.0
    for colour, label, _ in groups:
        c.saveState()
        c.setStrokeColor(colors.HexColor(colour))
        c.setFillColor(colors.HexColor("#ffffff"))
        c.setLineWidth(1.2)
        c.circle(left + 13, y + 2.4, 2.8, stroke=1, fill=1)
        c.restoreState()
        y = _draw_paragraph(c, left + 21, y, width - 29, label, bottom=bottom + 4) - 2.0


def _draw_page_19(c: canvas.Canvas) -> None:
    """Draw page 19 (Step 17): plug into CN105 and take the four first-power DC voltage readings without the Pi.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE19_INSTALL_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 18:",
        "All four DC voltage readings sat inside their pass bands, and the breaker is back OFF with the note on it "
        "before you touch any wire.",
    )
    layout: BoardLayout = BOARD_LAYOUT
    red: str = cn105_pin(1).core
    blue: str = cn105_pin(len(CN105_PINS)).core
    count: str = number_word(len(layout.pi_wires))
    steps: tuple[tuple[str, str], ...] = (
        (
            _OFF,
            "Switch the unit off with its remote and wait until its vane has closed. Then switch off the breaker that "
            "feeds it (often the outdoor unit's): the remote alone is not enough. Tape a note over the breaker so "
            "that nobody else switches it on while you work. Check that the unit is dead: its lamps stay dark and "
            "it does not beep at the remote. Wait five minutes.",
        ),
        (
            _OFF,
            "Open the unit as its service manual describes. Find CN105: the red five-pin connector on the indoor "
            "control board, with 1 and 5 printed beside it. If the service manual gives CN105's pins, they must read "
            f"{cn105_pinout()} (card 3 on {page_ref('circuit')}); if they differ, stop. Inside the unit the terminal "
            "block "
            "carries the mains (208/230 V AC) and the indoor power board a high-voltage DC fan supply (about 300 V): "
            "touch a metal part of the unit's frame first to discharge static, then handle only CN105 and the plug.",
        ),
        (
            _OFF,
            f"Stop unless {FUSE_NAME} is verified, fitted and tested, with the bench supply removed. "
            f"Plug the cable into CN105: the plug is keyed and latches. The {red} core must enter on the side of the "
            f"1 (the painted end of the housing, {page_ref('cable-measure')}); if the {blue} core is there, unplug "
            "and stop (card 2; with factory-crimped leads, follow the pigtail on the side of the 1 to its splice: it "
            f"must join the {red} core). Put the {FUSE_NAME} holder in the place you chose on "
            f"{page_ref('cable-measure')}. Route the cable out through an existing gap in the casing, so that the "
            "panel closes without pinching it, clear of the fan, the vanes and the coil, and away from the terminal "
            "block and the power cord (do not bundle it with them). Close the unit. "
            "Rest the case beside it, next to its chosen spot, on a cardboard box at the unit's height.",
        ),
        (
            _ON_OFF,
            f"First power without the Pi, the case's lid off: the {count} wires stay off the Pi header, each female "
            "end taped. Keep children and pets away while the lid is off. Touch nothing but the meter's probes, by "
            "their grips: whether CN105's ground is isolated from the mains is not documented (safety rule 3, "
            f"{page_ref('overview')}). A helper takes the note off and works the breaker, and the "
            "probes go in and move only while the board is dead. For each of the "
            f"{number_word(len(FIRST_POWER_READINGS))} readings in Card 2: with the breaker off, rest both tips; your "
            "helper switches the breaker on; read; your helper switches it off, and once the meter reads under "
            f"{DEAD_READING:g} V you move the red tip to the next. After the last reading the breaker stays off and "
            "the note goes back on it: lift both tips out.",
        ),
    )
    width: float = PAGE_W - 2 * MARGIN
    text_x: float = MARGIN + 8 + _BADGE_W + 18.0
    text_w: float = MARGIN + width - 8 - text_x
    cur: float = CONTENT_TOP - CARD_TITLE_H - 7
    for _, text in steps:
        cur = _badge_step_bottom(cur, text, text_w)
    card1_bottom: float = cur - 4
    title: str = "1. Plug in and power the board alone"
    content_top: float = _draw_card(c, MARGIN, CONTENT_TOP, width, card1_bottom, title)
    _text(c, MARGIN + width - 10, CONTENT_TOP - 14.6, BADGE_LEGEND, "Helvetica", BODY_SIZE, "#ffffff", "right")
    cur = content_top - 7
    for number, (state, text) in enumerate(steps, 1):
        _draw_breaker_badge(c, MARGIN + 8, cur, state)
        baseline: float = cur - 8.6
        _text(c, text_x - 4, baseline, str(number), "Helvetica-Bold", BODY_SIZE, TEAL, "right")
        _draw_paragraph(c, text_x, baseline, text_w, text, bottom=card1_bottom + 4)
        cur = _badge_step_bottom(cur, text, text_w)

    row_top: float = card1_bottom - 6.0
    left_w: float = 344.0
    c2_top: float = _draw_card(c, MARGIN, row_top, left_w, bottom, "2. First power, without the Pi")
    y: float = _draw_paragraph(c, MARGIN + 8, c2_top - 12, left_w - 16, _page11_seating(layout), bottom=bottom + 6)
    under: float = _draw_table(
        c,
        MARGIN + 8,
        y + BODY_SIZE * 1.25 - 9,
        _PAGE11_READING_COLUMNS,
        _page11_readings_rows(layout),
        bottom=bottom + 6,
    )
    note_bottom: float = _draw_note(
        c, MARGIN + 8, under - 5, left_w - 16, _PAGE11_STOP_TITLE, _PAGE11_STOP, "stop", bottom=bottom + 4
    )
    note_bottom = _draw_note(
        c, MARGIN + 8, note_bottom - 8, left_w - 16, UNPLUG_TITLE, UNPLUG_TEXT, "warn", bottom=bottom + 4
    )
    _draw_note(c, MARGIN + 8, note_bottom - 8, left_w - 16, REPIN_TITLE, repin_text(), "warn", bottom=bottom + 4)

    rx: float = MARGIN + left_w + 6.0
    _draw_probe_holes_card(c, rx, row_top, PAGE_W - MARGIN - rx, bottom)


# How to take the plug out of CN105, on the page that plugs it in; page 22 and the first day's watch send the reader
# here.
UNPLUG_TITLE: str = "To unplug the cable."
UNPLUG_TEXT: str = (
    "Shut the Pi down first if it runs. Switch the breaker off, tape the note over it, check that the unit is dead and "
    "wait five minutes (card 1, step 1), then open the unit, press the plug's latch and pull the housing straight off "
    "CN105, never the cores."
)
# What step 3's "unplug and stop" leads to when the blue core sat at the 1: a seated contact is hard to get out
# (page 10), so the plug is made again on a new housing, its cavity 1 taken from the old plug as it sat in CN105.
REPIN_TITLE: str = f"If the {cn105_pin(len(CN105_PINS)).core} core sat at the 1."


def repin_text() -> str:
    """Say how to make the plug again when the blue core sat at the 1.

    Returns:
        The note's text, its check keys and page references written when the page is drawn.

    Raises:
        KeyError: If a meter check it names is missing.

    """
    cores: str = number_word(CABLE.cores)
    checks: str = join_words([meter_check(name).key for name in ("cable", "contact-pairs")])
    return (
        "Before you unplug, put a dot of paint on the end of the housing that sits over the 1. Unplug it (above), hold "
        f"a new {CABLE.housing} housing the same way round beside it and dot the same end. Cut the {cores} cores off "
        f"behind the old contacts, then crimp and seat {cores} new ones from the new dot, {cn105_pin(1).core} in "
        f"cavity 1 ({page_ref('cable')}). Do {checks} ({page_ref('meter-checks')}) and the plug check of "
        f"{page_ref('solder-cores')} again before you plug it in."
    )


PAGE20_WIRES_ON_KEY: str = "wires-on"
PAGE10_TABLE_COLUMNS: tuple[Column, ...] = (
    Column("Pi pin", 34.0),
    Column("Signal", 80.0),
    Column("Hole", 34.0),
    Column("Wire", 86.0),
)


def _page10_ordinal(number: int) -> str:
    """Write a place in a row as an ordinal.

    Args:
        number: The place, from 1.

    Returns:
        Such as `1st`, `2nd`, `3rd` or `5th`.

    """
    suffix: str = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def _page10_counting(layout: BoardLayout) -> str:
    """Say how to find the used pins on the real header, which carries no numbers.

    Args:
        layout: The board layout.

    Returns:
        Which row holds odd and even pins, and each used pin's place in its row, counted from pin 1's end.

    """
    odd: list[int] = sorted(wire.pin for wire in layout.pi_wires if wire.pin % 2)
    even: list[int] = sorted(wire.pin for wire in layout.pi_wires if wire.pin % 2 == 0)

    def places(pins: list[int]) -> str:
        """Name each pin's place in its row.

        Args:
            pins: Pins of one row.

        Returns:
            Such as `1st, 5th and 6th`.

        """
        return join_words([_page10_ordinal((pin + 1) // 2) for pin in pins])

    return (
        "Pin 1 has a square solder pad (a dot of paint beside it since Step 12) at the microSD-card end. Odd pins are "
        "in the "
        "inner row, even pins in the edge row along the Pi's edge nearer the interface board. Counted from pin 1's "
        f"end, pins {join_words([str(pin) for pin in odd])} are the {places(odd)} of the inner row, and pins "
        f"{join_words([str(pin) for pin in even])} the {places(even)} of the edge row."
    )


def _page10_rings(layout: BoardLayout) -> str:
    """Say what the ringed pins are for and where they are.

    Args:
        layout: The board layout.

    Returns:
        A sentence naming each free pin that Card 2's continuity checks probe, with its place in its row.

    """
    twins: list[int] = sorted(check.twin for check in pi_pin_checks(layout))
    places: str = join_words(
        [
            f"{'pin ' if index == 0 else ''}{pin}{' is' if index == 0 else ''} the "
            f"{_page10_ordinal((pin + 1) // 2)} of the {'edge' if pin % 2 == 0 else 'inner'} row"
            for index, pin in enumerate(twins)
        ]
    )
    return f"Ringed: pins {join_words([str(pin) for pin in twins])} carry no wire; step 3 below probes them ({places})."


def _page11_pin_checks(layout: BoardLayout) -> str:
    """Write the three continuity checks of Step 18 as one clause.

    Args:
        layout: The board layout.

    Returns:
        Such as `A11 to Pi pin 2 (both 5 V), A5 to pin 17 (both 3.3 V) and A10 to pin 14 (ground)`.

    """
    parts: list[str] = []
    for index, check in enumerate(pi_pin_checks(layout)):
        why: str = "ground" if check.supply == "ground" else f"both {check.supply}"
        parts.append(f"{check.hole} to {'Pi pin' if index == 0 else 'pin'} {check.twin} ({why})")
    return join_words(parts)


def _draw_page_20(c: canvas.Canvas) -> None:
    """Draw page 20 (Step 18): with breaker OFF, plug the seven wires onto the Pi header and check three pins.

    The lid stays off: Step 19 takes readings with the Pi running before it goes on.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE20_WIRES_ON_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Check before Step 19:",
        "Breaker is still OFF, all seven wires sit on pins 1, 4, 6, 8, 9, 10 and 11, all three continuity checks on "
        "free pins 2, 17 and 14 beeped, and the lid is still off, the case resting flat on the cardboard box.",
    )
    layout: BoardLayout = BOARD_LAYOUT
    split_y: float = 382.0
    width: float = PAGE_W - 2 * MARGIN
    detail: HeaderDetail = PAGE20_HEADER
    c1_top: float = _draw_card(
        c, MARGIN, CONTENT_TOP, width, split_y, f"1. The Pi header, pins 1 to {2 * detail.pairs} enlarged"
    )
    wires: list[PiWire] = sorted(layout.pi_wires, key=lambda wire: wire.pin)
    twins: tuple[int, ...] = tuple(sorted(check.twin for check in pi_pin_checks(layout)))
    _draw_pi_header_detail(c, detail, tuple((wire.pin, wire.colour_hex) for wire in wires), twins)
    left_text_w: float = 248.0
    _draw_paragraph(
        c,
        MARGIN + 10,
        detail.y - detail.pitch / 2 - 22,
        left_text_w,
        f"{_page10_counting(layout)} {_page10_rings(layout)}",
        bottom=split_y + 6,
    )
    rows: tuple[tuple[TableCell, ...], ...] = tuple(
        (str(wire.pin), wire.signal, wire.hole, Swatch(wire.colour_hex, wire.colour)) for wire in wires
    )
    table_x: float = PAGE_W - MARGIN - 12 - sum(col.width for col in PAGE10_TABLE_COLUMNS)
    _draw_table(c, table_x, c1_top - 10, PAGE10_TABLE_COLUMNS, rows, bottom=split_y + 6)

    c2_top: float = _draw_card(
        c, MARGIN, split_y - 6, width, bottom, "2. Plug the seven wires on and check the power pins"
    )
    _draw_breaker_badge(c, MARGIN + 8, c2_top - 8, _OFF)
    pins: str = join_words([f"{wire.pin} {wire.colour}" for wire in wires])
    steps: tuple[str, ...] = (
        f"Confirm the breaker is OFF after Step 17 ({page_ref('install')}), with the note still on it. Never plug "
        "wires onto a live Pi or board.",
        f"Untape the {number_word(len(wires))} female ends one by one and push each straight onto its Pi header pin "
        f"in Card 1: pin {pins}. Check every colour against the table above.",
        "With the breaker still OFF and the lid still off, set the meter to continuity and check that each power "
        f"wire sits on a pin of its kind; each must beep: {_page11_pin_checks(layout)}. Pins "
        f"{join_words([str(t) for t in twins])} carry no wire, so the probe reaches them (Card 1 rings them).",
        "Tuck the wires clear of the vents and of the rim, where the lid will sit. Leave the lid off and the case "
        "resting flat on the cardboard box: Step 19 takes two readings with the Pi running before the lid goes on.",
    )
    sx: float = MARGIN + 8 + _BADGE_W + 14.0
    sw: float = MARGIN + width - 8 - sx
    sy: float = _draw_steps(c, sx, c2_top - 14, sw, steps, gap=5.0, bottom=bottom + 6)
    _draw_note(
        c,
        MARGIN + 8,
        sy - 6,
        width - 16,
        "Why Step 3 matters:",
        "The buck's 5 V on any pin other than a 5 V pin (pin 2 or pin 4) destroys the Pi immediately at power-on.",
        "stop",
        bottom=bottom + 4,
    )


PAGE21_COMMISSION_KEY: str = "commissioning"
PAGE21_LID_SCALE: float = 0.85
_PAGE12_CODE: str = "#0369a1"
_PAGE12_BLOCK_LEADING: float = 9.4
_PAGE12_HEALTH_EXPECT: str = '"connected": true and "link_error": ""'
_PAGE12_RUNNING_COLUMNS: tuple[Column, ...] = (
    Column("Red tip in", 50.0),
    Column("Strip", 56.0),
    Column("Next to it", 96.0),
    Column("Expect", 56.0),
)
_PAGE12_WEBUI_DOCS: tuple[str, str] = ("deploy/README.md", "examples/ac-control-home")
_PAGE12_HOSTNAME: str = "ac-living-room"


def _page12_command(c: canvas.Canvas, x: float, y: float, width: float, text: str) -> float:
    """Print a command in blue Courier on a light band, as it is typed.

    Args:
        c: ReportLab canvas.
        x: Left edge of the band.
        y: Baseline of the command.
        width: Width of the band.
        text: The command.

    Returns:
        The baseline of the next line of text.

    """
    c.saveState()
    c.setFillColor(colors.HexColor("#e0f2fe"))
    c.roundRect(x, y - 3.2, width, BODY_SIZE + 4.4, 2, stroke=0, fill=1)
    c.restoreState()
    _text(c, x + 3, y, text, "Courier", BODY_SIZE, _PAGE12_CODE, max_width=width - 6)
    return y - 13.5


def _page12_block(c: canvas.Canvas, x: float, y: float, width: float, lines: list[str]) -> float:
    """Print lines of a file in blue Courier on one light band, as they are typed.

    Args:
        c: ReportLab canvas.
        x: Left edge of the band.
        y: Baseline of the first line.
        width: Width of the band.
        lines: The lines.

    Returns:
        The baseline of the next line of text.

    """
    height: float = _PAGE12_BLOCK_LEADING * len(lines)
    c.saveState()
    c.setFillColor(colors.HexColor("#e0f2fe"))
    c.roundRect(x, y - height + _PAGE12_BLOCK_LEADING - 3.2, width, height + 1.4, 2, stroke=0, fill=1)
    c.restoreState()
    for index, line in enumerate(lines):
        _text(
            c, x + 3, y - index * _PAGE12_BLOCK_LEADING, line, "Courier", BODY_SIZE, _PAGE12_CODE, max_width=width - 6
        )
    return y - height - 5


def _page12_units_entry() -> tuple[str, ...]:
    """Write one units.yaml entry for this Pi, as the YAML lines a reader types.

    Returns:
        The lines, under `units:`.

    """
    return (
        "units:",
        '  - slug: "living-room"',
        '    name: "Living Room AC"',
        f'    host: "{_PAGE12_HOSTNAME}.local"',
        f"    port: {AGENT_PORT}",
    )


def _page12_flow_card(
    c: canvas.Canvas,
    left: float,
    top: float,
    width: float,
    bottom: float,
    title: str,
    items: tuple[tuple[str, str], ...],
) -> None:
    """Draw a card of text with commands between, each command in blue Courier on a light band.

    Args:
        c: ReportLab canvas.
        left: Left edge.
        top: Top edge.
        width: Width.
        bottom: Bottom edge.
        title: The card's title.
        items: `(kind, text)` pairs; the kind is `text`, `command` or `block`.

    """
    content_top: float = _draw_card(c, left, top, width, bottom, title)
    y: float = content_top - 11
    for kind, text in items:
        if kind == "command":
            y = _page12_command(c, left + 8, y - 0.5, width - 16, text)
        elif kind == "block":
            y = _page12_block(c, left + 8, y - 0.5, width - 16, text.splitlines())
        else:
            y = _draw_paragraph(c, left + 8, y, width - 16, text, bottom=bottom + 4) - 2.5


def _page12_running_rows(layout: BoardLayout) -> tuple[tuple[TableCell, ...], ...]:
    """Build the table of the readings with the Pi running.

    Args:
        layout: The board layout.

    Returns:
        One row per reading: the empty holes for the red tip, the strip, its neighbours and the band that passes.

    """
    return tuple(
        (
            either(seat_holes(reading.terminal, layout)),
            reading.strip,
            strip_neighbours(seat_holes(reading.terminal, layout)[0], layout),
            reading.expect,
        )
        for reading in RUNNING_READINGS
    )


def _page12_lid_figure(c: canvas.Canvas, x: float, top: float, width: float, bottom: float) -> float:
    """Draw the lid from above, screwed on the right way round, with what lies under its vents and its opening.

    Args:
        c: ReportLab canvas.
        x: Left edge of the figure's area.
        top: Top edge of the figure's area.
        width: Width of the figure's area.
        bottom: Lowest page y the figure may reach.

    Returns:
        The figure's bottom edge.

    Raises:
        ValueError: If the figure or its labels leave their area, or two labels meet.

    """
    s: float = PAGE21_LID_SCALE
    heading: str = "The lid from above, the right way round:"
    _text(c, x, top - 8.0, heading, "Helvetica-Bold", BODY_SIZE, INK, max_width=width)
    cx: float = x + CASE.length / 2 * s
    cy: float = top - 14.0 - CASE.width / 2 * s
    extent: Box = _draw_lid_plan(c, cx, cy, s)
    opening: Point = led_opening_centre()
    label_x: float = extent[2] + 6.0
    labels: list[tuple[str, Box]] = []
    for text, target in (
        ("opening: over the LED", (opening[0] + CASE.led_opening / 2, opening[1])),
        ("cable to CN105", (CASE.length / 2 + LID_PLAN_STUB, CASE.cable_slot_y)),
        ("vents: over the Pi", (CASE.vent_xs[-1] + CASE.vent_width / 2, CASE.pi_y)),
    ):
        point: Point = _case_point(cx, cy, s, target)
        labels.append((text, _page7_callout(c, label_x, point[1] - 2.2, point, text)))
    _require_apart(labels, "Step 19 lid drawing labels")
    if max(item[1][2] for item in labels) > x + width or extent[1] < bottom:
        raise ValueError("Step 19: the lid drawing leaves its card.")
    return extent[1]


def _page21_badge_steps(
    c: canvas.Canvas, x: float, top: float, width: float, steps: tuple[tuple[str, str], ...], bottom: float, first: int
) -> float:
    """Draw numbered steps, each with the breaker's state in a badge beside it.

    Args:
        c: ReportLab canvas.
        x: Left edge of the badges.
        top: Top of the first step.
        width: Width from the badges to the right edge of the text.
        steps: `(breaker state, text)` per step.
        bottom: Lowest page y the text may reach.
        first: The first step's number.

    Returns:
        The top of whatever comes next.

    """
    tx: float = x + _BADGE_W + 14.0
    tw: float = x + width - tx
    cur: float = top
    for number, (state, text) in enumerate(steps, first):
        _draw_breaker_badge(c, x, cur, state)
        baseline: float = cur - 8.6
        _text(c, tx - 4, baseline, str(number), "Helvetica-Bold", BODY_SIZE, TEAL, "right")
        _draw_paragraph(c, tx, baseline, tw, text, bottom=bottom)
        cur = _badge_step_bottom(cur, text, tw)
    return cur


PAGE21_LEFT_W: float = 260.0
PAGE21_WEBUI_BOTTOM: float = 562.0
PAGE21_READINGS_BOTTOM: float = 416.0
PAGE21_LATER_TITLE: str = "After installation: later readings."
# What card 3 needs before its probes go in: the reader holds them and reads, the helper does everything else.
PAGE21_HELPER_TITLE: str = "Before card 3."
PAGE21_HELPER: str = (
    "Its two readings show whether the unit's supply carries the Pi: under its load the Pi's 5 V may sit a little "
    "lower than at the first power. They need a helper at the breaker and the computer: from its step 2 until the "
    "breaker is off again, the helper does the WebUI, every SSH command and the breaker, and you only hold the probes "
    "and read the meter. Stand steady at the case's height, your wrists on the box, the meter where you can read it "
    "without moving the probes."
)
# What to do when a probe slips or must be let go while the Pi runs (the final safety review of round 3).
PAGE21_SLIP: str = (
    "If a tip leaves its hole, or you must let go: lift it clear and do not put it back until your helper has shut "
    "the Pi down and switched the breaker off; then start again at step 2."
)


def _draw_page_21(c: canvas.Canvas) -> None:
    """Draw page 21 (Step 19): commission the controller with the lid off, then close the lid and fix the case.

    The WebUI host is set up first, while the breaker is still off. Then, with the lid off: power on, check Wi-Fi, LED
    and WebUI, and read two voltages under load, each with the probes placed while the breaker is off. Then shut
    down, screw the lid on the right way round, fix the case to the unit and switch on again.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE21_COMMISSION_KEY)
    bottom: float = _draw_step_gate(
        c,
        "Installation complete:",
        f"The lid is screwed on, {LID_WAY_ROUND}; the case is stuck cleanly to the side of the indoor unit, the "
        "breaker is ON, the WebUI shows the room temperature with no red note on the card (or one logged on "
        f"{page_ref('troubleshooting')}), and you will check the unit a few times on day one.",
    )
    layout: BoardLayout = BOARD_LAYOUT
    left_w: float = PAGE21_LEFT_W
    right_x: float = MARGIN + left_w + 6.0
    right_w: float = PAGE_W - MARGIN - right_x

    docs, example = _PAGE12_WEBUI_DOCS
    webui_items: tuple[tuple[str, str], ...] = (
        (
            "text",
            "The breaker is still OFF from Step 18: set this up first, at your computer (or any time after "
            f"{page_ref('pi-setup')}). The WebUI runs on an always-on Linux computer (port {WEBUI_PORT}): set it up "
            f"as {docs} describes, starting from {example}. Replace the sample units in its units.yaml with the "
            f"hostname from {page_ref('pi-setup')}:",
        ),
        ("block", "\n".join(_page12_units_entry())),
        (
            "text",
            "An Ubuntu server finds .local names only with avahi-daemon and libnss-mdns installed (or use the Pi's "
            "IP).",
        ),
    )
    _page12_flow_card(
        c, MARGIN, CONTENT_TOP, left_w, PAGE21_WEBUI_BOTTOM, "1. Before you switch on: the WebUI", webui_items
    )

    health: Command = command("health")
    state: Command = command("state")
    led: Command = command("led-test")
    drive: PiWire = wire_for_net("LED_DRIVE", layout)
    # Two notes close the left column under card 2: later readings, then what card 3 needs, which is read next.
    later_h: float = _note_height(left_w, PAGE21_LATER_TITLE, LID_REOPEN)
    helper_h: float = _note_height(left_w, PAGE21_HELPER_TITLE, PAGE21_HELPER)
    c2_bottom: float = bottom + helper_h + later_h + 13.0
    c2_top: float = _draw_card(
        c, MARGIN, PAGE21_WEBUI_BOTTOM - 6, left_w, c2_bottom, "2. Power on and check over Wi-Fi"
    )
    tx: float = MARGIN + 8
    tw: float = left_w - 16
    power_on: str = (
        "The lid stays off and the case rests flat on the cardboard box: keep children and pets away. Take the note "
        "off the breaker, switch it ON and wait a minute for the Pi to start. While plugged into "
        f"the unit, connect nothing else to the Pi (no USB, HDMI or keyboard) and never power it from USB while its "
        f"pin-{wire_for_net('5V_PI', layout).pin} wire is connected (rules 2 and 3, {page_ref('overview')})."
    )
    y: float = _page21_badge_steps(c, tx, c2_top - 7, tw, ((_ON, power_on),), c2_bottom + 4, 1)
    y = _draw_paragraph(
        c,
        tx,
        y - 6,
        tw,
        "Red: the unit has power. From here until card 3 switches it off, touch the board only with the meter's "
        "probes, by their grips.",
        font="Helvetica-Bold",
        colour=STOP,
        bottom=c2_bottom + 4,
    )
    items: tuple[tuple[str, str], ...] = (
        ("text", f"2. {capitalized(health.where)} (<pi> is the Pi's name or address, as on {page_ref('pi-setup')}):"),
        ("command", health.text),
        (
            "text",
            f'Shows {_PAGE12_HEALTH_EXPECT} and "mock_mode": false. If "connected" is false, ask the unit again '
            "(health reports only the result of the start-up handshake):",
        ),
        ("command", state.text),
        (
            "text",
            f"{capitalized(state.expect)}. If not, see {page_ref('troubleshooting')}.",
        ),
        ("text", f"3. {capitalized(led.where)} (ssh {PI_USER}@<pi>), test the LED on pin {drive.pin}:"),
        ("command", led.text),
        ("text", f'{capitalized(led.expect)}. If "driven" is false, "led_test_skipped_reason" says why.'),
        (
            "text",
            "4. In the WebUI, press Sync Home Config (then Refresh Status if empty): the card shows the room "
            f"temperature and no red note (or one logged on {page_ref('troubleshooting')}), and its POWER button "
            "switches the unit on or off. Leave it off for card 3.",
        ),
    )
    y -= 5.5
    for kind, text in items:
        if kind == "command":
            y = _page12_command(c, tx, y - 0.5, tw, text)
        else:
            y = _draw_paragraph(c, tx, y, tw, text, bottom=c2_bottom + 4) - 2.5

    supply_row: int = strip_of(hole_of("BUCK.Vin", layout))[0]
    pi_row: int = strip_of(hole_of("BUCK.5V", layout))[0]
    supply, pi_5v = RUNNING_READINGS
    ground: str = either(seat_holes(PROBE_GROUND, layout))
    c3_top: float = _draw_card(
        c, right_x, CONTENT_TOP, right_w, PAGE21_READINGS_BOTTOM, "3. Two readings with the Pi running"
    )
    poweroff: str = f"({command('shutdown').text}, then"
    reading_steps: tuple[tuple[str, str], ...] = (
        (
            _ON_OFF,
            f"Shut the Pi down {poweroff} wait {POWEROFF_WAIT:g} s) and switch the breaker OFF: the probes go in only "
            "while the board is dead.",
        ),
        (
            _OFF,
            f"With the unit's lamps dark, rest the black tip in {ground} and the red tip in "
            f"{either(seat_holes(supply.terminal, layout))} (table): the meter reads under {DEAD_READING:g} V. Hold "
            "both still by their grips until the breaker is off again in step 4: a slip from "
            f"row {supply_row} to row {pi_row} puts 12 V on the running Pi and destroys it, or can short its 3.3 V.",
        ),
        (
            _ON,
            "Your helper switches the breaker ON and, once Refresh Status shows the unit, runs it from the WebUI so "
            f"that the vanes move. Read {supply.strip}.",
        ),
        # The shutdown command and its wait stand once, in step 1; the note goes back on after the last reading,
        # while card 4 puts the lid on and fixes the case.
        (
            _ON_OFF,
            "Your helper switches the unit off in the WebUI, then shuts the Pi down and switches the breaker OFF (step "
            f"1); once the meter reads under {DEAD_READING:g} V, lift the red tip out. Do steps 2 to 4 again with the "
            f"red tip in {either(seat_holes(pi_5v.terminal, layout))} for {pi_5v.strip}; then lift both tips out, and "
            "the note goes back on the breaker.",
        ),
    )
    ry: float = _page21_badge_steps(c, right_x + 8, c3_top - 7, right_w - 16, reading_steps, PAGE21_READINGS_BOTTOM, 1)
    runder: float = _draw_table(
        c,
        right_x + 8,
        ry - 3,
        _PAGE12_RUNNING_COLUMNS,
        _page12_running_rows(layout),
        bottom=PAGE21_READINGS_BOTTOM + 6,
    )
    _draw_paragraph(
        c,
        right_x + 8,
        runder - 9,
        right_w - 16,
        f"{PAGE21_SLIP} Outside a band, or a Pi that restarts: the same, then see {page_ref('troubleshooting')}.",
        bottom=PAGE21_READINGS_BOTTOM + 3,
    )

    c4_top: float = _draw_card(
        c, right_x, PAGE21_READINGS_BOTTOM - 6, right_w, bottom, "4. Close the lid, fix the case, switch on"
    )
    bx: float = right_x + 8
    lid_screws: Screw = _page5_screw("lid")
    lid_step: str = (
        f"{LID_LAST} Lay it on, {LID_OUTER_FACE}, {LID_WAY_ROUND} (the opening at the cable's end). "
        f"{capitalized(LED_LOOK)}: you see the LED. If not, the lid is turned round or upside down. Then keep the "
        f"wires clear of the rim and drive the {number_word(lid_screws.count)} {lid_screws.size} corner screws snug."
    )
    cur: float = _page21_badge_steps(c, bx, c4_top - 7, right_w - 16, ((_OFF, lid_step),), bottom + 4, 1)
    cur = _page12_lid_figure(c, bx, cur, right_w - 16, bottom + 4) - 4.5
    end_steps: tuple[tuple[str, str], ...] = (
        (
            _OFF,
            "Clean the spot Step 8 chose on the unit's side and stick the case's flat bottom there "
            f"{CASE_SLOT_DOWN}, with removable adhesive strips as MiniSplitPi did. Do not pull on the cable or block "
            "the panel, intake grille, outlet or vanes.",
        ),
        (
            _ON,
            "Take the note off the breaker and switch it ON; after a minute Refresh Status shows the unit again. Watch "
            "it a few times on the first day. If the Pi restarts by itself (over SSH, "
            f"{command('uptime').text} shows a start time later than when you switched the breaker on; "
            '"uptime_seconds" also resets on agent restarts), the unit shows an error, or vanes or fan misbehave: shut '
            "down, breaker off with the note on it, wait five minutes, unplug the cable "
            f"({page_ref('install')}, card 2) and find out why ({page_ref('troubleshooting')}).",
        ),
    )
    _page21_badge_steps(c, bx, cur, right_w - 16, end_steps, bottom + 4, 2)
    # Drawn last, so that the page reads in the order of the work, though they sit under card 2.
    later_bottom: float = _draw_note(
        c, MARGIN, c2_bottom - 6.0, left_w, PAGE21_LATER_TITLE, LID_REOPEN, "warn", bottom=bottom
    )
    _draw_note(c, MARGIN, later_bottom - 6.5, left_w, PAGE21_HELPER_TITLE, PAGE21_HELPER, "warn", bottom=bottom)


PAGE22_TROUBLE_KEY: str = "troubleshooting"
# From the troubleshooting table's bottom edge to the baseline of the serial-speed lead-in under it.
PAGE22_SPEED_GAP: float = 12.0
_PAGE12_TROUBLE_COLUMNS: tuple[Column, ...] = (Column("What you see", 132.0), Column("What to check", 400.0))
_PAGE22_LOG_COLUMNS: tuple[Column, ...] = (
    Column("Step", 68.0),
    Column("What to check or record on this controller", 312.0),
    Column("Tick / Reading", 152.0),
)


def _page22_log_rows() -> tuple[tuple[TableCell, ...], ...]:
    """Write the rows of the printable check log, one per gate, in the order of the work.

    Returns:
        `(step and page, what to check or record, where to tick or write)` per row.

    """
    return (
        (
            f"Step 2 ({page_ref('pi-setup')})",
            "Pi hostname for units.yaml, nproc = 1, /dev/serial0 -> ttyAMA0, USB unplugged",
            "Host: ______________  Peak: ____ mA",
        ),
        (
            f"Step 3 ({page_ref('board')})",
            f"100 % print: 50 mm bar = 50 mm; bare board holes within {BOARD_TOLERANCE:g} mm; strip checks",
            "[ ] 50 mm   [ ] Holes   [ ] Strips",
        ),
        (
            f"Step 4 ({page_ref('case-print')})",
            "Base 84 x 82 x 35.6 mm, lid 2.4 mm; all 10 M2.5 blind holes tapped and blown clean",
            "[ ] Print measured   [ ] 10 tapped",
        ),
        (
            f"Step 9 ({page_ref('cable')})",
            "Practice crimp passed magnifier + 2.1 kg pull; Cavity 1 red .. Cavity 5 blue seated",
            "[ ] 2.1 kg pull   [ ] Cavities 1-5",
        ),
        (
            f"Step 11 ({page_ref('meter-checks')})",
            "K1-K12 unpowered, mounting rechecks, then bench earth check before power",
            "[ ] K1-K12  [ ] Return  [ ] Rails  [ ] Earth",
        ),
        (
            f"Step 16 ({page_ref('fuse-check')})",
            "Bench traces saved, F1 verified, open/closed checks and fused retest passed",
            "[ ] Traces   [ ] F1   [ ] Retest",
        ),
        (
            f"Step 17 ({page_ref('install')})",
            "First power without Pi (9-13 V, 4.9-5.25 V, 4.5-5.5 V, < 0.5 V), then breaker OFF",
            "12V:___  5V:___  HV:___  LV:___",
        ),
        (
            f"Step 18 ({page_ref('wires-on')})",
            "Breaker OFF: seven wires on header; continuity A11-pin 2, A5-pin 17, A10-pin 14; lid still off",
            "[ ] Pin 2   [ ] Pin 17   [ ] Pin 14",
        ),
        (
            f"Step 19 ({page_ref('commissioning')})",
            "Red note on the card after Refresh Status (table above): which reading; serial speed",
            "[ ] None   Note: _________   Baud: ____",
        ),
        (
            f"Step 19 ({page_ref('commissioning')})",
            "Lid off, running load (vanes moving): +12 V (9-13 V), Pi 5 V (4.8-5.25 V); LED 3 blinks. Then shut down, "
            f"breaker OFF, lid on ({LID_WAY_ROUND}), case fixed, breaker ON",
            "12V:_____ V   5V:_____ V   [ ] Lid on   [ ] Fixed",
        ),
    )


def _page22_speed(
    c: canvas.Canvas | None, x: float, y: float, width: float, bottom: float, items: tuple[tuple[str, str], ...]
) -> float:
    """Print the serial-speed steps under the troubleshooting table: a bold lead-in, text and command lines.

    Each command is printed as page 21 prints its commands, in blue Courier on a light band; one too wide for the band
    goes over two lines in one band, broken after a `&&` (see `command_lines`).

    Args:
        c: ReportLab canvas, or None to measure only.
        x: Left edge.
        y: Baseline of the lead-in.
        width: Width of the text and the bands.
        bottom: Lowest page y the text may reach.
        items: The steps, from `_speed_steps`.

    Returns:
        The baseline below the last line.

    """
    if c is None:
        y -= _paragraph_height(SPEED_TITLE, width, font="Helvetica-Bold")
    else:
        y = _draw_paragraph(c, x, y, width, SPEED_TITLE, font="Helvetica-Bold", bottom=bottom)
    for kind, text in items:
        if kind == "command":
            lines: tuple[str, ...] = command_lines(text, width - 6)
            if c is None:
                y -= 0.5 + (13.5 if len(lines) == 1 else _PAGE12_BLOCK_LEADING * len(lines) + 5)
            elif len(lines) == 1:
                y = _page12_command(c, x, y - 0.5, width, text)
            else:
                y = _page12_block(c, x, y - 0.5, width, list(lines))
        elif c is None:
            y -= _paragraph_height(text, width) + 1.0
        else:
            y = _draw_paragraph(c, x, y, width, text, bottom=bottom) - 1.0
    return y


def _draw_page_22(c: canvas.Canvas) -> None:
    """Draw page 22: what to check when something is wrong, plus a printable bench and commissioning log.

    Args:
        c: ReportLab canvas.

    """
    _draw_page_frame(c, PAGE22_TROUBLE_KEY)
    left: float = MARGIN
    width: float = PAGE_W - 2 * MARGIN
    # Written when the page is drawn, so that their page references follow the page table.
    fix: str = _troubleshooting_fix()
    rows: tuple[tuple[str, str], ...] = _troubleshooting(BOARD_LAYOUT)
    speed: tuple[tuple[str, str], ...] = _speed_steps(BOARD_LAYOUT)
    speed_h: float = -_page22_speed(None, 0.0, 0.0, width - 16, -math.inf, speed)
    trouble_h: float = (
        CARD_TITLE_H
        + 12
        + _paragraph_height(fix, width - 16, font="Helvetica-Bold")
        + _table_height(_PAGE12_TROUBLE_COLUMNS, rows)
        + PAGE22_SPEED_GAP
        + speed_h
        + 4
    )
    split_y: float = CONTENT_TOP - trouble_h
    c1_top: float = _draw_card(c, left, CONTENT_TOP, width, split_y, "1. If something is wrong")
    y: float = _draw_paragraph(c, left + 8, c1_top - 12, width - 16, fix, font="Helvetica-Bold", bottom=split_y + 4)
    under: float = _draw_table(c, left + 8, y + BODY_SIZE * 1.25 - 9, _PAGE12_TROUBLE_COLUMNS, rows, bottom=split_y + 4)
    _page22_speed(c, left + 8, under - PAGE22_SPEED_GAP, width - 16, split_y + 4, speed)

    c2_top: float = _draw_card(
        c, left, split_y - 6, width, CONTENT_BOTTOM, "2. Printable bench and commissioning check log"
    )
    ly: float = _draw_paragraph(
        c,
        left + 8,
        c2_top - 10,
        width - 16,
        f"Print this sheet before you start ({page_ref('parts')}) and write down each gate before moving to the next "
        "page:",
        bottom=CONTENT_BOTTOM + 6,
    )
    log_rows: tuple[tuple[TableCell, ...], ...] = _page22_log_rows()
    _draw_table(c, left + 8, ly - 2, _PAGE22_LOG_COLUMNS, log_rows, bottom=CONTENT_BOTTOM + 4)


PAGES: tuple[Callable[[canvas.Canvas], None], ...] = (
    _draw_page_1,
    _draw_page_2,
    _draw_page_3,
    _draw_page_4,
    _draw_page_5,
    _draw_page_6,
    _draw_page_7,
    _draw_page_8,
    _draw_page_9,
    _draw_page_10,
    _draw_page_11,
    _draw_page_12,
    _draw_page_13,
    _draw_page_14,
    _draw_page_15,
    _draw_page_16,
    _draw_page_17,
    _draw_page_18,
    _draw_page_19,
    _draw_page_20,
    _draw_page_21,
    _draw_page_22,
)


def generate_pdf(output_path: Path) -> Path:
    """Check the model, then build and save the guide.

    Args:
        output_path: Destination path for the generated `.pdf` file.

    Returns:
        The `output_path` that was written.

    Raises:
        ValueError: If the page functions and the page table disagree, a wire or core is too short, or the LED, the
            lid's opening or the cable tie does not fit the case.

    """
    if len(PAGES) != len(GUIDE_PAGES) or [page.number for page in GUIDE_PAGES] != list(range(1, len(PAGES) + 1)):
        raise ValueError("PAGES and GUIDE_PAGES must list the same pages in order")
    check_lengths(BOARD_LAYOUT)
    check_case_fit()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pdf: canvas.Canvas = canvas.Canvas(str(output_path), pagesize=letter, invariant=1)
    pdf.setTitle("ac-control: build guide for the CN105-powered controller")
    pdf.setAuthor("ac-control")
    for draw_page in PAGES:
        draw_page(pdf)
        pdf.showPage()
    pdf.save()
    return output_path


if __name__ == "__main__":
    dest = Path(__file__).resolve().parent / "ac-control-soldering-and-setup-guide.pdf"
    written = generate_pdf(dest)
    print(f"Generated PDF guide: {written} ({written.stat().st_size} bytes)")
