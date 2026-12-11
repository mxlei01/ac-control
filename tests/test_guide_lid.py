"""Check the guide's closed lid and low LED (round 3, 2026-12-03) against the specification and the case generator.

The lid is a closed plate with one 8.0 mm opening straight above the LED, which stands in holes H15 and H16 with the
underside of its rim 2 mm above the board, as before round 3 (specification 2.1, corrected after the safety review: an
earlier version stood it 12 mm tall on bare legs set with a strip of card, and all of that is withdrawn). Its own beam
is narrow, so it passes through the opening, and the LED is seen by looking straight into the opening. The lid goes on
last: after the readings with the Pi running, before the case is fixed to the unit. The specification's values are
typed here as literals; only where the generator chose to put a drawing on its page is read from the generator.

"""

from __future__ import annotations

import math
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.guide_support import (
    Box,
    CanvasRecorder,
    DrawnCircle,
    DrawnRect,
    DrawnString,
    Point,
    contains,
    load_generator,
    record_document,
    record_page,
)

# Specification 2.1: the opening, its centre in case mm (board H15/H16, board centre at case Y 17.0), the LED's height.
SPEC_OPENING: float = 8.0
SPEC_OPENING_CENTRE: Point = (16.51, 25.89)
SPEC_RIM_ABOVE_BOARD: float = 2.0
# The MV5754A, from the datasheet DigiKey links for it: its drawing gives the 5.84 mm rim and the height, at most
# 8.89 mm from the underside of the rim to the tip, and its table gives the 24° viewing angle, the full width of its
# beam. DigiKey's page (https://www.digikey.com/en/products/detail/everlight-electronics-co-ltd/MV5754A/2675612) gives
# the same height and angle: "Height (Max) 8.89mm" and "Viewing Angle 24°".
SPEC_LED_HEIGHT: float = 8.89
SPEC_LED_RIM: float = 5.84
SPEC_LED_VIEWING_ANGLE: float = 24.0
# The case (enclosure/generate_case.py, enclosure/README.md): the board's top 12.6 mm above the bed, the lid's
# underside 35.6 mm and its top 38.0 mm. So the rim is 14.6 mm up and the tip at most 23.49 mm: 12.11 mm under the lid's
# underside and 14.51 mm under its outer face. From the tip's middle the opening's far edge is atan(4.0 / 14.51), 15.4
# degrees, off the lid's normal, and the beam's half angle of 12 degrees reaches 14.51 x tan(12), 3.08 mm, from the
# middle at the outer face: inside the opening's 4.0 mm (specification 2.1: "about 3.1 mm ... against 4.0 mm").
SPEC_BOARD_TOP: float = 12.6
SPEC_LID_UNDERSIDE: float = 35.6
SPEC_LID: float = 2.4
SPEC_TIP_GAP: float = 12.11
SPEC_TIP_DEPTH: float = 14.51
SPEC_VIEW_ANGLE: float = 15.4
SPEC_BEAM_RADIUS: float = 3.08
SPEC_BEAM_SLOPE: float = 0.21256
# How the LED is seen once the lid is on (specification 2.1): straight into the opening, within about 15 degrees.
SPEC_LOOK: str = "look straight into the opening"
SPEC_SEEN: str = "the LED is seen if you look straight into the opening, within about 15 degrees of straight on"
# The rest of the lid, unchanged by round 3: four screw holes of 3 mm at (+-37.0, +-36.4) and seven 2.3 x 19 mm vents
# at X -18 to 18, Y -21.5 over the Pi (65 x 30 mm at Y -21.5); the board is 50.8 x 38.1 mm at Y 17.0; the cable leaves
# through the +X wall (X 42) at Y 4.0.
SPEC_SCREWS: tuple[Point, ...] = tuple((sx * 37.0, sy * 36.4) for sx in (-1, 1) for sy in (-1, 1))
SPEC_VENT_XS: tuple[float, ...] = (-18.0, -12.0, -6.0, 0.0, 6.0, 12.0, 18.0)
SPEC_VENT: tuple[float, float] = (2.3, 19.0)
SPEC_PI: tuple[Point, Point] = ((0.0, -21.5), (65.0, 30.0))
SPEC_BOARD: tuple[Point, Point] = ((0.0, 17.0), (50.8, 38.1))
SPEC_WALL_X: float = 42.0
SPEC_CABLE_Y: float = 4.0
# The tie groove after the case worker's change: 0.75 mm straight sides, 45 degree slopes, a 0.4 mm top 2.35 mm up; a
# 2.5 x 1.1 mm tie pulled up into it rests 1.3 mm up and stays 0.2 mm inside the bottom face.
SPEC_GROOVE: tuple[float, float, float] = (0.75, 0.4, 2.35)
SPEC_TIE_CLEARANCE: float = 0.2
# The sentences the documents repeat.
SPEC_WAY_ROUND: str = "vents over the Pi, opening over the LED"
# A probe passes the 8 mm opening, so the sentence says what the lid does cover: every hole a reading uses.
SPEC_LID_LAST: str = "The lid goes on last: once it is on, it covers every hole the readings use."
# Specification 2.1's later reading, with the probes placed while the board is dead as in every powered reading (the
# final safety review of round 3: "breaker on, probes only" had a probe go in on a live board).
# The note goes on the breaker as it goes off and comes off only as it goes on again, so that nobody else switches it
# on while you work.
# The helper who works the breaker for the readings takes the note off, and the note is back on before the lid goes on.
SPEC_REOPEN: str = (
    "Any reading after the lid is on: shut the Pi down, switch the breaker off, tape the note over it, wait five "
    "minutes and take the lid off. Place the probes while the breaker is off; a helper takes the note off and switches "
    "it on while you hold them still, and shuts the Pi down and switches the breaker off again before a tip moves. "
    "Only the probes touch the board (safety rule 3). To close up: Pi shut down, breaker off, note back on it; screw "
    "the lid on (vents over the Pi, opening over the LED), then take the note off and switch the breaker on."
)
# The withdrawn way of standing the LED tall, which no page may print any more.
WITHDRAWN: tuple[str, ...] = (
    r"strip of card",
    r"\bcard (?:strip|gauge)\b",
    r"\bdome\b",
    r"\blegs? (?:straight|uncut)\b",
    r"\bleaning towards the buck\b",
    r"\bstands? (?:tall|straight up)\b",
    r"\b11\.5 to 12\.5\b",
    r"\b12 mm (?:above the board|legs|tall|wide|under (?:its|the) rim)\b",
    r"\bbare for 12 mm\b",
    r"\b41\.6\b",
    r"\bseen from (?:up to )?about \d+",
    r"\b\d+ ?(?:°|degrees) to the side\b",
)
# Text that puts the lid on. Before the commissioning page (17) no page may say it.
LID_GOES_ON: str = r"screw(?:ed)? (?:the lid|it) on|lid is screwed on|fit the lid|corner screws"


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    """Load the guide generator once for this module.

    Returns:
        The loaded generator.

    """
    return load_generator()


