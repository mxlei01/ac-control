"""Check guide pages 7, 8, 9, 13, 14 and 20 against the build specification.

Pages 7, 8 and 9 prepare and solder the board and seven Pi wires; page 13 runs the twelve meter checks before power;
page 14 assembles the case; and page 20 plugs the seven wires onto the enlarged Pi header, checks the power pins on
continuity and leaves the lid off. Every expected value is typed here as a literal, never imported from the generator.

"""

from __future__ import annotations

import math
import re
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

import pytest

from tests.guide_support import (
    PT_PER_MM,
    Box,
    CanvasRecorder,
    DrawnString,
    Point,
    contains,
    load_generator,
    new_canvas,
    overlapping_strings,
    retired_phrases,
)

PITCH: float = 2.54
COLUMN_Y: dict[str, float] = dict(
    zip("ABCDEFGHIJ", (-13.97, -11.43, -8.89, -6.35, -3.81, 3.81, 6.35, 8.89, 11.43, 13.97), strict=True)
)
BOARD_HALF: Point = (25.4, 19.05)
SPEC_BOARD_PARTS: tuple[tuple[str, int, int, tuple[str, ...]], ...] = (
    ("Link", 1, 2, ("B6", "B10")),
    ("R1", 3, 4, ("J9", "J15")),
    ("Buck converter", 5, 8, ("E10", "E11", "E12", "E13")),
    (
        "Level converter",
        9,
        20,
        ("D3", "D4", "D5", "D6", "D7", "D8", "F3", "F4", "F5", "F6", "F7", "F8"),
    ),
    ("LED", 21, 22, ("H15", "H16")),
)
SPEC_STEPS: tuple[tuple[str, int, int, tuple[str, ...]], ...] = (
    *SPEC_BOARD_PARTS,
    ("Pi wires", 23, 29, ("A3", "A4", "A5", "A10", "A11", "I9", "J16")),
    ("Cable cores", 30, 34, ("C10", "C12", "J5", "H4", "J3")),
)
SPEC_SOLDER_ORDER: tuple[str, ...] = tuple(hole for *_, holes in SPEC_STEPS for hole in holes)
SPEC_WIRES: tuple[tuple[int, str, str, str, str], ...] = (
    (8, "GPIO14 (TXD)", "A3", "blue", "65 mm"),
    (10, "GPIO15 (RXD)", "A4", "green", "65 mm"),
    (1, "3.3 V", "A5", "purple", "75 mm"),
    (6, "GND", "A10", "black", "85 mm"),
    (4, "5 V", "A11", "orange", "85 mm"),
    (11, "GPIO17", "I9", "grey", "100 mm"),
    (9, "GND", "J16", "brown", "125 mm"),
)
SPEC_CORES: tuple[tuple[int, str, str, str, str], ...] = (
    (2, "GND", "black", "C10", "55 mm"),
    (1, "+12 V", "red", "C12", "55 mm"),
    (3, "+5 V", "yellow", "J5", "105 mm"),
    (4, "TX", "white", "H4", "105 mm"),
    (5, "RX", "blue", "J3", "105 mm"),
)
SPEC_CHECKS: dict[str, tuple[str, str, str]] = {
    "K1": ("plug contact 1 to C12, 2 to C10, 3 to J5, 4 to H4, 5 to J3", "Each beeps", "a bad crimp"),
    "K2": (
        "every pair of plug contacts, red on the lower number",
        "3-4 and 3-5 about 10 kOhm, 4-5 about 20 kOhm",
        "between cores",
    ),
    "K3": ("C12 (or the buck's Vin pin) to A11 (or the buck's 5V pin)", "No beep", "put 12 V on the Pi"),
    "K4": (
        "C12 (or the buck's Vin pin) to E13 (the buck's En pin)",
        "No beep (resistance mode: about 100 kOhm, the module's own pull-up)",
        "between rows 12 and 13, or between the Vin and En pads on top of the buck: it puts 12 V straight onto En",
    ),
    "K5": (
        "red probe on A11 (the buck's 5V), black on C12 (the buck's Vin)",
        "Probes swapped: open",
        "powered, it would put about 11 V on the Pi), or one row towards row 1 (both open)",
    ),
    "K6": (
        "A11 (5 V) to A10 (GND); A5 (3.3 V) to A10",
        "red on A11: A11-A10 climbs to roughly 100 kOhm",
        "short on the Pi's supply",
    ),
    "K7": (
        "A5 to J5 (or the level converter's HV pin)",
        "No beep",
        "5 V on 3.3 V, TX shorted to RX or RX shorted to 3.3 V",
    ),
    "K8": ("red on A3, black on plug contact 5; then red on A4, black on plug contact 4", "0.5 to 0.7 V", "HV row"),
    "K9": (
        "from the plug to the wire ends, red probe on the plug: plug contact 1 (+12 V), then plug contact 3 (the "
        "unit's 5 V), to the female end of each of the seven wires",
        "No beep on any (contact 1 to the black wire may chirp for a moment as a capacitor charges)",
        "12 V or the unit's 5 V wired straight to any wire that goes to the Pi, wherever the mistake is; this check "
        "does not depend on counting holes",
    ),
    "K10": (
        "Resistance J9 to J15; then red in hole B3, black in hole B5 (the holes, not the module's pins)",
        "About 1 kOhm; then about 10 kOhm, the module's own pull-up",
        "A wrong resistor; if B3 to B5 is open, an open LV or LV1 joint: the unit never answers",
    ),
    "K11": ("C10 to A10, to the buck's GND joint on top and to D6 and F6", "Each beeps", "or the buck one row off"),
    "K12": ("pin 1 A5, 4 A11, 6 A10, 8 A3, 9 J16, 10 A4, 11 I9", "Each beeps", "wire in the wrong hole"),
}
SPEC_WORKED_OUT: tuple[str, ...] = ("K2", "K4", "K5", "K6", "K8", "K10")
SPEC_ALTERNATIVES: tuple[str, str] = (
    "Buck converter: C12 is Vin, C10 and A10 are GND, A11 is 5V.",
    "Level converter: J5 is HV, H4 is HV2, J3 is HV1, A5 is LV, A3 is LV1, A4 is LV2.",
)
SPEC_TINTED_STRIPS: tuple[tuple[str, str], ...] = (
    ("A12", "E12"),
    ("A10", "E10"),
    ("A11", "E11"),
    ("F5", "J5"),
    ("F4", "J4"),
    ("F3", "J3"),
    ("A5", "E5"),
    ("A3", "E3"),
    ("A4", "E4"),
)
SPEC_SCREWS: tuple[Point, ...] = (
    (-29.0, -10.0),
    (-29.0, -33.0),
    (29.0, -10.0),
    (29.0, -33.0),
    (-20.32, 17.0),
    (20.32, 17.0),
)
SPEC_CABLE_Y: float = 4.0
SPEC_JACKET: float = 4.8
SPEC_TIE_X: float = 30.7
SPEC_TIE_SPAN: float = 8.4
SPEC_WALL_X: float = 42.0
SPEC_BOARD_Y: float = 17.0
HEADER_Y: float = -21.5 + 15.0 - 3.5


