"""Check guide pages 2 (the circuit) and 3 (the parts) against the build specification.

The specification's values (netlist, colours, CN105 pins, Pi pins, differences, parts, bands, cavities) are typed
out here as literals, never imported from the generator. Page 2's drawing is traced from what the page strokes: a
union-find over the lines, the hops and the junction dots, independent of the generator's own wiring check.

"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

import pytest

from tests.guide_support import (
    Box,
    CanvasRecorder,
    DrawnString,
    Point,
    contains,
    load_generator,
    new_canvas,
    overlapping_strings,
    record_page,
    retired_phrases,
)

# Specification section 1.2, the netlist. The level converter's two GND pads are joined on the module (section 1.4),
# so the drawing wires the one on the LV row only.
SPEC_NETS: dict[str, frozenset[str]] = {
    "12V_IN": frozenset({"CN105.1", "F1.in"}),
    "VIN": frozenset({"F1.out", "BUCK.Vin"}),
    "5V_PI": frozenset({"BUCK.5V", "PI.4"}),
    "GND": frozenset({"CN105.2", "BUCK.GND", "LLC.GND_LV", "PI.6"}),
    "5V_HV": frozenset({"CN105.3", "LLC.HV"}),
    "3V3": frozenset({"PI.1", "LLC.LV"}),
    "UNIT_TX": frozenset({"CN105.4", "LLC.HV2"}),
    "PI_RX": frozenset({"LLC.LV2", "PI.10"}),
    "PI_TX": frozenset({"PI.8", "LLC.LV1"}),
    "UNIT_RX": frozenset({"LLC.HV1", "CN105.5"}),
    "LED_DRIVE": frozenset({"PI.11", "R1.a"}),
    "LED_MID": frozenset({"R1.b", "LED.A"}),
    "LED_RETURN": frozenset({"LED.K", "PI.9"}),
}
JOINED_ON_MODULE: str = "LLC.GND_HV"
SPEC_ALONE: frozenset[str] = frozenset({"BUCK.En", "LLC.HV3", "LLC.HV4", "LLC.LV3", "LLC.LV4"})
SPEC_PI_PINS: frozenset[int] = frozenset({1, 4, 6, 8, 9, 10, 11})
# Specification section 11: each net in the colour of the real wire or core that carries it.
SPEC_NET_COLOURS: dict[str, str] = {
    "12V_IN": "red",
    "VIN": "red",
    "5V_PI": "orange",
    "GND": "black",
    "5V_HV": "yellow",
    "3V3": "purple",
    "UNIT_TX": "white",
    "PI_RX": "green",
    "PI_TX": "blue",
    "UNIT_RX": "blue",
    "LED_DRIVE": "grey",
    "LED_MID": "grey",
    "LED_RETURN": "brown",
}
# The guide's palette for those colour names (the cores' and the wires' swatches).
PALETTE: dict[str, str] = {
    "red": "#dc2626",
    "orange": "#f97316",
    "black": "#111827",
    "yellow": "#eab308",
    "purple": "#7c3aed",
    "white": "#ffffff",
    "green": "#16a34a",
    "blue": "#2563eb",
    "grey": "#6b7280",
    "brown": "#854d0e",
}
CASING_HEX: str = "#0f172a"
PAD_HOLE_HEX: str = "#0b1220"
CARD_HEX: str = "#f8fafc"
# Specification section 1.4: the pads in order, component side up.
SPEC_PAD_LABELS: dict[str, str] = {
    "BUCK.GND": "GND",
    "BUCK.5V": "5V",
    "BUCK.Vin": "Vin",
    "BUCK.En": "En",
    "LLC.LV1": "LV1",
    "LLC.LV2": "LV2",
    "LLC.LV": "LV",
    "LLC.GND_LV": "GND",
    "LLC.LV3": "LV3",
    "LLC.LV4": "LV4",
    "LLC.HV1": "HV1",
    "LLC.HV2": "HV2",
    "LLC.HV": "HV",
    "LLC.GND_HV": "GND",
    "LLC.HV3": "HV3",
    "LLC.HV4": "HV4",
}
# Specification section 1.1.
SPEC_CN105: tuple[tuple[str, str, str], ...] = (
    ("1", "+12 V", "red"),
    ("2", "GND", "black"),
    ("3", "+5 V", "yellow"),
    ("4", "TX", "white"),
    ("5", "RX", "blue"),
)
# Specification sections 1.2 and 2.1: Pi pin, signal, net, wire colour.
SPEC_PI_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("1", "3.3 V", "3V3", "purple"),
    ("4", "5 V", "5V_PI", "orange"),
    ("6", "GND", "GND", "black"),
    ("8", "GPIO14 (TXD)", "PI_TX", "blue"),
    ("9", "GND", "LED_RETURN", "brown"),
    ("10", "GPIO15 (RXD)", "PI_RX", "green"),
    ("11", "GPIO17", "LED_DRIVE", "grey"),
)
# Specification section 1.2, as the guide's sentences name the terminals.
SPEC_JOINS: dict[str, frozenset[str]] = {
    "12V_IN": frozenset({"CN105 pin 1", "F1 in"}),
    "VIN": frozenset({"F1 out", "buck Vin"}),
    "5V_PI": frozenset({"buck 5V", "Pi pin 4"}),
    "GND": frozenset({"CN105 pin 2", "buck GND", "level converter GND (both pads)", "Pi pin 6"}),
    "5V_HV": frozenset({"CN105 pin 3", "level converter HV"}),
    "3V3": frozenset({"Pi pin 1", "level converter LV"}),
    "UNIT_TX": frozenset({"CN105 pin 4", "level converter HV2"}),
    "PI_RX": frozenset({"level converter LV2", "Pi pin 10"}),
    "PI_TX": frozenset({"Pi pin 8", "level converter LV1"}),
    "UNIT_RX": frozenset({"level converter HV1", "CN105 pin 5"}),
    "LED_DRIVE": frozenset({"Pi pin 11", "R1"}),
    "LED_MID": frozenset({"R1", "LED anode"}),
    "LED_RETURN": frozenset({"LED cathode", "Pi pin 9"}),
}
# Specification section 1.3: the six differences, each by the phrases it must contain.
SPEC_DIFFERENCES: tuple[tuple[str, ...], ...] = (
    ("No push button", "GPIO3", "no physical switch", "the Pi is shut down over SSH instead"),
    ("Raspberry Pi Zero 2 W instead of the Zero W", "one CPU core"),
    (
        # MiniSplitPi also has a fifth ground wire, its button's on pin 25, which goes with the button.
        "four ground wires besides its button's (pins 6, 14 and 20, and pin 9 for the LED)",
        # The board's ground is two strips joined by the link; CN105's ground and the buck's return meet there.
        "become two: the board's ground (rows 6 and 10, joined by the link)",
        "where CN105's ground and the buck's return meet, goes to pin 6",
        # The LED's return is a strip of its own, not joined to the board's ground on the board.
        "the LED's cathode strip (row 16 F-J) has its own wire to pin 9",
    ),
    ("pin 11, LED, resistor, pin 9", "pin 11, resistor, LED, pin 9", "same series circuit"),
    ("small solderable breadboard", "printed case", "Lego box"),
    ("inline fuse F1 near CN105 pin 1 in the red core", "rating is unverified", "Never bypass it"),
)
# Specification section 12 (one controller) and the model's parts list: part, what it is, how many.
SPEC_PARTS: tuple[tuple[str, str, str], ...] = (
    ("Raspberry Pi", "Raspberry Pi Zero 2 W with a 2x20 male header", "1"),
    ("microSD card", "for Raspberry Pi OS Lite", "1"),
    ("Interface board", "ElectroCookie mini solderable breadboard, 50.8 x 38.1 mm", "1"),
    ("Buck converter", "Adafruit 4739 (MPM3610, 5 V)", "1"),
    ("Level converter", "SparkFun BOB-12009", "1"),
    ("Male header strip", "2.54 mm, two 6-pin pieces for the level converter; the buck comes with its own", "12 pins"),
    ("R1", "YAGEO CFR-25JB-52-1K, 1/4 W, 1 kOhm", "1"),
    ("LED", "Everlight MV5754A, 5 mm red diffused LED", "1"),
    ("Pi wires", "ELEGOO female-to-female jumpers, each cut to length", "7"),
    # Made before the cable is measured and cut (page 10): hook-up wire, or a core cut off the cable as bought.
    ("Link", "insulated hook-up wire, or a core cut off the cable as bought", "about 25 mm"),
    # How much to buy: the run, page 10's 150 mm for the ends and 150 mm practice scrap, and 25 mm for the link.
    ("Cable", "Tensility 30-01283, 5 cores, 26 AWG", "the run + 325 mm"),
    ("Plug housing", "JST PAP-05V-S", "1"),
    ("Inline fuse F1", "DC fuse and holder, rating unverified", "1"),
    ("Crimp contacts", "JST SPHD-002T-P0.5", "5, plus practice pieces"),
    ("Screws", "M2.5 x 6 mm, the Pi on its four posts and the interface board on its two posts", "6"),
    ("Screws", "M2.5 x 8 mm, the lid", "4"),
    # The tie's thickness and length come from the case: a 1.4 mm groove and a loop of about 25 mm.
    ("Cable tie", "no wider than 2.5 mm, about 1.1 mm thick, 100 mm or longer", "1"),
    ("Mounting strips", "removable adhesive strips", "1 set"),
)
# Specification section 1.4: R1's bands, and the standard four-band code.
SPEC_BANDS: tuple[tuple[str, str, str], ...] = (
    ("1", "brown", "1"),
    ("2", "black", "0"),
    ("3", "red", "x 100"),
    ("4", "gold", "5 % tolerance"),
)
BAND_HEX: dict[str, str] = {"brown": "#854d0e", "black": "#171717", "red": "#b91c1c", "gold": "#ad8430"}
# Specification section 5: cavity n carries the core of CN105 pin n.
SPEC_CAVITIES: tuple[tuple[str, str], ...] = (
    ("1", "red"),
    ("2", "black"),
    ("3", "yellow"),
    ("4", "white"),
    ("5", "blue"),
)


class Stroke(NamedTuple):
    """One straight line a page stroked, in page coordinates.

    Attributes:
        start: One end.
        end: The other end.
        colour: Stroke colour as `#rrggbb`.
        width: Line width.

    """

    start: Point
    end: Point
    colour: str
    width: float


class Arc(NamedTuple):
    """One arc a page stroked, in page coordinates.

    Attributes:
        centre: Centre of its circle.
        radius: Radius.
        start: Start angle in degrees.
        extent: Sweep in degrees.
        colour: Stroke colour as `#rrggbb`.
        width: Line width.

    """

    centre: Point
    radius: float
    start: float
    extent: float
    colour: str
    width: float


class DrawnPath(NamedTuple):
    """One path a page drew, in page coordinates.

    Attributes:
        points: Where each move, line and curve ends, in order.
        rects: Each rectangle in the path.
        stroke: Stroke colour as `#rrggbb`, when stroked.
        fill: Fill colour as `#rrggbb`, when filled.

    """

    points: tuple[Point, ...]
    rects: tuple[Box, ...]
    stroke: str | None
    fill: str | None


def record_strokes(
    generator: ModuleType, number: int, tmp_path: Path
) -> tuple[CanvasRecorder, list[Stroke], list[Arc], list[DrawnPath]]:
    """Draw one page and record its strings and shapes, every line and arc with its stroke, and every path.

    Args:
        generator: Loaded guide generator.
        number: Page number.
        tmp_path: Directory for the unsaved PDF.

    Returns:
        The recorder, the straight lines, the arcs and the paths.

    """
    pdf: Any = new_canvas(tmp_path / f"strokes-{number}.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    strokes: list[Stroke] = []
    arcs: list[Arc] = []
    paths: list[DrawnPath] = []
    draw_line: Callable[..., None] = pdf.line
    draw_arc: Callable[..., None] = pdf.arc
    draw_path: Callable[..., None] = pdf.drawPath

    def stroke_colour() -> str:
        """Name the stroke colour in force.

        Returns:
            The colour as `#rrggbb`.

        """
        colour: Any = pdf._strokeColorObj
        if isinstance(colour, tuple):
            return "#" + "".join(f"{round(component * 255):02x}" for component in colour)
        return "#" + colour.hexval()[2:].lower()

    def line(x1: float, y1: float, x2: float, y2: float) -> None:
        """Record a line with its colour and width, then draw it.

        Args:
            x1: Start x.
            y1: Start y.
            x2: End x.
            y2: End y.

        """
        strokes.append(Stroke(recorder.to_page(x1, y1), recorder.to_page(x2, y2), stroke_colour(), pdf._lineWidth))
        draw_line(x1, y1, x2, y2)

    def arc(x1: float, y1: float, x2: float, y2: float, startAng: float = 0, extent: float = 90) -> None:  # noqa: N803
        """Record an arc with its colour and width, then draw it.

        Args:
            x1: Left of its circle's box.
            y1: Bottom of the box.
            x2: Right of the box.
            y2: Top of the box.
            startAng: Start angle in degrees.
            extent: Sweep in degrees.

        """
        centre: Point = recorder.to_page((x1 + x2) / 2, (y1 + y2) / 2)
        arcs.append(Arc(centre, abs(x2 - x1) / 2, startAng, extent, stroke_colour(), pdf._lineWidth))
        draw_arc(x1, y1, x2, y2, startAng, extent)

    def path(shape: Any, stroke: int = 1, fill: int = 0, **kwargs: Any) -> None:
        """Record a path's points, rectangles and colours, then draw it.

        Args:
            shape: The ReportLab path.
            stroke: Stroke it.
            fill: Fill it.
            **kwargs: Further keyword arguments of `drawPath`.

        """
        points: list[Point] = []
        rects: list[Box] = []
        for operation in shape._code:
            *values, operator = operation.split()
            numbers: list[float] = [float(value) for value in values]
            if operator in ("m", "l", "c"):
                points.append(recorder.to_page(numbers[-2], numbers[-1]))
            elif operator == "re":
                x, y, w, h = numbers
                rects.append(recorder.page_box(x, y, x + w, y + h))
        paths.append(
            DrawnPath(
                tuple(points), tuple(rects), stroke_colour() if stroke else None, recorder.fill() if fill else None
            )
        )
        draw_path(shape, stroke=stroke, fill=fill, **kwargs)

    pdf.line = line
    pdf.arc = arc
    pdf.drawPath = path
    generator.PAGES[number - 1](pdf)
    return recorder, strokes, arcs, paths


def near(first: Point, second: Point, tolerance: float = 0.05) -> bool:
    """Say whether two points coincide.

    Args:
        first: A point.
        second: Another.
        tolerance: Largest distance counted as the same point.

    Returns:
        True when they do.

    """
    return math.dist(first, second) <= tolerance


def inside(point: Point, stroke: Stroke) -> bool:
    """Say whether a point lies on a square-on stroke, away from both its ends.

    Args:
        point: The point.
        stroke: An upright or level stroke.

    Returns:
        True when it does.

    """
    (x1, y1), (x2, y2) = stroke.start, stroke.end
    if abs(x1 - x2) < 0.01:
        return abs(point[0] - x1) < 0.05 and min(y1, y2) + 0.05 < point[1] < max(y1, y2) - 0.05
    if abs(y1 - y2) < 0.01:
        return abs(point[1] - y1) < 0.05 and min(x1, x2) + 0.05 < point[0] < max(x1, x2) - 0.05
    return False


def crossing(first: Stroke, second: Stroke) -> Point | None:
    """Find where an upright and a level stroke cross, away from all four ends.

    Args:
        first: A stroke.
        second: Another.

    Returns:
        The crossing, or None.

    """
    for upright, level in ((first, second), (second, first)):
        if abs(upright.start[0] - upright.end[0]) < 0.01 and abs(level.start[1] - level.end[1]) < 0.01:
            point: Point = (upright.start[0], level.start[1])
            if inside(point, upright) and inside(point, level):
                return point
    return None


def gap(first: Stroke, second: Stroke) -> float:
    """Measure the shortest distance between two square-on strokes.

    Args:
        first: A stroke.
        second: Another.

    Returns:
        The distance in points.

    """
    boxes: list[Box] = [
        (min(s.start[0], s.end[0]), min(s.start[1], s.end[1]), max(s.start[0], s.end[0]), max(s.start[1], s.end[1]))
        for s in (first, second)
    ]
    dx: float = max(0.0, max(boxes[0][0], boxes[1][0]) - min(boxes[0][2], boxes[1][2]))
    dy: float = max(0.0, max(boxes[0][1], boxes[1][1]) - min(boxes[0][3], boxes[1][3]))
    return math.hypot(dx, dy)


class Wiring(NamedTuple):
    """What page 2's drawing connects, traced from its strokes.

    Attributes:
        groups: Each connected piece: its stroke colours and every point a stroke ends at.
        problems: Anything that would let a reader see a join that is not there, or miss one that is.
        wires: The strokes counted as wiring.
        casings: The dark casings drawn under light lines.

    """

    groups: list[tuple[set[str], list[Point]]]
    problems: list[str]
    wires: list[Stroke]
    casings: list[Stroke]


def trace_wiring(generator: ModuleType, page: CanvasRecorder, strokes: list[Stroke], arcs: list[Arc]) -> Wiring:
    """Trace page 2's wiring: join strokes that share an end, meet at a dotted T, or continue over a hop.

    Only full-width strokes in a net colour, left of the notes column, are wiring. A T without a dot, a dot without a
    T, two colours meeting, an unhopped crossing, a hop over nothing and lines of two colours closer than 2 pt are
    problems.

    Args:
        generator: Loaded guide generator.
        page: The recorded page.
        strokes: Its straight lines.
        arcs: Its arcs.

    Returns:
        The connected pieces and the problems found.

    """
    width: float = generator._PAGE2_WIRE
    limit: float = generator.PAGE2_NOTES_X - 4
    colours: set[str] = set(PALETTE.values())

    def drawing(point: Point) -> bool:
        """Say whether a point lies in the drawing, left of the notes column.

        Args:
            point: The point.

        Returns:
            True when it does.

        """
        return point[0] < limit and point[1] > generator.PAGE2_SCHEMATIC_BOTTOM

    wires: list[Stroke] = [
        s for s in strokes if s.width == width and s.colour in colours and drawing(s.start) and drawing(s.end)
    ]
    casings: list[Stroke] = [s for s in strokes if s.colour == CASING_HEX and s.width > width and drawing(s.start)]
    hops: list[Arc] = [a for a in arcs if a.width == width and a.colour in colours and drawing(a.centre)]
    dots: list[Any] = [c for c in page.circles if 1.5 < c.radius < 4.0 and c.fill in colours and drawing((c.x, c.y))]
    parent: list[int] = list(range(len(wires) + len(hops)))

    def find(item: int) -> int:
        """Find an item's group.

        Args:
            item: Index.

        Returns:
            The group's root.

        """
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    problems: list[str] = []
    tees: list[Point] = []
    for i, first in enumerate(wires):
        for j in range(i + 1, len(wires)):
            second: Stroke = wires[j]
            shared: bool = any(near(a, b) for a in (first.start, first.end) for b in (second.start, second.end))
            tee: Point | None = next(
                (p for p, s in ((first.start, second), (first.end, second)) if inside(p, s)),
                next((p for p, s in ((second.start, first), (second.end, first)) if inside(p, s)), None),
            )
            if shared or tee is not None:
                if first.colour != second.colour:
                    problems.append(f"{first.colour} and {second.colour} lines meet at {first.start}")
                if tee is not None:
                    tees.append(tee)
                    if not any(near((d.x, d.y), tee) and d.fill == first.colour for d in dots):
                        problems.append(f"a {first.colour} T at {tee} has no junction dot")
                parent[find(i)] = find(j)
            elif crossing(first, second) is not None:
                problems.append(f"{first.colour} and {second.colour} lines cross at {crossing(first, second)} unhopped")
            elif first.colour != second.colour and gap(first, second) < 2.0:
                problems.append(f"{first.colour} and {second.colour} lines run {gap(first, second):.1f} pt apart")
    for index, hop in enumerate(hops, len(wires)):
        ends: tuple[Point, Point] = (
            (hop.centre[0], hop.centre[1] - hop.radius),
            (hop.centre[0], hop.centre[1] + hop.radius),
        )
        if (hop.start, hop.extent) != (-90, 180):
            problems.append(f"the hop at {hop.centre} is not a half circle across an upright line")
        for end in ends:
            joined: list[int] = [
                k for k, s in enumerate(wires) if s.colour == hop.colour and (near(s.start, end) or near(s.end, end))
            ]
            if not joined:
                problems.append(f"the hop at {hop.centre} does not continue a {hop.colour} line")
            for k in joined:
                parent[find(k)] = find(index)
        if not any(
            s.colour != hop.colour and abs(s.start[1] - s.end[1]) < 0.01 and inside(hop.centre, s) for s in wires
        ):
            problems.append(f"the hop at {hop.centre} crosses no other line")
    for dot in dots:
        if not any(near((dot.x, dot.y), tee) for tee in tees):
            problems.append(f"a dot at {(dot.x, dot.y)} marks no junction")
    groups: dict[int, tuple[set[str], list[Point]]] = {}
    for index, stroke in enumerate(wires):
        colour_set, points = groups.setdefault(find(index), (set(), []))
        colour_set.add(stroke.colour)
        points += [stroke.start, stroke.end]
    return Wiring(list(groups.values()), problems, wires, casings)


def group_of(wiring: Wiring, point: Point) -> int | None:
    """Find the connected piece a line ends in at a point.

    Args:
        wiring: The traced wiring.
        point: A terminal's point.

    Returns:
        The piece's index, or None when no line ends there.

    """
    found: set[int] = {index for index, (_, points) in enumerate(wiring.groups) if any(near(p, point) for p in points)}
    assert len(found) <= 1, f"lines of two pieces end at {point}"
    return found.pop() if found else None


def table_rows(page: CanvasRecorder, headings: tuple[str, ...], within: Box) -> list[tuple[str, ...]]:
    """Read a drawn table back: columns start at their headings, rows at the first column's lines.

    Args:
        page: The recorded page.
        headings: The table's headings, left to right.
        within: A page area holding the table and nothing else that starts in its first column.

    Returns:
        Each row's cells, each cell's lines joined by spaces.

    """
    strings: list[DrawnString] = page.within(within)
    heads: list[DrawnString] = [
        next(s for s in strings if s.text == h and s.font == "Helvetica-Bold") for h in headings
    ]
    starts: list[float] = [head.anchor[0] for head in heads]
    top: float = heads[0].anchor[1]
    body: list[DrawnString] = [s for s in strings if s.anchor[1] < top - 1 and s.box[0] >= starts[0] - 0.5]

    def column(item: DrawnString) -> int:
        """Name the column a string is in.

        Args:
            item: A string of the table.

        Returns:
            The column's index.

        """
        return max(index for index, start in enumerate(starts) if item.box[0] >= start - 0.5)

    firsts: list[float] = sorted({s.anchor[1] for s in body if column(s) == 0}, reverse=True)
    rows: list[tuple[str, ...]] = []
    for index, baseline in enumerate(firsts):
        below: float = firsts[index + 1] if index + 1 < len(firsts) else -1.0
        cells: list[str] = []
        for number in range(len(starts)):
            lines: list[DrawnString] = sorted(
                (s for s in body if column(s) == number and below < s.anchor[1] <= baseline + 0.01),
                key=lambda s: -s.anchor[1],
            )
            cells.append(" ".join(s.text for s in lines))
        rows.append(tuple(cells))
    return rows


def card_boxes(page: CanvasRecorder) -> list[Box]:
    """List the page's cards.

    Args:
        page: The recorded page.

    Returns:
        Each card's box.

    """
    return [rect.box for rect in page.rects if rect.rounded and rect.fill == CARD_HEX]


def card_with(page: CanvasRecorder, title: str) -> Box:
    """Find the card whose title starts with a text.

    Args:
        page: The recorded page.
        title: The start of its title.

    Returns:
        The card's box.

    """
    heading: DrawnString = next(s for s in page.strings if s.text.startswith(title))
    return next(box for box in card_boxes(page) if contains(box, heading.box))


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    """Load the guide generator once for the module.

    Returns:
        The generator.

    """
    return load_generator()


def test_page_2_drawing_traces_every_net_of_the_specification_and_joins_nothing_else(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Each net is one connected piece in its spec colour reaching exactly its terminals; nothing else is wired.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page, strokes, arcs, _ = record_strokes(generator, 2, tmp_path)
    wiring: Wiring = trace_wiring(generator, page, strokes, arcs)
    assert wiring.problems == []
    points: dict[str, Point] = generator._page2_terminals()
    seen: dict[int, str] = {}
    for net, terminals in SPEC_NETS.items():
        found: set[int | None] = {group_of(wiring, points[terminal]) for terminal in terminals}
        assert len(found) == 1, (net, found)
        group: int | None = found.pop()
        assert group is not None, net
        assert group not in seen, f"{net} and {seen.get(group)} are drawn joined"
        seen[group] = net
        assert wiring.groups[group][0] == {PALETTE[SPEC_NET_COLOURS[net]]}, net
    assert len(wiring.groups) == len(SPEC_NETS), "a line joins no terminal"
    free: list[str] = [*SPEC_ALONE, JOINED_ON_MODULE, *(f"PI.{pin}" for pin in range(1, 15) if pin not in SPEC_PI_PINS)]
    for terminal in free:
        assert group_of(wiring, points[terminal]) is None, terminal
        assert not any(inside(points[terminal], stroke) for stroke in wiring.wires), terminal


def test_page_2_crossings_hop_and_light_lines_have_a_dark_casing(generator: ModuleType, tmp_path: Path) -> None:
    """Every crossing of two nets is a hop (the drawing has some), and each white segment lies on a dark casing.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page, strokes, arcs, _ = record_strokes(generator, 2, tmp_path)
    wiring: Wiring = trace_wiring(generator, page, strokes, arcs)
    hops: list[Arc] = [a for a in arcs if a.width == generator._PAGE2_WIRE and a.centre[0] < generator.PAGE2_NOTES_X]
    assert len(hops) >= 10
    white: list[Stroke] = [s for s in wiring.wires if s.colour == PALETTE["white"]]
    assert white
    for stroke in white:
        assert any(
            {casing.start, casing.end} == {stroke.start, stroke.end} and casing.width >= stroke.width + 1.5
            for casing in wiring.casings
        ), stroke