def normalised(text: str) -> str:
    """Collapse runs of whitespace, so that wrapped lines read as the sentence they came from.

    Args:
        text: Text.

    Returns:
        The text with single spaces.

    """
    return " ".join(text.split())


def one(items: list[Any], what: str) -> Any:
    """Require exactly one match.

    Args:
        items: The matches.
        what: What was looked for, for the message.

    Returns:
        The one match.

    """
    assert len(items) == 1, (what, items)
    return items[0]


def centre_of(box: Box) -> Point:
    """Give a box's centre.

    Args:
        box: `(x0, y0, x1, y1)`.

    Returns:
        Its centre.

    """
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def test_lid_and_led_facts_in_the_model_are_the_specifications(generator: ModuleType) -> None:
    """The model's opening, its place, the LED's height and beam, the groove and the lid's sentences are round 3's.

    Args:
        generator: Loaded guide generator.

    """
    case: Any = generator.CASE
    assert "window" not in case._fields
    assert case.led_opening == SPEC_OPENING
    assert generator.led_opening_centre() == pytest.approx(SPEC_OPENING_CENTRE)
    assert (generator.BOARD_LAYOUT.led_anode, generator.BOARD_LAYOUT.led_cathode) == ("H15", "H16")
    assert generator.LED_RIM_ABOVE_BOARD == SPEC_RIM_ABOVE_BOARD
    assert generator.LED_PART.height == SPEC_LED_HEIGHT and generator.LED_PART.rim_diameter == SPEC_LED_RIM
    assert generator.LED_PART.viewing_angle == SPEC_LED_VIEWING_ANGLE
    # The withdrawn card gauge, its tolerance band and the legs' clearance from the buck are gone from the model.
    for name in ("LED_GAUGE", "LED_RIM_TOLERANCE", "led_rim_band", "led_leg_clearance", "PAGE8_LEGS_TITLE"):
        assert not hasattr(generator, name), name
    assert generator.board_top() == pytest.approx(SPEC_BOARD_TOP)
    assert case.tray_height == SPEC_LID_UNDERSIDE and case.lid == SPEC_LID
    assert generator.led_rim_height() == pytest.approx(SPEC_BOARD_TOP + SPEC_RIM_ABOVE_BOARD)
    assert generator.led_tip_gap() == pytest.approx(SPEC_TIP_GAP)
    assert generator.led_tip_depth() == pytest.approx(SPEC_TIP_DEPTH)
    assert generator.led_view_angle() == pytest.approx(SPEC_VIEW_ANGLE, abs=0.05)
    assert generator.led_beam_radius() == pytest.approx(SPEC_BEAM_RADIUS, abs=0.005)
    assert generator.led_beam_radius() < SPEC_OPENING / 2
    assert generator.LED_LOOK == SPEC_LOOK
    assert generator.led_seen() == SPEC_SEEN
    assert (case.tie_groove_side, case.tie_groove_top, case.tie_groove_depth) == SPEC_GROOVE
    assert generator.tie_clearance() == pytest.approx(SPEC_TIE_CLEARANCE)
    assert generator.LID_WAY_ROUND == SPEC_WAY_ROUND
    assert generator.LID_LAST == SPEC_LID_LAST
    assert generator.LID_REOPEN == SPEC_REOPEN
    steps: tuple[str, ...] = generator.INSTALL_STEPS
    assert steps.index("commission") < steps.index("close-lid") < steps.index("mount")
    generator.check_case_fit()


