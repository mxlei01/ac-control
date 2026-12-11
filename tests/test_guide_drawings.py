"""Check what the guide's drawings show where only the drawing can be wrong: the LED's flat, pin 1, actual sizes.

Positions come from the specification's formulas (holes from ElectroCookie's grid, header pins from the Pi's
mechanical drawing, the case from specification section 6), typed here; only where the generator placed a drawing on
its page is read from it.

"""

from __future__ import annotations

import math
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.guide_support import PT_PER_MM, Box, CanvasRecorder, DrawnString, Point, load_generator, record_page

PITCH: float = 2.54
COLUMN_Y: dict[str, float] = dict(
    zip("ABCDEFGHIJ", (-13.97, -11.43, -8.89, -6.35, -3.81, 3.81, 6.35, 8.89, 11.43, 13.97), strict=True)
)
# Specification sections 1.4 and 2: the LED's rim is 5.84 mm across; its anode is in H15 and the flat (cathode) H16.
LED_RIM: float = 5.84
ANODE: str = "H15"
CATHODE: str = "H16"
# Specification section 6: the board's centre is 17.0 mm from the case's centre, towards +Y.
BOARD_Y: float = 17.0
# Pin 1 of the Pi's header in case mm: the header's centre line is 3.5 mm in from the Pi's +Y edge (the Pi is 30 mm
# wide and centred at Y = -21.5), pin 1 is at the -X end and odd pins are in the row nearer the Pi's centre.
PIN_1: Point = ((1 - 10.5) * PITCH, -21.5 + 15.0 - 3.5 - PITCH / 2)
# ElectroCookie's drawing (MINI_BOARD's values), in mm from the board's centre.
SCREW_HOLES: tuple[Point, ...] = ((-20.32, 0.0), (20.32, 0.0))
CORNER_HOLES: tuple[Point, ...] = tuple((sx * 22.225, sy * 15.875) for sx in (-1, 1) for sy in (-1, 1))


def hole_xy(hole: str) -> Point:
    """Locate a hole in board mm from the specification's formula.

    Args:
        hole: Hole name such as `H15`.

    Returns:
        X along the rows and Y across them, from the board centre.

    """
    return (int(hole[1:]) - 9) * PITCH, COLUMN_Y[hole[0]]


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    """Load the guide generator once for this module.

    Returns:
        The loaded generator.

    """
    return load_generator()


def board_views(generator: ModuleType) -> dict[int, tuple[Point, float]]:
    """Give, for each page that draws the board with its parts, the page point of the board's centre and the scale.

    Args:
        generator: Loaded guide generator.

    Returns:
        Page number to `((x, y), points per mm)`.

    """
    views: dict[int, tuple[Point, float]] = {}
    for number, view in (
        (5, generator.PAGE6_TOP_VIEW),
        (9, generator.PAGE9_WIRES_TOP_VIEW),
        (12, generator._PAGE8_CORE_VIEW),
        (13, generator.PAGE9_VIEW),
    ):
        views[number] = ((view.x, view.y), view.scale)
    centre_x, centre_y = generator.PAGE1_CASE_CENTRE
    views[1] = ((centre_x, centre_y + BOARD_Y * generator.PAGE1_CASE_SCALE), generator.PAGE1_CASE_SCALE)
    plan_x, plan_y, scale = generator.PAGE10_PLAN_X, generator.PAGE10_PLAN_Y, generator.PAGE10_SCALE
    views[14] = ((plan_x, plan_y + BOARD_Y * scale), scale)
    return views