def test_page_2_line_ends_carry_the_labels_of_their_terminals(generator: ModuleType, tmp_path: Path) -> None:
    """Pi pins are numbered discs in their wire's colour, pads carry their labels, CN105's lines start at their pins.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 2, tmp_path)
    points: dict[str, Point] = generator._page2_terminals()
    pin_colour: dict[str, str] = {pin: PALETTE[colour] for pin, _, _, colour in SPEC_PI_ROWS}
    for pin in range(1, 15):
        x, y = points[f"PI.{pin}"]
        number: list[DrawnString] = [s for s in page.find(str(pin)) if abs(s.anchor[0] - x) < 0.01]
        if pin in SPEC_PI_PINS:
            assert [c for c in page.circles if near((c.x, c.y), (x, y)) and c.fill == pin_colour[str(pin)]], pin
            assert [s for s in number if abs(s.anchor[1] - y) < 4], pin
        else:
            # Unused pins are numbered above (even, edge row) or below (odd) the header.
            assert [s for s in number if (s.anchor[1] - y > 6) == (pin % 2 == 0) and abs(s.anchor[1] - y) < 16], pin
    for even, odd in ((2, 1), (4, 3), (14, 13)):
        assert points[f"PI.{even}"][0] == points[f"PI.{odd}"][0] and points[f"PI.{even}"][1] > points[f"PI.{odd}"][1]
    assert [points[f"PI.{pin}"][0] for pin in (1, 3, 5, 7, 9, 11, 13)] == sorted(
        points[f"PI.{pin}"][0] for pin in (1, 3, 5, 7, 9, 11, 13)
    )
    for terminal, label in SPEC_PAD_LABELS.items():
        x, y = points[terminal]
        assert [c for c in page.circles if near((c.x, c.y), (x, y)) and c.fill == PAD_HOLE_HEX], terminal
        assert [s for s in page.find(label) if abs(s.anchor[0] - x) < 0.01 and abs(s.anchor[1] - y) < 14], terminal
    rows: dict[str, list[float]] = {}
    for terminal, (x, y) in points.items():
        if terminal.startswith(("LLC.", "BUCK.")):
            rows.setdefault(terminal.split(".")[0] + ("HV" if "HV" in terminal else ""), []).append(y)
    assert all(len(set(heights)) == 1 for heights in rows.values())
    assert rows["LLCHV"][0] > rows["LLC"][0]
    order: dict[str, list[str]] = {
        "BUCK": ["BUCK.GND", "BUCK.5V", "BUCK.Vin", "BUCK.En"],
        "LV": ["LLC.LV1", "LLC.LV2", "LLC.LV", "LLC.GND_LV", "LLC.LV3", "LLC.LV4"],
        "HV": ["LLC.HV1", "LLC.HV2", "LLC.HV", "LLC.GND_HV", "LLC.HV3", "LLC.HV4"],
    }
    for names in order.values():
        xs: list[float] = [points[name][0] for name in names]
        assert xs == sorted(xs) and len(set(xs)) == len(xs), names
    for pin, signal, _ in SPEC_CN105:
        x, y = points[f"CN105.{pin}"]
        assert [s for s in page.find(f"{pin}  {signal}") if s.box[2] < x and abs(s.anchor[1] - y) < 4], pin
    assert [points[f"CN105.{pin}"][1] for pin, _, _ in SPEC_CN105] == sorted(
        (points[f"CN105.{pin}"][1] for pin, _, _ in SPEC_CN105), reverse=True
    )
    for core in ("red", "black", "yellow", "white", "blue"):
        assert page.find(core), core
    resistor: list[Any] = [r for r in page.rects if r.rounded and r.fill == "#f4d6a5"]
    assert len(resistor) == 1
    assert points["R1.a"][0] < resistor[0].box[0] < resistor[0].box[2] < points["R1.b"][0]
    assert resistor[0].box[1] < points["R1.a"][1] < resistor[0].box[3]
    assert [s for s in page.find("R1, 1 kOhm") if points["R1.a"][0] < s.anchor[0] < points["R1.b"][0]]
    assert [s for s in page.find("LED") if points["LED.A"][0] < s.anchor[0] < points["LED.K"][0]]
    assert points["LED.A"][0] < points["LED.K"][0] and points["R1.b"][0] < points["LED.A"][0]


def test_page_2_led_symbol_points_from_r1_to_the_cathode(generator: ModuleType, tmp_path: Path) -> None:
    """The LED's triangle has its base on the anode (R1's side) and its bar on the cathode (pin 9's side).

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    _, _, _, paths = record_strokes(generator, 2, tmp_path)
    points: dict[str, Point] = generator._page2_terminals()
    anode, cathode = points["LED.A"], points["LED.K"]
    red: list[DrawnPath] = [
        path
        for path in paths
        if path.fill == "#dc2626"
        and all(anode[0] - 1 <= x <= cathode[0] + 1 and abs(y - anode[1]) < 8 for x, y in path.points)
    ]
    triangles: list[DrawnPath] = [path for path in red if len(path.points) == 3 and not path.rects]
    assert len(triangles) == 1
    base: list[Point] = [point for point in triangles[0].points if abs(point[0] - anode[0]) < 0.01]
    apex: list[Point] = [point for point in triangles[0].points if abs(point[1] - anode[1]) < 0.01]
    assert len(base) == 2 and len(apex) == 1 and abs(apex[0][0] - cathode[0]) < 2.5
    bars: list[Box] = [box for path in red for box in path.rects]
    assert len(bars) == 1 and bars[0][0] < cathode[0] + 0.01 and cathode[0] - bars[0][2] < 0.01
    assert bars[0][3] - bars[0][1] > 8


def test_page_2_netlist_table_is_the_specifications_netlist_in_its_colours(
    generator: ModuleType, tmp_path: Path
) -> None:
    """The netlist card lists the thirteen nets in order, what each joins and the colour it is drawn in.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 2, tmp_path)
    rows: list[tuple[str, ...]] = table_rows(page, ("Net", "Joins", "Colour"), card_with(page, "2. Netlist"))
    assert [row[0] for row in rows] == list(SPEC_NETS)
    for net, joins, colour in rows:
        assert frozenset(joins.split(", ")) == SPEC_JOINS[net], net
        assert colour == SPEC_NET_COLOURS[net], net
    text: str = page.text()
    assert (
        "The two data lines run at 2400 baud, 8 data bits, even parity, 1 stop bit, on the Pi's /dev/serial0." in text
    )


def test_page_2_pin_tables_give_cn105_cores_and_pi_wires(generator: ModuleType, tmp_path: Path) -> None:
    """The pins card has CN105's five pins with their core colours and the seven Pi pins with net and wire colour.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 2, tmp_path)
    card: Box = card_with(page, "3. The pins")
    split: float = next(s for s in page.strings if s.text.startswith("The Pi pins used")).anchor[1]
    cn105: list[tuple[str, ...]] = table_rows(
        page, ("Pin", "Signal", "What it is", "Core"), (card[0], split + 2, card[2], card[3])
    )
    assert [(pin, signal, core) for pin, signal, _, core in cn105] == list(SPEC_CN105)
    assert cn105[3][2] == "data from the unit" and cn105[4][2] == "data into the unit"
    pi: list[tuple[str, ...]] = table_rows(page, ("Pin", "Signal", "Net", "Wire"), (card[0], card[1], card[2], split))
    assert pi == list(SPEC_PI_ROWS)
    assert "The Pi pins used: seven wires" in page.texts()
    swatches: list[str] = [
        rect.fill
        for rect in page.rects
        if not rect.rounded
        and contains(card, rect.box)
        and rect.fill in PALETTE.values()
        and rect.box[2] - rect.box[0] == pytest.approx(7.5)
        and rect.box[3] - rect.box[1] == pytest.approx(7.5)
    ]
    expected: list[str] = [PALETTE[core] for _, _, core in SPEC_CN105] + [PALETTE[row[3]] for row in SPEC_PI_ROWS]
    assert swatches == expected


def test_page_2_lists_every_difference_and_where_the_colours_differ(generator: ModuleType, tmp_path: Path) -> None:
    """Card 4 numbers the six differences of section 1.3; the notes say where the colours and drawing differ.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page, strokes, arcs, _ = record_strokes(generator, 2, tmp_path)
    card: Box = card_with(page, "4. What differs from MiniSplitPi")
    markers: list[DrawnString] = [s for s in page.within(card) if s.font == "Helvetica-Bold" and s.text.isdigit()]
    assert [s.text for s in markers] == ["1", "2", "3", "4", "5", "6"]
    lines: list[DrawnString] = [s for s in page.within(card) if s.font == "Helvetica" and s.box[0] > markers[0].box[2]]
    items: list[str] = []
    for index, marker in enumerate(markers):
        below: float = markers[index + 1].anchor[1] if index + 1 < len(markers) else -1.0
        items.append(" ".join(s.text for s in lines if below < s.anchor[1] <= marker.anchor[1] + 0.01))
    for item, phrases in zip(items, SPEC_DIFFERENCES, strict=True):
        for phrase in phrases:
            assert phrase in item, (phrase, item)
    notes: str = " ".join(s.text for s in page.strings if s.box[0] >= generator.PAGE2_NOTES_X - 1 and s.box[1] > 380)
    for phrase in (
        'Laid out like the wiring diagram at the end of "Hardware" in MiniSplitPi\'s write-up (its address is under '
        "the drawing), so you can lay the two side by side.",
        "A dot: the lines are joined.",
        "A hop: the lines cross; they are not joined.",
        "A white line has a dark edge",
        "its TX line is green on both sides of the level converter (here white on the cable side, as the core is "
        "white, and green on the Pi side)",
        "its 3.3 V line is pink (here purple)",
        "its LED lines are pink and black (here grey and brown)",
        "No line goes to the buck's En",
        "level converter's HV3, HV4, LV3 and LV4",
        "two GND pads are joined on the module",
        "Pi pins without a disc stay free, 13 and 14 included.",
    ):
        assert phrase in notes, phrase
    # The write-up's address is printed on this page, once, on one line under the drawing: inside card 1 and left of
    # the notes column. The note refers to no other page.
    drawing: Box = card_with(page, "1. The circuit, drawn like MiniSplitPi's")
    address: list[DrawnString] = [
        s
        for s in page.strings
        if s.text == "MiniSplitPi's write-up: https://www.zakon.org/robert/projects/MiniSplitPi/"
    ]
    assert len(address) == 1
    assert contains(drawing, address[0].box, slack=0.0)
    assert address[0].box[2] < generator.PAGE2_NOTES_X
    assert [s.text for s in page.strings if "zakon.org" in s.text] == [address[0].text]
    # It stays clear of the drawing by 5 pt, the gap the drawing keeps between its own lines: below every wire that
    # runs over it, and left of the brown line that comes down to pin 9.
    box: Box = address[0].box
    clearance: float = 5.0
    wires: list[Stroke] = trace_wiring(generator, page, strokes, arcs).wires
    over: list[Stroke] = [
        s for s in wires if max(s.start[0], s.end[0]) >= box[0] and min(s.start[0], s.end[0]) <= box[2]
    ]
    assert over, "No wire runs over the address line: check that it is still printed under the drawing."
    assert box[3] + clearance <= min(min(s.start[1], s.end[1]) for s in over), (
        "The address line under the drawing comes too close to a wire above it: move it down or shorten it."
    )
    brown: list[Stroke] = [s for s in wires if s.colour == PALETTE[SPEC_NET_COLOURS["LED_RETURN"]]]
    assert brown, "The brown line to pin 9 is not drawn."
    assert box[2] + clearance <= min(min(s.start[0], s.end[0]) for s in brown), (
        "The address line under the drawing runs into the brown line to pin 9: shorten it or move it left."
    )
    # The set-up's differences, so that "every difference is on page 2" holds beyond the wiring too.
    card_text: str = " ".join(" ".join(s.text for s in page.within(card)).split())
    assert (
        "Software (page 4): Bluetooth is off for the full UART, as in MiniSplitPi; audio, camera and display detection "
        "are off; the Pi's own LED is left as it is." in card_text
    )


def text_stays_in_its_cards(page: CanvasRecorder, generator: ModuleType) -> None:
    """Assert that no two strings overlap and every string between header and footer lies inside one card or note.

    Args:
        page: The recorded page.
        generator: The guide generator.

    """
    assert overlapping_strings(page.strings) == []
    note_fills: set[str] = {fill for fill, _, _ in generator.NOTE_TONES.values()}
    cards: list[Box] = card_boxes(page) + [rect.box for rect in page.rects if rect.rounded and rect.fill in note_fills]
    for item in page.strings:
        if generator.CONTENT_BOTTOM - 10 < item.box[1] and item.box[3] < generator.CONTENT_TOP + 5:
            assert any(contains(card, item.box, slack=0.0) for card in cards), item
            assert item.size >= (7.5 if item.font == "Helvetica" else 6.0), item
        assert retired_phrases(item.text) == [], item.text
    assert retired_phrases(page.text()) == []


@pytest.mark.parametrize("number", [2, 3])
def test_pages_2_and_3_keep_text_apart_inside_their_cards(generator: ModuleType, tmp_path: Path, number: int) -> None:
    """No two strings overlap, each lies in a card, body text is 7.5 pt or more and no retired word is printed.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.
        number: Page number.

    """
    text_stays_in_its_cards(record_page(generator, number, tmp_path), generator)


@pytest.mark.parametrize(
    ("number", "keys"),
    [
        (2, ("pi-setup",)),
        (
            3,
            (
                "case-print",
                "wire-prep",
                "meter-checks",
                "cable-measure",
                "cable",
                "install",
                "commissioning",
            ),
        ),
    ],
)
def test_page_references_follow_the_page_table(
    generator: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int, keys: tuple[str, ...]
) -> None:
    """Every cross-reference comes from the page table: renumbering the table renumbers the references.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.
        monkeypatch: Restores the page table's lookup.
        number: Page number.
        keys: The pages it refers to.

    """
    numbers: dict[str, int] = {page.key: page.number for page in generator.GUIDE_PAGES}
    found: set[str] = set(re.findall(r"\bpage \d+\b", record_page(generator, number, tmp_path).text()))
    assert found == {f"page {numbers[key]}" for key in keys}
    monkeypatch.setattr(generator, "page_number", lambda key: numbers[key] + 40)
    moved: set[str] = set(re.findall(r"\bpage \d+\b", record_page(generator, number, tmp_path).text()))
    assert moved == {f"page {numbers[key] + 40}" for key in keys}


def test_page_2_wiring_check_refuses_drawings_that_misread(
    generator: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The generator stops on a line to a wrong pad, two nets touching, a crossing at an end, or a broken net.

    Args:
        generator: The guide generator.
        monkeypatch: Restores the routes.

    """
    points: dict[str, Point] = generator._page2_terminals()
    routes: tuple[tuple[str, tuple[Point, ...]], ...] = generator._page2_routes(points)
    generator._page2_check_wiring(generator._page2_segments(routes), points)

    def changed(net: str, index: int, new: tuple[Point, ...]) -> tuple[tuple[str, tuple[Point, ...]], ...]:
        """Replace one line of the routes.

        Args:
            net: Its net.
            index: Which of that net's lines.
            new: Its new points.

        Returns:
            The routes with that line replaced.

        """
        lines: list[tuple[str, tuple[Point, ...]]] = list(routes)
        position: int = [i for i, (name, _) in enumerate(lines) if name == net][index]
        lines[position] = (net, new)
        return tuple(lines)

    blue: tuple[Point, ...] = dict(routes)["PI_TX"]
    pin12: Point = points["PI.12"]
    pin6: Point = points["PI.6"]
    cases: list[tuple[tuple[tuple[str, tuple[Point, ...]], ...], str]] = [
        (changed("12V_IN", 0, (points["CN105.1"], points["F1.out"])), "overlap|on that net|touch|cross|come"),
        (changed("PI_TX", 0, (*blue[:2], (pin12[0], blue[2][1]), pin12)), "not on that net"),
        (changed("GND", 2, ((pin6[0] + 3, generator._PAGE2_LANES["GND"]), (pin6[0] + 3, pin6[1]))), "on nothing"),
        (changed("UNIT_TX", 0, (*dict(routes)["UNIT_TX"][:2], points["LLC.HV1"])), "not square|come|on that net"),
        (changed("GND", 1, (points["BUCK.GND"], (points["BUCK.GND"][0], points["CN105.2"][1] + 20))), "ends at"),
    ]
    for broken, message in cases:
        with pytest.raises(ValueError, match=message):
            generator._page2_check_wiring(generator._page2_segments(broken), points)


def test_page_3_parts_table_lists_one_controllers_parts_with_quantities(generator: ModuleType, tmp_path: Path) -> None:
    """Card 1 lists every part of one controller with how many it takes, and points to the case and the BOM.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 3, tmp_path)
    card: Box = card_with(page, "1. The parts of one controller")
    assert table_rows(page, ("Part", "What it is", "How many"), card) == list(SPEC_PARTS)
    assert (
        "Parts sorted. Choose F1 only after the load test. Identify LV, the LED's flat cathode and all seven wires."
        in " ".join(page.text().split())
    )
    # The helper is needed at first power as well as at commissioning: both pages probe a powered board while the
    # helper works the breaker (the final safety review of round 3).
    assert (
        "Also the printed base and lid (page 6), the WebUI host (page 21) and a helper (page 19, page 21); the tools "
        "are in card 6. The bill of materials (docs/bom) lists every part and tool."
        in " ".join(" ".join(s.text for s in page.within(card)).split())
    )


def test_page_3_draws_both_boards_with_their_pads_in_the_boards_order(generator: ModuleType, tmp_path: Path) -> None:
    """Card 2: the buck's four pads in a row, the level converter's HV row above its LV row, 2.54 mm apart.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 3, tmp_path)
    card: Box = card_with(page, "2. The two converter boards")
    scale: float = generator._PAGE3_MODULE_SCALE
    pads: list[Any] = [c for c in page.circles if contains(card, (c.x, c.y, c.x, c.y)) and c.fill == PAD_HOLE_HEX]
    assert len(pads) == 4 + 12
    labels: list[DrawnString] = [s for s in page.within(card) if s.font == "Helvetica-Bold" and s.fill == "#ffffff"]

    def row(texts: tuple[str, ...], left: float, right: float) -> list[DrawnString]:
        """Find one row of pad labels, left to right, inside an x range.

        Args:
            texts: The labels expected, left to right.
            left: Lowest x.
            right: Highest x.

        Returns:
            The labels found in the row, left to right.

        """
        found: list[DrawnString] = sorted(
            (s for s in labels if s.text in texts and left < s.anchor[0] < right), key=lambda s: s.anchor[0]
        )
        return found

    buck_name: DrawnString = next(s for s in page.within(card) if s.text == "Buck converter")
    level_name: DrawnString = next(s for s in page.within(card) if s.text == "Level converter")
    middle: float = (buck_name.anchor[0] + level_name.anchor[0]) / 2
    buck: list[DrawnString] = row(("GND", "5V", "Vin", "En"), card[0], middle)
    assert [s.text for s in buck] == ["GND", "5V", "Vin", "En"]
    assert len({round(s.anchor[1], 2) for s in buck}) == 1
    for first, second in zip(buck, buck[1:], strict=False):
        assert second.anchor[0] - first.anchor[0] == pytest.approx(2.54 * scale)
    level: list[DrawnString] = row(
        ("HV1", "HV2", "HV", "GND", "HV3", "HV4", "LV1", "LV2", "LV", "LV3", "LV4"), middle, card[2]
    )
    upper: float = max(s.anchor[1] for s in level)
    hv: list[str] = [s.text for s in level if s.anchor[1] == upper]
    lv: list[str] = [s.text for s in level if s.anchor[1] != upper]
    assert hv == ["HV1", "HV2", "HV", "GND", "HV3", "HV4"]
    assert lv == ["LV1", "LV2", "LV", "GND", "LV3", "LV4"]
    hv_pads: list[float] = [c.y for c in pads if c.x > middle and c.y > min(c.y for c in pads if c.x > middle) + 1]
    lv_pads: list[float] = [c.y for c in pads if c.x > middle and c.y not in hv_pads]
    assert len(hv_pads) == len(lv_pads) == 6
    assert hv_pads[0] - lv_pads[0] == pytest.approx(10.16 * scale)
    text: str = " ".join(s.text for s in page.within(card))
    for phrase in (
        "Adafruit 4739 (MPM3610, 5 V)",
        "SparkFun BOB-12009",
        "Component side up, pads nearest you.",
        "HV row: the unit's side. LV row: the Pi's side.",
        # MiniSplitPi's photo shows a black board, Adafruit's product photos a purple one. The face that goes up is
        # named by a part the reader can see, not by where the labels are printed.
        "Black or purple (drawn purple); its converter chip is on the component side.",
        "6 to 21 V in, 5.07 V out",
        "1.2 A",
        "En is pulled up on the board, so the converter is on: solder its pin for support and join nothing to it.",
        "two are used (TX and RX)",
        "the two GND pads are joined on the board",
        # Specification section 1.4's sizes, which the page works out from the modules' fields.
        "10.16 x 17.145 mm; four pads in a row at one short edge, 2.54 mm apart.",
        # The layout was checked with the product page's larger outline too.
        "About 15.2 x 12.7 mm; the layout also clears the product page's 16.05 x 13.33 mm.",
        "Rows of six pads 10.16 mm apart",
    ):
        assert phrase in text, phrase