class DrawnPath(NamedTuple):
    """One stroked path a page drew, in page coordinates.

    Attributes:
        stroke: Stroke colour as `#rrggbb`.
        width: Line width.
        points: Its move-to and line-to points.

    """

    stroke: str
    width: float
    points: tuple[Point, ...]


class PathRecorder(CanvasRecorder):
    """Record what `CanvasRecorder` records, and every stroked path's colour, width and points."""

    def __init__(self, pdf: Any) -> None:
        """Start recording on a canvas.

        Args:
            pdf: Canvas to wrap.

        """
        super().__init__(pdf)
        self.paths: list[DrawnPath] = []
        draw_path: Any = pdf.drawPath

        def record(path: Any, stroke: int = 1, fill: int = 0, *args: Any, **kwargs: Any) -> None:
            """Record a path's stroke and points, then draw it.

            Args:
                path: ReportLab path object.
                stroke: Whether it is stroked.
                fill: Whether it is filled.
                *args: Further positional arguments of `drawPath`.
                **kwargs: Further keyword arguments of `drawPath`.

            """
            if stroke:
                points: list[Point] = []
                for code in path._code:
                    parts: list[str] = code.split()
                    if parts and parts[-1] in ("m", "l"):
                        points.append(self.to_page(float(parts[0]), float(parts[1])))
                colour: Any = pdf._strokeColorObj
                hexval: str = (
                    "#" + "".join(f"{round(c * 255):02x}" for c in colour)
                    if isinstance(colour, tuple)
                    else "#" + colour.hexval()[2:].lower()
                )
                self.paths.append(DrawnPath(hexval, float(pdf._lineWidth), tuple(points)))
            draw_path(path, stroke, fill, *args, **kwargs)

        pdf.drawPath = record