@pytest.mark.parametrize("number", [1, 5, 9, 12, 13, 14])
def test_every_board_drawing_puts_the_leds_flat_on_the_cathode_in_h16(
    generator: ModuleType, tmp_path: Path, number: int
) -> None:
    """The LED's rim is 5.84 mm across, centred between H15 and H16, and its flat faces H16, the cathode.

    The rim is an arc that stops short at the flat; the flat is the chord from the arc's end back to its start, so the
    chord's midpoint lies on the flat side, nearer the cathode's hole than the anode's.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.
        number: Page number.

    """
    page: CanvasRecorder = record_page(generator, number, tmp_path)
    (cx, cy), scale = board_views(generator)[number]
    anode: Point = (cx + hole_xy(ANODE)[0] * scale, cy + hole_xy(ANODE)[1] * scale)
    cathode: Point = (cx + hole_xy(CATHODE)[0] * scale, cy + hole_xy(CATHODE)[1] * scale)
    centre: Point = ((anode[0] + cathode[0]) / 2, (anode[1] + cathode[1]) / 2)
    radius: float = LED_RIM / 2 * scale
    rims: list[Any] = [
        shape
        for shape in page.shapes
        if shape.fill == "#ef4444"
        and shape.points
        and all(math.dist(point, centre) < radius + 0.05 for point in shape.points)
    ]
    assert len(rims) == 1, number
    start, end = rims[0].points[0], rims[0].points[-1]
    assert math.dist(start, centre) == pytest.approx(radius, abs=0.02), number
    assert math.dist(end, centre) == pytest.approx(radius, abs=0.02), number
    flat: Point = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
    assert math.dist(flat, cathode) < math.dist(flat, anode), number
    # The flat is a real chord, not a point: it spans well over a third of the rim's diameter.
    assert math.dist(start, end) > 0.6 * radius, number


def plans(generator: ModuleType) -> dict[int, tuple[Point, float, bool]]:
    """Give, for each page that draws the case plan, the page point of the case's centre, the scale and labels.

    Args:
        generator: Loaded guide generator.

    Returns:
        Page number to `((x, y), points per mm, whether the page labels pin 1)`.

    """
    return {
        1: (generator.PAGE1_CASE_CENTRE, generator.PAGE1_CASE_SCALE, False),
        6: (generator._page5_plan_centre(), PT_PER_MM, True),
        14: ((generator.PAGE10_PLAN_X, generator.PAGE10_PLAN_Y), generator.PAGE10_SCALE, True),
    }


@pytest.mark.parametrize("number", [1, 6, 14])
def test_case_plans_outline_pin_1_and_label_it_at_the_pin_1_end(
    generator: ModuleType, tmp_path: Path, number: int
) -> None:
    """The red outlined square sits on pin 1 at the header's -X end, and the "pin 1" label stands under it.

    Page 5 tells the reader to lay the Pi on the plan with pin 1 over the outlined corner, and page 10 shows where
    the wires go from it.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.
        number: Page number.

    """
    page: CanvasRecorder = record_page(generator, number, tmp_path)
    (cx, cy), scale, labelled = plans(generator)[number]
    pin_1: Point = (cx + PIN_1[0] * scale, cy + PIN_1[1] * scale)
    squares: list[Any] = [
        rect
        for rect in page.rects
        if rect.stroke == "#ef4444"
        and not rect.rounded
        and rect.box[2] - rect.box[0] == pytest.approx(2.0 * scale)
        and rect.box[3] - rect.box[1] == pytest.approx(2.0 * scale)
    ]
    assert len(squares) == 1, number
    box: Box = squares[0].box
    assert ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2) == pytest.approx(pin_1, abs=0.01), number
    labels: list[DrawnString] = page.find("pin 1")
    if labelled:
        (label,) = labels
        assert label.anchor[0] == pytest.approx(pin_1[0], abs=0.01) and label.align == "centre"
        assert label.box[3] < pin_1[1]
    else:
        assert labels == []