def test_page_3_led_card_marks_the_flat_as_the_cathode(generator: ModuleType, tmp_path: Path) -> None:
    """The cathode label sits by the flat side's lead; the text warns about lead length and gives the diode test.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page, _, _, paths = record_strokes(generator, 3, tmp_path)
    card: Box = card_with(page, "3. The LED")
    leads: list[Any] = sorted(
        (c for c in page.circles if contains(card, (c.x, c.y, c.x, c.y)) and c.fill == "#e5e7eb"), key=lambda c: c.x
    )
    assert len(leads) == 2 and leads[1].x - leads[0].x == pytest.approx(2.54 * generator._PAGE3_LED_SCALE)
    # The rim is an arc that stops short at the flat: the flat is the chord from its last point back to its first.
    rims: list[DrawnPath] = [
        path
        for path in paths
        if path.fill == "#ef4444" and all(contains(card, (*point, *point)) for point in path.points)
    ]
    assert len(rims) == 1
    flat: Point = (
        (rims[0].points[0][0] + rims[0].points[-1][0]) / 2,
        (rims[0].points[0][1] + rims[0].points[-1][1]) / 2,
    )
    assert flat[0] > leads[1].x and math.dist(flat, (leads[1].x, leads[1].y)) < math.dist(
        flat, (leads[0].x, leads[0].y)
    )
    anode: DrawnString = page.find("anode (+)")[0]
    cathode: DrawnString = page.find("cathode (-)")[0]
    assert anode.box[2] < leads[0].x and cathode.box[0] > leads[1].x
    assert page.find("the flat")[0].box[0] > leads[1].x and page.find("round side")[0].box[2] < leads[0].x
    text: str = " ".join(s.text for s in page.within(card))
    for phrase in (
        "The flat on the rim marks the cathode (-).",
        "Do not go by lead length: on this LED the longer lead is the cathode.",
        # Where the long-cathode claim comes from.
        'The datasheet DigiKey links: "cathode long as MV5X5X".',
        "Confirm with the meter's diode test before soldering: red on the anode, black on the cathode",
        "about 1.6 to 1.9 V",
        # A meter that cannot light a red LED reads open both ways: the flat decides, and a reversed LED is harmless.
        "Open both ways: the meter cannot light it; go by the flat. A reversed LED is unharmed, only dark in the LED "
        "test.",
    ):
        assert phrase in text, phrase
    # Specification 2.1, corrected: the LED sits low again, so the card says nothing of its height or its legs.
    assert text.endswith("A reversed LED is unharmed, only dark in the LED test."), text
    assert "12 mm" not in text and "legs" not in text


def test_page_3_resistor_card_reads_the_bands_as_1_kohm(generator: ModuleType, tmp_path: Path) -> None:
    """R1 is drawn with brown, black, red and gold bands; the table reads them; the text sends to check K10.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 3, tmp_path)
    card: Box = card_with(page, "4. R1, the 1 kOhm resistor")
    bands: list[Any] = sorted(
        (r for r in page.rects if not r.rounded and contains(card, r.box) and r.box[2] - r.box[0] < 6),
        key=lambda r: r.box[0],
    )
    assert [band.fill for band in bands] == [BAND_HEX[colour] for _, colour, _ in SPEC_BANDS]
    assert table_rows(page, ("Band", "Colour", "Means"), card) == list(SPEC_BANDS)
    text: str = " ".join(s.text for s in page.within(card))
    assert "1, 0, x 100 = 1 kOhm" in text and "either way round" in text and "(check K10, page 13)" in text