@pytest.mark.parametrize(
    ("name", "change", "message"),
    [
        ("LED_RIM_ABOVE_BOARD", 15.0, "reaches the lid"),
        ("CASE", {"led_opening": 5.5}, "wider than the LED's rim"),
        # Wider than the rim, but the beam (3.08 mm from the middle at the outer face) no longer clears its edge.
        ("CASE", {"led_opening": 6.0}, "own beam is 6.2 mm wide at the lid's outer face, wider than the 6 mm opening"),
        # A wider beam: 14.51 x tan(16 degrees) is 4.16 mm, past the 8 mm opening's edge.
        ("LED_PART", {"viewing_angle": 32.0}, "own beam is 8.3 mm wide"),
        # A thicker lid puts the outer face further from the tip: 16.11 x tan(12 degrees) is 3.42 mm, still inside.
        ("CASE", {"lid": 4.0}, None),
        ("CASE", {"board_y": 30.0}, "runs into the case's walls"),
        ("BOARD_LAYOUT", {"led_anode": "H16", "led_cathode": "H17"}, None),
        ("CABLE_TIE_THICKNESS", 1.4, "stick out under the base"),
    ],
)
def test_the_case_fit_check_refuses_an_led_lid_or_tie_that_does_not_fit(
    monkeypatch: pytest.MonkeyPatch, name: str, change: Any, message: str | None
) -> None:
    """An LED that would touch the lid, an opening narrower than its rim or its beam, or a tie that sticks out stops it.

    Moving the LED one row moves the opening with it: the check still passes and the centre follows the holes. A lid
    thicker than the beam's reach still passes.

    Args:
        monkeypatch: Changes one fact of the model.
        name: The model's name to change.
        change: Its new value, or the fields to replace in it.
        message: Part of the error expected, or None when the check must pass.

    """
    generator: ModuleType = load_generator()
    value: Any = getattr(generator, name)._replace(**change) if isinstance(change, dict) else change
    monkeypatch.setattr(generator, name, value)
    if message is None:
        generator.check_case_fit()
        moved: Point = generator.led_opening_centre(generator.BOARD_LAYOUT)
        shift: float = 2.54 if name == "BOARD_LAYOUT" else 0.0
        assert moved == pytest.approx((SPEC_OPENING_CENTRE[0] + shift, SPEC_OPENING_CENTRE[1]))
        return
    with pytest.raises(ValueError, match=message):
        generator.check_case_fit()