def record(generator: ModuleType, number: int, tmp_path: Path) -> PathRecorder:
    """Draw one page on a fresh canvas and record it, paths included.

    Args:
        generator: Loaded guide generator.
        number: Page number.
        tmp_path: Directory for the unsaved PDF.

    Returns:
        What the page drew.

    """
    pdf: Any = new_canvas(tmp_path / f"page-{number}.pdf")
    recorder: PathRecorder = PathRecorder(pdf)
    generator.PAGES[number - 1](pdf)
    return recorder


def hole_xy(hole: str) -> Point:
    """Locate a hole in board mm from the specification's formula.

    Args:
        hole: Hole name.

    Returns:
        X and Y from the board centre.

    """
    return (int(hole[1:]) - 9) * PITCH, COLUMN_Y[hole[0]]


def centre(box: Box) -> Point:
    """Give a box's centre.

    Args:
        box: `(x0, y0, x1, y1)`.

    Returns:
        Its centre.

    """
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def cards(page: CanvasRecorder, generator: ModuleType) -> list[Box]:
    """List a page's cards, as their boxes.

    Args:
        page: The recorded page.
        generator: Loaded guide generator.

    Returns:
        The boxes.

    """
    return [rect.box for rect in page.rects if rect.rounded and rect.fill == generator.CARD_FILL]


def card_strings(page: CanvasRecorder, card: Box) -> list[DrawnString]:
    """List the strings inside one card.

    Args:
        page: The recorded page.
        card: The card's box.

    Returns:
        The strings, in drawing order.

    """
    return page.within(card)


def card_titled(page: CanvasRecorder, generator: ModuleType, title: str) -> Box:
    """Find the card whose title bar carries a title.

    Args:
        page: The recorded page.
        generator: Loaded guide generator.
        title: The title, exactly.

    Returns:
        The card's box.

    """
    (heading,) = page.find(title)
    (card,) = [box for box in cards(page, generator) if contains(box, heading.box)]
    return card


def joined(strings: list[DrawnString]) -> str:
    """Join strings in drawing order as a reader takes them in.

    Args:
        strings: Recorded strings.

    Returns:
        Their text, one space apart.

    """
    return " ".join(item.text for item in strings)


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    """Load the guide generator once for this module.

    Returns:
        The loaded generator.

    """
    return load_generator()