def test_page_3_plug_numbers_five_cavities_each_with_its_core_colour(generator: ModuleType, tmp_path: Path) -> None:
    """Cavities 1 to 5 left to right, each core's colour named under it and drawn in it; cavity 1 is to be checked.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page, _, _, paths = record_strokes(generator, 3, tmp_path)
    card: Box = card_with(page, "5. The CN105 plug")
    strings: list[DrawnString] = page.within(card)
    numbers: list[DrawnString] = sorted(
        (s for s in strings if s.text in {"1", "2", "3", "4", "5"} and s.font == "Helvetica-Bold"),
        key=lambda s: s.anchor[0],
    )
    assert [s.text for s in numbers] == [cavity for cavity, _ in SPEC_CAVITIES]
    for number, (_, core) in zip(numbers, SPEC_CAVITIES, strict=True):
        under: list[DrawnString] = [s for s in strings if s.text == core and abs(s.box[2] - number.anchor[0]) < 6]
        assert under and under[0].box[3] < number.box[1] - 18, core
        drawn: list[DrawnPath] = [
            path
            for path in paths
            if path.stroke == PALETTE[core] and all(abs(x - number.anchor[0]) < 0.01 for x, _ in path.points)
        ]
        assert drawn and all(y < number.box[1] for path in drawn for _, y in path.points), core
    text: str = " ".join(s.text for s in strings)
    for phrase in (
        "Cavity n takes the core of CN105 pin n; all five are used.",
        "cavity 1",
        "(page 10, page 11)",
        "Plugged in, the red core must enter on the side of that 1 (page 19).",
        "Two colours come twice: black (wire A10, core C10) and blue (wire A3, core J3).",
    ):
        assert phrase in text, phrase


def test_page_3_tools_card_lists_every_tool_the_pages_use(generator: ModuleType, tmp_path: Path) -> None:
    """Card 6 lists the tools and supplies that later pages ask for, so that a reader can get them before starting.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 3, tmp_path)
    card: Box = card_with(page, "6. Tools and supplies")
    text: str = " ".join(s.text for s in page.within(card))
    for phrase in (
        "Soldering iron, stand, rosin-core solder, desoldering braid, eye protection and fume extraction",
        "a 26 AWG wire stripper",
        "a crimp tool, the DxCRIMP kit's JST-PH die or JST WC-620 (page 11)",
        "masking tape, paint, a cleaning wipe and a cardboard box to rest the case on",
        "flush cutters, pliers, a 26 AWG wire stripper",
        "a multimeter with continuity, resistance, DC volts and diode test",
        "a JST B05B-PASK test header",
        "a current-limited 12 V bench supply, insulated leads and an inrush recorder",
        "an M2.5 tap and tap wrench; a screwdriver",
        "a magnifier, calipers and a tape measure",
        "a 2.1 kg weight",
        # The power meter page 4 uses on the desk is a tool too (the final cold read of round 3).
        "a USB supply and cable, and a USB power meter if you have one, for the desk setup only",
        "If crimping fails: the factory-crimped leads, heat-shrink tubing and a heat gun.",
    ):
        assert phrase in text, phrase