def test_page_8_side_view_draws_the_low_led_the_lid_and_the_beam_through_the_opening(
    generator: ModuleType, tmp_path: Path
) -> None:
    """The side view stands the rim 2 mm up, ends the tip 12.11 mm under the lid and sends the beam through the opening.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 8, tmp_path)
    s: float = generator.PAGE7_LED_SCALE
    assert s == pytest.approx(3.0 * 72 / 25.4)
    heading: DrawnString = one(page.find("The LED from the side, 3 x actual size, seen from column A:"), "heading")
    # The LED's round tip: its highest point is the tip, and its sides give the LED's centre line.
    dome: Any = one([shape for shape in page.shapes if shape.fill == generator.LED_COLOUR], "dome")
    tip: float = max(point[1] for point in dome.points)
    xs: list[float] = [point[0] for point in dome.points]
    centre_x: float = (min(xs) + max(xs)) / 2
    board: DrawnRect = one(
        [
            rect
            for rect in page.rects
            if rect.fill == generator.BOARD_FILL
            and rect.box[0] < centre_x < rect.box[2]
            and rect.box[3] - rect.box[1] == pytest.approx(1.6 * s)
            and rect.box[3] < tip
        ],
        "board",
    )
    board_top: float = board.box[3]
    legs: list[DrawnRect] = sorted(
        (
            rect
            for rect in page.rects
            if rect.fill == "#9ca3af" and rect.box[1] < board.box[1] and rect.box[3] > board_top
        ),
        key=lambda rect: rect.box[0],
    )
    # The tip's arc is drawn as curves, so its sides give the centre line to within a hundredth of a point.
    assert [centre_of(leg.box)[0] - centre_x for leg in legs] == pytest.approx([-1.27 * s, 1.27 * s], abs=0.01)
    centre_x = (centre_of(legs[0].box)[0] + centre_of(legs[1].box)[0]) / 2
    # Each leg reaches the rim's underside, 2 mm above the board: the LED sits low.
    for leg in legs:
        assert leg.box[3] - board_top == pytest.approx(SPEC_RIM_ABOVE_BOARD * s)
    rim: DrawnRect = one(
        [
            rect
            for rect in page.rects
            if rect.fill == generator.LED_COLOUR and rect.box[1] == pytest.approx(board_top + SPEC_RIM_ABOVE_BOARD * s)
        ],
        "rim",
    )
    # The rim is cut short on the cathode's side, where its flat is: the right, seen from column A.
    assert centre_x - rim.box[0] == pytest.approx(SPEC_LED_RIM / 2 * s) and rim.box[2] - centre_x < SPEC_LED_RIM / 2 * s
    assert tip - board_top == pytest.approx((SPEC_RIM_ABOVE_BOARD + SPEC_LED_HEIGHT) * s, abs=0.05)
    lid_underside: float = board_top + (SPEC_LID_UNDERSIDE - SPEC_BOARD_TOP) * s
    plates: list[DrawnRect] = sorted(
        (
            rect
            for rect in page.rects
            if rect.fill == generator.LID_BOSS_FILL and rect.box[1] == pytest.approx(lid_underside)
        ),
        key=lambda rect: rect.box[0],
    )
    assert len(plates) == 2
    for plate in plates:
        assert plate.box[3] - plate.box[1] == pytest.approx(SPEC_LID * s)
    assert plates[1].box[0] - plates[0].box[2] == pytest.approx(SPEC_OPENING * s)
    assert (plates[0].box[2] + plates[1].box[0]) / 2 == pytest.approx(centre_x)
    assert plates[0].box[1] - tip == pytest.approx(SPEC_TIP_GAP * s, abs=0.05)
    lid_top: float = plates[0].box[3]
    assert lid_top - tip == pytest.approx(SPEC_TIP_DEPTH * s, abs=0.05)
    # The beam: a fan from the middle of the tip, 24 degrees wide, that leaves through the opening clear of the lid.
    beam: Any = one([shape for shape in page.shapes if shape.fill == generator.PAGE8_BEAM_FILL], "beam")
    apex, *ends = beam.points
    assert apex == pytest.approx((centre_x, tip), abs=0.05)
    assert len(ends) == 2
    for end in ends:
        assert end[1] > lid_top
        assert abs(end[0] - centre_x) / (end[1] - tip) == pytest.approx(SPEC_BEAM_SLOPE, abs=1e-4)
        assert plates[0].box[2] < end[0] < plates[1].box[0]
    at_lid_top: float = (lid_top - tip) * SPEC_BEAM_SLOPE
    assert at_lid_top == pytest.approx(SPEC_BEAM_RADIUS * s, abs=0.05) and at_lid_top < SPEC_OPENING / 2 * s
    labels: dict[str, DrawnString] = {
        text: one(page.find(text), text)
        for text in (
            "2 mm",
            "12.1 mm",
            "8 mm opening",
            "the lid, screwed on last",
            # The 24 degrees bound the brightest part of a diffused LED's light, not all of it (the final reviews).
            "its brightest 24 degrees",
            "pass through the opening",
            "tip: about 12.1 mm under the lid",
            "anode, H15",
            "cathode, H16: the flat",
        )
    }
    # The rim's height is given left of the board, level with the 2 mm under the rim.
    assert board_top < centre_of(labels["2 mm"].box)[1] < rim.box[1]
    assert labels["2 mm"].box[2] < board.box[0]
    # The tip's distance is given beside the gap it measures, rotated along its dimension line.
    assert tip < centre_of(labels["12.1 mm"].box)[1] < lid_underside
    assert labels["12.1 mm"].box[2] < plates[0].box[0]
    assert labels["anode, H15"].box[2] < centre_x < labels["cathode, H16: the flat"].box[0]
    assert heading.box[1] > labels["8 mm opening"].box[3] > lid_top
    # The labels on the right read from the top in the order of the drawing: lid, beam, tip.
    order: list[float] = [
        labels[text].box[1]
        for text in ("the lid, screwed on last", "its brightest 24 degrees", "tip: about 12.1 mm under the lid")
    ]
    assert order == sorted(order, reverse=True)
    # Nothing of the withdrawn card strip is drawn.
    assert [rect for rect in page.rects if rect.fill == "#e9d5a8"] == []


def test_page_8_gives_the_led_its_height_and_nothing_of_the_withdrawn_method(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Step 6 leaves 2 mm under the LED's rim, as before round 3: no card, no tape, no band and no red box on its legs.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    text: str = normalised(record_page(generator, 8, tmp_path).text())
    for phrase in (
        "the level converter with two 6-pin headers, and the LED.",
        "LED, joints 21 and 22: LED in H15 and H16, the flat side of the rim towards row 17 (H16). Check it with the "
        "meter's diode test before soldering: red probe on the H15 lead, black on the H16 lead; it glows faintly or "
        "reads about 1.6 to 1.9 V. Leave 2 mm under its rim.",
        "Check before Step 7: All 16 module pads on top and joints 1 to 22 underneath are soldered; link, R1 and LED "
        "leads are trimmed; LED flat faces row 17; E11, E12 and E13 have no bridge.",
    ):
        assert phrase in text, phrase
    for phrase in ("calipers", "masking tape", "Keep the LED's legs straight", "3.8 mm from the buck"):
        assert phrase not in text, phrase


def test_no_page_prints_the_withdrawn_tall_led(generator: ModuleType, tmp_path: Path) -> None:
    """No page asks for a strip of card, tape over the LED, a height band or straight legs, or promises a side view.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    for number, recorder in enumerate(record_document(generator, tmp_path), 1):
        text: str = normalised(recorder.text())
        for pattern in WITHDRAWN:
            assert re.search(pattern, text, re.IGNORECASE) is None, (number, pattern)