def test_page_7_wire_prep_gives_the_link_and_seven_jumpers_with_their_cut_table(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Page 7 (Step 5) explains cutting and tinning the B6-B10 link and lists the seven Pi jumpers in soldering order.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: PathRecorder = record(generator, 7, tmp_path)
    card: Box = card_titled(page, generator, "3. Cut list: the seven wires to the Pi")
    strings: list[DrawnString] = card_strings(page, card)
    for pin, signal, hole, colour, length in SPEC_WIRES:
        firsts: list[DrawnString] = [item for item in strings if item.text == str(pin)]
        matches: list[list[DrawnString]] = [
            sorted(
                (item for item in strings if abs(item.anchor[1] - first.anchor[1]) < 0.01), key=lambda i: i.anchor[0]
            )
            for first in firsts
        ]
        assert any([item.text for item in line] == [str(pin), signal, hole, colour, length] for line in matches), pin
    text: str = " ".join(page.text().split())
    for phrase in (
        "about 9 mm of insulation",
        "Replace a wire if the stripper cuts any strands",
        "Touch solder to the strands above the tip",
        "remove the solder, then the iron",
        "slim enough to slip through its hole without force",
        "Measure from the open tip of one black female housing, housing included",
        "If longer than 14 mm, add twice the difference",
        "14 mm housing and a 3 mm bare end, leaving at least 15 mm of calculated slack",
        "Strip the cut end 3 mm, twist the strands tight and tin it",
        "Never use red, yellow or white for a Pi wire",
        "Check before Step 6:",
    ):
        assert phrase in text, phrase


def test_page_8_gives_the_five_board_parts_in_order_with_their_holes_and_joints(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Page 8 (Step 6) solders the five board components (joints 1 to 22) in order and highlights only joints 1 to 22.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: PathRecorder = record(generator, 8, tmp_path)
    card: Box = card_titled(page, generator, "1. Solder the five parts (joints 1 to 22)")
    text: str = joined(card_strings(page, card))
    leads: list[DrawnString] = []
    for title, first, last, holes in SPEC_BOARD_PARTS:
        span: str = f"{first} and {last}" if last == first + 1 else f"{first} to {last}"
        (lead,) = page.find(f"{title}, joints {span}:")
        assert lead.font == "Helvetica-Bold" and contains(card, lead.box), title
        leads.append(lead)
        step_text: str = text[text.index(lead.text) :]
        following: list[str] = [f"{t}, joints" for t, *_ in SPEC_BOARD_PARTS if t != title]
        end: int = min((step_text.find(item) for item in following if item in step_text), default=len(step_text))
        step_text = step_text[:end]
        if len(holes) >= 3:
            rows: list[tuple[str, ...]] = [holes[:4]] if len(holes) == 4 else [holes[:6], holes[6:]]
            for run in rows:
                assert f"{run[0]} to {run[-1]}" in step_text, (title, run)
        else:
            for hole in holes:
                assert re.search(rf"\b{hole}\b", step_text), (title, hole)
    assert [lead.anchor[1] for lead in leads] == sorted((lead.anchor[1] for lead in leads), reverse=True)
    under_card: Box = card_titled(page, generator, "2. Joints 1 to 22, seen from below")
    view: Any = generator.PAGE7_UNDER_VIEW
    assert view.underside and view.scale >= 1.65 * PT_PER_MM - 1e-9
    for number, hole in enumerate(SPEC_SOLDER_ORDER[:22], 1):
        x, y = hole_xy(hole)
        expected: Point = (view.x - x * view.scale, view.y + y * view.scale)
        found: list[DrawnString] = [
            item
            for item in page.find(str(number))
            if contains(under_card, item.box) and math.dist(item.anchor, (expected[0], item.anchor[1])) < 0.01
        ]
        assert len(found) == 1, (number, hole)


def test_page_8_side_views_and_bridge_warning_match_the_specification(generator: ModuleType, tmp_path: Path) -> None:
    """Card 3 cuts across rows 3 and 10, and the red stop box warns about +12 V between 5 V and En and LED polarity.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: PathRecorder = record(generator, 8, tmp_path)
    card: Box = card_titled(page, generator, "3. A module on its header")
    strings: list[DrawnString] = card_strings(page, card)
    for callout in (
        "short pin end: solder on top",
        "module, labels up",
        "long pin end: solder underneath",
        "body towards column J",
    ):
        assert [item for item in strings if item.text == callout], callout
    (title,) = page.find("+12 V between the Pi's 5 V and the buck's En.")
    assert title.font == "Helvetica-Bold" and title.fill == generator.NOTE_TONES["stop"][1]
    full: str = " ".join(page.text().split())
    for phrase in (
        "solder the link, R1 and LED underneath",
        "Heat the lead and pad together",
        "Tack one top pad. Check the module sits level and the pins are upright",
        "Row 12 A-E (E12, C12) carries the unit's +12 V, between the Pi's 5 V (row 11: E11, A11) and the buck's En "
        "(row 13: E13);",
        "LED in H15 and H16, the flat side of the rim towards row 17 (H16).",
        "Do not go by lead length: on this LED the longer lead is the cathode.",
        "K3 and K4 (page 13) check them.",
    ):
        assert phrase in full, phrase


def test_page_9_solders_the_seven_pi_wires_and_tapes_their_female_housings(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Page 9 (Step 7) solders joints 23 to 29, draws their top routes, greys out joints 1 to 22 and tapes the ends.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: PathRecorder = record(generator, 9, tmp_path)
    text: str = " ".join(page.text().split())
    for phrase in (
        "A3, A4, A5, A10, A11, I9 and J16",
        "joints 23 to 29",
        "Keep insulation just above the board",
        "lift the braid and iron together",
        "Rework any joint that moves",
        "Tape all seven female ends. Only the power pair comes off for Step 14 (page 16).",
        "Component side up: each disc gives the Pi header pin that female end will plug onto in Step 18.",
        "Check before Step 8:",
    ):
        assert phrase in text, phrase
    inspection: Box = card_titled(page, generator, "4. Inspect each joint as it cools")
    (clear,) = page.find("PASS   Clear gap")
    (short,) = page.find("STOP   Bridge")
    assert contains(inspection, clear.box) and contains(inspection, short.box)
    assert clear.fill == "#0f766e" and short.fill == "#b91c1c"
    assert clear.box[2] < short.box[0]
    # The red bridge appears above the stop label only.
    (bridge,) = [
        path
        for path in page.paths
        if path.stroke == "#b91c1c" and path.points and contains(inspection, (*path.points[0], *path.points[0]))
    ]
    assert short.box[0] < bridge.points[0][0] < short.box[2]
    assert bridge.points[0][1] > short.box[3]
    under_card: Box = card_titled(page, generator, "3. Joints 23 to 29, seen from below")
    view: Any = generator.PAGE9_WIRES_UNDER_VIEW
    for number, hole in enumerate(SPEC_SOLDER_ORDER[:29], 1):
        x, y = hole_xy(hole)
        expected: Point = (view.x - x * view.scale, view.y + y * view.scale)
        (badge,) = [
            circle
            for circle in page.circles
            if contains(under_card, (circle.x, circle.y, circle.x, circle.y))
            and math.dist((circle.x, circle.y), expected) < 0.01
            and circle.radius > 0.4 * PITCH * view.scale
        ]
        assert (badge.fill == "#94a3b8") == (number <= 22), number


@pytest.mark.parametrize("number", [7, 8, 9, 13, 14, 20])
def test_pages_draw_no_string_over_another_and_keep_text_in_their_cards(
    generator: ModuleType, tmp_path: Path, number: int
) -> None:
    """No two strings overlap; every string between header and footer lies inside a card or note; sizes are legal.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.
        number: Page number.

    """
    page: PathRecorder = record(generator, number, tmp_path)
    assert overlapping_strings(page.strings) == []
    note_fills: set[str] = {fill for fill, _, _ in generator.NOTE_TONES.values()}
    boxes: list[Box] = cards(page, generator) + [
        rect.box for rect in page.rects if rect.rounded and rect.fill in note_fills
    ]
    assert boxes
    for item in page.strings:
        if generator.CONTENT_BOTTOM < item.box[1] and item.box[3] < generator.CONTENT_TOP:
            assert any(contains(box, item.box) for box in boxes), (number, item.text)
        assert item.size >= (7.5 if item.font == "Helvetica" else 6.0), (number, item.text)
    assert retired_phrases(page.text()) == []


@pytest.mark.parametrize(
    ("number", "key", "old", "new"),
    [
        (8, "meter-checks", "page 13", "page 4"),
        (9, "bench-load", "page 16", "page 2"),
        (13, "solder-wires", "page 9", "page 3"),
        (14, "wires-on", "page 20", "page 2"),
    ],
)
def test_cross_references_follow_the_page_table(
    generator: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int, key: str, old: str, new: str
) -> None:
    """Renumbering a page in the page table renumbers its references and links; no number is typed in.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.
        monkeypatch: Restores the page table.
        number: Page drawn.
        key: Key of the page renumbered.
        old: Its reference before.
        new: Its reference after.

    """
    before: PathRecorder = record(generator, number, tmp_path)
    assert old in before.text()
    assert f"page-{old.split()[1]}" in {link for link, _ in before.links}
    pages: tuple[Any, ...] = tuple(
        page._replace(number=int(new.split()[1])) if page.key == key else page for page in generator.GUIDE_PAGES
    )
    monkeypatch.setattr(generator, "GUIDE_PAGES", pages)
    after: PathRecorder = record(generator, number, tmp_path)
    assert old not in after.text().replace(f"Page {number} of", "")
    assert new in after.text()
    assert f"page-{new.split()[1]}" in {link for link, _ in after.links}


def test_page_13_table_gives_k1_to_k12_with_probes_expectation_and_fault(generator: ModuleType, tmp_path: Path) -> None:
    """Page 13 (Step 11) holds K1 to K12 in order, tinted test strips and all 34 named board holes.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: PathRecorder = record(generator, 13, tmp_path)
    card: Box = card_titled(page, generator, "2. The twelve checks, in order")
    strings: list[DrawnString] = card_strings(page, card)
    left: float = generator.MARGIN + 8
    edges: list[float] = [left]
    for column in generator.PAGE9_COLUMNS:
        edges.append(edges[-1] + column.width)
    keys: list[DrawnString] = [item for item in strings if re.fullmatch(r"K\d+", item.text)]
    assert [item.text for item in keys] == list(SPEC_CHECKS)
    assert [item.anchor[1] for item in keys] == sorted((item.anchor[1] for item in keys), reverse=True)
    for index, key in enumerate(keys):
        floor: float = keys[index + 1].anchor[1] if index + 1 < len(keys) else card[1]
        cells: list[str] = []
        for low, high in zip(edges[1:], edges[2:], strict=False):
            cells.append(
                joined(
                    [
                        item
                        for item in strings
                        if low <= item.anchor[0] < high and floor + 0.01 < item.anchor[1] <= key.anchor[1] + 0.01
                    ]
                )
            )
        where, expect, catches = SPEC_CHECKS[key.text]
        assert where in cells[0], (key.text, cells[0])
        assert expect in cells[1], (key.text, cells[1])
        assert catches in cells[2], (key.text, cells[2])
        assert ("Worked out." in cells[1]) == (key.text in SPEC_WORKED_OUT), key.text
    full: str = page.text()
    for sentence in SPEC_ALTERNATIVES:
        assert sentence in full, sentence
    view: Any = generator.PAGE9_VIEW
    tints: list[Any] = [rect for rect in page.rects if rect.fill == generator.PAGE9_STRIP_COLOUR]
    assert len(tints) == len(SPEC_TINTED_STRIPS)
    board: Box = (
        view.x - BOARD_HALF[0] * view.scale,
        view.y - BOARD_HALF[1] * view.scale,
        view.x + BOARD_HALF[0] * view.scale,
        view.y + BOARD_HALF[1] * view.scale,
    )
    named: set[str] = {item.text for item in page.within(board) if re.fullmatch(r"[A-J]\d{1,2}", item.text)}
    assert named == set(SPEC_SOLDER_ORDER)


def case_page_point(generator: ModuleType, point: Point) -> Point:
    """Map case mm to page points in page 14's plan.

    Args:
        generator: Loaded guide generator.
        point: Case mm.

    Returns:
        Page coordinates.

    """
    scale: float = generator.PAGE10_SCALE
    return generator.PAGE10_PLAN_X + point[0] * scale, generator.PAGE10_PLAN_Y + point[1] * scale


def header_pin(pin: int) -> Point:
    """Locate a Pi header pin in case mm: pin 1 at -X, odd pins in the inner row, even pins at the edge (+Y).

    Args:
        pin: Physical pin.

    Returns:
        Case mm.

    """
    return ((pin + 1) // 2 - 10.5) * PITCH, HEADER_Y + (PITCH / 2 if pin % 2 == 0 else -PITCH / 2)


def test_page_14_plan_and_assembly_keep_wires_taped_off_until_first_power(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Page 14 (Step 12) draws the 6 screws, jacket, tie, wires and cores, and keeps the wires off for the buck test.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: PathRecorder = record(generator, 14, tmp_path)
    scale: float = generator.PAGE10_SCALE
    for point in SPEC_SCREWS:
        expected: Point = case_page_point(generator, point)
        assert [
            circle
            for circle in page.circles
            if math.dist((circle.x, circle.y), expected) < 0.01 and circle.fill == "#94a3b8"
        ], point
    (jacket,) = [
        rect.box
        for rect in page.rects
        if rect.fill == "#111827" and rect.box[3] - rect.box[1] == pytest.approx(SPEC_JACKET * scale)
    ]
    assert centre(jacket)[1] == pytest.approx(case_page_point(generator, (0.0, SPEC_CABLE_Y))[1])
    card: Box = card_titled(page, generator, "3. Order of assembly")
    text: str = joined(card_strings(page, card))
    (title,) = page.find("Leave the wires off the Pi.")
    assert title.fill == generator.NOTE_TONES["stop"][1]
    assert "Keep all seven ends taped through the buck test. Only the power pair goes on for Step 14." in text
    # Specification 2.1, corrected: the LED sits low, so the board step ends with its screws and says nothing of legs.
    assert (
        "Put the board on its posts and rests, parts up: row 1 at the left, column A towards the Pi. Two M2.5 x 6 mm "
        "screws through the 3.2 mm holes beside rows 1 and 17. 4 Lay the cable" in " ".join(text.split())
    )
    assert "legs" not in text and "leaning" not in text
    needs: str = " ".join(joined(card_strings(page, card_titled(page, generator, "2. You need for Step 12"))).split())
    assert "keep the lid and its four M2.5 x 8 mm screws aside: the lid goes on last (page 21)." in needs
    full: str = " ".join(page.text().split())
    assert "tie grips jacket, lid is off, seven wires taped, and K1, K2, K3, K4, K6, K7 and K11 passed again." in full
    # The final cold read of round 3: the paint goes on the board beside pin 1, never on the pin, whose contact it
    # could insulate; and after bending the cores and driving the screws, the checks of the strips beside +12 V, the
    # Pi's supply and the grounds are made again, before first power.
    steps: str = " ".join(text.split())
    assert (
        "Find pin 1 under the Pi (its pad is square, at the microSD-card end) and put a dot of paint on the board "
        "beside it, on top, not on the pin." in steps
    )
    assert "mark that pin" not in steps
    assert (
        "6 With the cable still unplugged, do K1, K2, K3, K4, K6, K7 and K11 again. Use the test header. "
        "Check each core to its hole and every contact pair for shorts. If one fails, fix it and do all twelve again."
        in steps
    )
    assert "Paint, M2.5 screwdriver, flush cutters, multimeter and JST B05B-PASK test header." in needs
    # The step names the checks by what they look for; their keys come from the meter checks' table.
    assert generator.PAGE14_RECHECKS == (
        "cable",
        "contact-pairs",
        "12v-to-5v",
        "12v-to-en",
        "pi-supply",
        "logic-isolation",
        "ground",
    )


def test_page_20_enlarges_the_pi_header_right_beside_the_plugging_and_continuity_steps(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Page 20 (Step 18) marks pins 1, 4, 6, 8, 9, 10 and 11, rings 2, 14 and 17, and checks power pins on continuity.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: PathRecorder = record(generator, 20, tmp_path)
    card_titled(page, generator, "1. The Pi header, pins 1 to 18 enlarged")
    detail: Any = generator.PAGE20_HEADER
    pins: dict[int, tuple[str, str, str]] = {pin: (signal, hole, colour) for pin, signal, hole, colour, _ in SPEC_WIRES}
    rung: tuple[int, ...] = (2, 14, 17)
    for pin in range(1, 19):
        expected: Point = (
            detail.x + ((pin + 1) // 2 - 1) * detail.pitch,
            detail.y + (detail.pitch if pin % 2 == 0 else 0),
        )
        around: list[Any] = [
            circle
            for circle in page.circles
            if math.dist((circle.x, circle.y), expected) < 0.01 and circle.radius > 0.25 * detail.pitch
        ]
        assert len([c for c in around if c.filled]) == (1 if pin in pins else 0), pin
        assert len([c for c in around if not c.filled]) == (1 if pin in rung else 0), pin
    full: str = " ".join(page.text().split())
    for phrase in (
        "Step 18: Plug the wires onto the Pi and check three pins",
        "Breaker off: push the seven wires onto the enlarged Pi header and check three power pins. The lid stays off.",
        "2. Plug the seven wires on and check the power pins",
        "pin 1 purple, 4 orange, 6 black, 8 blue, 9 brown, 10 green and 11 grey.",
        "A11 to Pi pin 2 (both 5 V), A5 to pin 17 (both 3.3 V) and A10 to pin 14 (ground).",
        # Specification 2.1: the lid stays off here; Step 19 takes the readings with the Pi running first.
        "Leave the lid off and the case resting flat on the cardboard box: Step 19 takes two readings with the Pi "
        "running before the lid goes on.",
        "The buck's 5 V on any pin other than a 5 V pin (pin 2 or pin 4) destroys the Pi immediately at power-on.",
        "Check before Step 19: Breaker is still OFF, all seven wires sit on pins 1, 4, 6, 8, 9, 10 and 11, all three "
        "continuity checks on free pins 2, 17 and 14 beeped, and the lid is still off, the case resting flat on the "
        "cardboard box.",
    ):
        assert phrase in full, phrase
    # Nothing on this page screws the lid on.
    for retired in ("fit the lid", "close the lid", "corner screws", "Lay the lid on", "lid is screwed on"):
        assert retired not in full, retired


def test_page_14_draws_the_wires_taped_beside_the_header_and_not_on_it(generator: ModuleType, tmp_path: Path) -> None:
    """The seven wires end in taped female housings between the board and the header; rings mark their pins.

    The cold reader of round 3 copied the plan and would have pushed the wires on before first power: no wire may be
    drawn on its pin, and the legend says why.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: PathRecorder = record(generator, 14, tmp_path)
    scale: float = generator.PAGE10_SCALE
    # A taped housing is drawn as a square about 2.2 mm across (the legend's sample is smaller).
    tapes: list[Any] = [
        rect
        for rect in page.rects
        if rect.fill == "#fde68a" and rect.box[2] - rect.box[0] == pytest.approx(2.2 * scale, abs=0.01)
    ]
    assert len(tapes) == len(SPEC_WIRES)
    edge_row: float = case_page_point(generator, header_pin(2))[1]
    board_edge: float = case_page_point(generator, (0.0, SPEC_BOARD_Y - 19.05))[1]
    for pin, *_ in SPEC_WIRES:
        target: Point = case_page_point(generator, header_pin(pin))
        at_pin: list[Any] = [circle for circle in page.circles if math.dist((circle.x, circle.y), target) < 0.01]
        assert [circle.filled for circle in at_pin] == [False], pin
    # Each taped end lies above a wire's pin, between the header's edge row and the board, clear of every pin.
    pin_xs: list[float] = sorted(round(case_page_point(generator, header_pin(pin))[0], 2) for pin, *_ in SPEC_WIRES)
    assert sorted(round(centre(rect.box)[0], 2) for rect in tapes) == pin_xs
    for tape in tapes:
        assert edge_row + 1.27 * scale < tape.box[1] and tape.box[3] < board_edge, tape.box
    text: str = " ".join(page.text().split())
    assert (
        "Wire to the Pi, its female end taped (square), not on the Pi; the ring marks the pin it goes on at page 20."
        in text
    )