def test_page_3_wires_card_gives_each_pi_pin_its_colour(generator: ModuleType, tmp_path: Path) -> None:
    """Seven wires, one per used Pi pin, each named with its colour and drawn in it; none red, yellow or white.

    Args:
        generator: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    page, _, _, paths = record_strokes(generator, 3, tmp_path)
    card: Box = card_with(page, "7. The seven wires to the Pi")
    strings: list[DrawnString] = page.within(card)
    for pin, _, _, colour in SPEC_PI_ROWS:
        label: DrawnString = next(s for s in strings if s.text == f"Pi pin {pin}:")
        named: list[DrawnString] = [s for s in strings if s.text == colour and abs(s.anchor[1] - label.anchor[1]) < 0.1]
        assert named and named[0].box[0] > label.box[2], pin
        drawn: list[DrawnPath] = [
            path
            for path in paths
            if path.stroke == PALETTE[colour]
            and all(
                abs(y - label.anchor[1] - 2.6) < 0.05 and label.box[0] - 70 < x < label.box[0] for x, y in path.points
            )
        ]
        assert drawn, pin
    assert len([s for s in strings if s.text.startswith("Pi pin ")]) == len(SPEC_PI_ROWS)
    text: str = " ".join(s.text for s in strings)
    for phrase in (
        "Jumpers from the ELEGOO jumper kit, cut to length (page 7); the female end goes on the Pi.",
        "No wire to the Pi is red, yellow or white: those are the cable's colours, and its red core carries 12 V.",
    ):
        assert phrase in text, phrase