def test_pages_say_the_led_is_seen_by_looking_straight_into_the_opening(generator: ModuleType, tmp_path: Path) -> None:
    """The page that chooses the case's place and the page that lays the lid on both say: look straight into it.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    spot: str = normalised(record_page(generator, generator.page_number("cable-measure"), tmp_path).text())
    assert f"and where you can face the lid: {SPEC_SEEN}." in spot
    lid: str = normalised(record_page(generator, generator.page_number("commissioning"), tmp_path).text())
    assert "(the opening at the cable's end). Look straight into the opening: you see the LED. If not, the lid" in lid
    for number, recorder in enumerate(record_document(generator, tmp_path), 1):
        text: str = normalised(recorder.text())
        assert "Look in:" not in text and "through the opening. If not" not in text, number


def test_page_17_lid_drawing_puts_the_opening_over_the_led_and_the_vents_over_the_pi(
    generator: ModuleType, tmp_path: Path
) -> None:
    """The lid from above: four screw holes, the vents inside the Pi's outline and the opening over the LED's holes.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(generator, 17, tmp_path)
    s: float = generator.PAGE17_LID_SCALE
    white: str = "#ffffff"
    holes: list[DrawnCircle] = [
        circle for circle in page.circles if circle.fill == white and circle.radius == pytest.approx(1.5 * s)
    ]
    assert len(holes) == 4
    cx: float = sum(circle.x for circle in holes) / 4
    cy: float = sum(circle.y for circle in holes) / 4
    assert sorted((round((c.x - cx) / s, 3), round((c.y - cy) / s, 3)) for c in holes) == sorted(SPEC_SCREWS)

    def at(point: Point) -> Point:
        """Map case mm to the drawing on the page.

        Args:
            point: Case mm.

        Returns:
            Page coordinates.

        """
        return cx + point[0] * s, cy + point[1] * s

    opening: DrawnCircle = one(
        [circle for circle in page.circles if circle.fill == white and circle.radius == pytest.approx(4.0 * s)],
        "opening",
    )
    assert (opening.x, opening.y) == pytest.approx(at(SPEC_OPENING_CENTRE))
    led: DrawnCircle = one([circle for circle in page.circles if circle.fill == generator.LED_COLOUR], "LED")
    assert (led.x, led.y, led.radius) == pytest.approx((*at(SPEC_OPENING_CENTRE), SPEC_LED_RIM / 2 * s))
    vents: list[DrawnRect] = sorted(
        (
            rect
            for rect in page.rects
            if rect.fill == white
            and rect.box[2] - rect.box[0] == pytest.approx(SPEC_VENT[0] * s)
            and rect.box[3] - rect.box[1] == pytest.approx(SPEC_VENT[1] * s)
        ),
        key=lambda rect: rect.box[0],
    )
    found: list[float] = [value for vent in vents for value in centre_of(vent.box)]
    assert found == pytest.approx([value for x in SPEC_VENT_XS for value in at((x, -21.5))])

    def outline(spec: tuple[Point, Point]) -> Box:
        """Find the dashed outline of what lies under the lid.

        Args:
            spec: Its centre and size in case mm.

        Returns:
            Its page box.

        """
        (x, y), (length, width) = spec
        low: Point = at((x - length / 2, y - width / 2))
        high: Point = at((x + length / 2, y + width / 2))
        found: list[Box] = [
            rect.box for rect in page.rects if rect.box == pytest.approx((*low, *high)) and rect.stroke == "#64748b"
        ]
        return one(found, str(spec))

    pi_box: Box = outline(SPEC_PI)
    board_box: Box = outline(SPEC_BOARD)
    assert all(contains(pi_box, vent.box, slack=0.0) for vent in vents)
    reach: float = opening.radius
    assert contains(board_box, (opening.x - reach, opening.y - reach, opening.x + reach, opening.y + reach), slack=0.0)
    jacket: DrawnRect = one(
        [
            rect
            for rect in page.rects
            if rect.fill == "#111827" and rect.box[0] == pytest.approx(at((SPEC_WALL_X, 0.0))[0])
        ],
        "jacket",
    )
    assert centre_of(jacket.box)[1] == pytest.approx(at((0.0, SPEC_CABLE_Y))[1])
    for label, target in (
        ("opening: over the LED", at((SPEC_OPENING_CENTRE[0] + SPEC_OPENING / 2, SPEC_OPENING_CENTRE[1]))),
        ("vents: over the Pi", at((SPEC_VENT_XS[-1] + SPEC_VENT[0] / 2, -21.5))),
        ("cable to CN105", at((SPEC_WALL_X + generator.LID_PLAN_STUB, SPEC_CABLE_Y))),
    ):
        item: DrawnString = one(page.find(label), label)
        assert item.box[0] > jacket.box[2]
        assert [end for start, end in page.lines if math.dist(end, target) < 0.01 and start[0] < item.box[0]], label