def test_bare_board_at_actual_size_has_its_holes_dimensions_and_scale_bar_right(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Card 1 of page 6: the mounting holes' sizes and places, each dimension between its features, a 50 mm bar.

    The reader lays a real board on this drawing printed at 100 %, so every circle, dimension line and tick is
    checked where it is drawn, in points at 72 per inch.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 5, tmp_path)
    (outline,) = [
        rect
        for rect in page.rects
        if rect.rounded
        and rect.box[2] - rect.box[0] == pytest.approx(50.8 * PT_PER_MM)
        and rect.box[3] - rect.box[1] == pytest.approx(38.1 * PT_PER_MM)
        and rect.fill == "#ffffff"
    ]
    cx, cy = (outline.box[0] + outline.box[2]) / 2, (outline.box[1] + outline.box[3]) / 2

    def at(x_mm: float, y_mm: float) -> Point:
        """Map board mm to the page at actual size.

        Args:
            x_mm: Along the rows.
            y_mm: Across them.

        Returns:
            The page point.

        """
        return cx + x_mm * PT_PER_MM, cy + y_mm * PT_PER_MM

    def radii_at(point: Point) -> list[float]:
        """List the radii of the circles centred on a page point, in mm.

        Args:
            point: The page point.

        Returns:
            The radii.

        """
        return [round(c.radius / PT_PER_MM, 3) for c in page.circles if math.dist((c.x, c.y), point) < 0.01]

    for hole in SCREW_HOLES:
        assert 1.6 in radii_at(at(*hole)) and 1.1 not in radii_at(at(*hole)), hole
    for hole in CORNER_HOLES:
        assert 1.1 in radii_at(at(*hole)) and 1.6 not in radii_at(at(*hole)), hole
    # Each dimension's line runs between the two features its value measures.
    horizontal: dict[str, tuple[float, float]] = {
        "50.8 mm": (-25.4, 25.4),
        "44.45 mm": (-22.225, 22.225),
        "40.64 mm": (-20.32, 20.32),
        "5.08 mm": (20.32, 25.4),
    }
    vertical: dict[str, tuple[float, float]] = {"38.1 mm": (-19.05, 19.05), "31.75 mm": (-15.875, 15.875)}
    for label, (low, high) in horizontal.items():
        (text,) = page.find(label)
        lines: list[tuple[Point, Point]] = [
            line
            for line in page.lines
            if line[0][1] == pytest.approx(line[1][1])
            and sorted((line[0][0], line[1][0])) == pytest.approx([at(low, 0)[0], at(high, 0)[0]], abs=0.01)
            and abs(line[0][1] - (text.anchor[1] + 2.6)) < 0.5
        ]
        assert len(lines) == 1, label
        if label == "5.08 mm":
            assert text.box[0] > at(high, 0)[0], label
        else:
            assert text.anchor[0] == pytest.approx((at(low, 0)[0] + at(high, 0)[0]) / 2, abs=0.01), label
    for label, (low, high) in vertical.items():
        (text,) = page.find(label)
        middle: Point = ((text.box[0] + text.box[2]) / 2, (text.box[1] + text.box[3]) / 2)
        lines = [
            line
            for line in page.lines
            if line[0][0] == pytest.approx(line[1][0])
            and sorted((line[0][1], line[1][1])) == pytest.approx([at(0, low)[1], at(0, high)[1]], abs=0.01)
            and abs(line[0][0] - middle[0]) < 1.5
        ]
        assert len(lines) == 1, label
        assert middle[1] == pytest.approx((at(0, low)[1] + at(0, high)[1]) / 2, abs=0.5), label
    # The two hole labels' leaders start on the rims of the holes they name.
    for label, hole, radius in (("3.2 mm hole", SCREW_HOLES[1], 1.6), ("2.2 mm hole", (22.225, 15.875), 1.1)):
        (text,) = page.find(label)
        leaders: list[tuple[Point, Point]] = [
            line
            for line in page.lines
            if math.dist(line[0], at(*hole)) == pytest.approx(radius * PT_PER_MM, abs=0.05)
            and math.dist(line[1], (text.box[0], text.anchor[1] + 2.6)) < 3
        ]
        assert len(leaders) == 1, label
    # The scale bar: one 50 mm line and six ticks, 10 mm apart, from its left end to its right end.
    (bar,) = [
        line
        for line in page.lines
        if line[0][1] == pytest.approx(line[1][1]) and abs(line[1][0] - line[0][0]) == pytest.approx(50 * PT_PER_MM)
    ]
    left: float = min(bar[0][0], bar[1][0])
    ticks: list[float] = sorted(
        line[0][0]
        for line in page.lines
        if line[0][0] == pytest.approx(line[1][0])
        and abs(abs(line[1][1] - line[0][1]) - 8) < 0.01
        and abs((line[0][1] + line[1][1]) / 2 - bar[0][1]) < 0.01
    )
    assert ticks == pytest.approx([left + step * 10 * PT_PER_MM for step in range(6)], abs=0.01)
    assert page.find("Printed at 100 %, the end marks are 50 mm apart.")