def test_the_lid_goes_on_last_after_the_readings_and_before_the_case_is_fixed(
    generator: ModuleType, tmp_path: Path
) -> None:
    """No page before Step 15 puts the lid on; Steps 13 to 15 keep it off for every reading; it goes on, then the case.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    pages: list[str] = [normalised(recorder.text()) for recorder in record_document(generator, tmp_path)]
    commissioning: int = generator.page_number("commissioning")
    for number, text in enumerate(pages[: commissioning - 1], 1):
        assert re.search(LID_GOES_ON, text, re.IGNORECASE) is None, number
    assert "First power without the Pi, the case's lid off" in pages[generator.page_number("install") - 1]
    assert "With the breaker still OFF and the lid still off" in pages[generator.page_number("wires-on") - 1]
    text: str = pages[commissioning - 1]
    order: tuple[str, ...] = (
        # The WebUI host is ready before the breaker goes on, so the board never waits powered for it.
        "The breaker is still OFF from Step 14: set this up first",
        "The lid stays off and the case rests flat on the cardboard box: keep children and pets away. Take the note "
        "off the breaker, switch it ON",
        # Each reading's probes go in with the breaker off and come out with it off.
        "Shut the Pi down (ssh -t pi@<pi> 'sudo poweroff', then wait 30 s) and switch the breaker OFF: the probes "
        "go in only while the board is dead.",
        "rest the black tip in A6 or C6 and the red tip in A12 or B12",
        "Your helper switches the breaker ON",
        # While the reader holds the tips, the helper shuts down and switches off; only then does a tip come out.
        "Your helper switches the unit off in the WebUI, then shuts the Pi down",
        "and switches the breaker OFF (step 1); once the meter reads under 1 V, lift the red tip out. Do steps 2 to 4 "
        "again with the red tip in B11 or C11",
        # The note goes back on the breaker after the last reading and stays on while the lid goes on.
        "then lift both tips out, and the note goes back on the breaker.",
        # The lid is checked the right way round and the right face out before its screws go in.
        f"{SPEC_LID_LAST} Lay it on, the face printed on the plate outside, {SPEC_WAY_ROUND} (the opening at the "
        "cable's end). Look straight into the opening: you see the LED. If not, the lid is turned round or upside "
        "down. Then keep the wires clear of the rim and drive the four M2.5 x 8 mm corner screws snug.",
        "stick the case's flat bottom there with its cable slot facing down, so that the cable hangs below the case, "
        "with removable adhesive strips",
        "Take the note off the breaker and switch it ON; after a minute",
        f"After installation: later readings. {SPEC_REOPEN}",
    )
    position: int = 0
    for phrase in order:
        found: int = text.find(phrase, position)
        assert found >= 0, phrase
        position = found + len(phrase)
    troubleshooting: str = pages[generator.page_number("troubleshooting") - 1]
    assert SPEC_REOPEN in troubleshooting


def test_no_page_speaks_of_a_window_of_probing_through_the_lid_or_of_an_open_board(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Every page of the guide describes the closed lid: no window, no probe through the lid, no board left open.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    for number, recorder in enumerate(record_document(generator, tmp_path), 1):
        text: str = normalised(recorder.text())
        for pattern in (
            r"\bwindows?\b",
            r"\bthrough the lid\b",
            r"\bboard (?:is |stays )?open\b",
            r"leaves? the.{0,20}board open",
        ):
            assert re.search(pattern, text, re.IGNORECASE) is None, (number, pattern)
    spot: str = normalised(record_page(generator, generator.page_number("cable-measure"), tmp_path).text())
    # A small child's finger passes the 8 mm opening; an adult's does not.
    assert (
        "The closed lid is why the case may go outside: once it is on, no adult's finger can reach the powered board "
        "and nothing can drop onto it" in spot
    )
