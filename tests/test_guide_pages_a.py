"""Check pages 1, 4 and 6 of the build guide against the build specification, the documents and the case generator.

Page 1 is what you are building, page 4 sets the Pi up on the desk and page 6 prints and prepares the case. The
specification's values (core and wire colours, holes, pins, safety rules, what is proven, commands, print facts, pilot
depths) are typed here as literals, never imported from the generator. Only the placement of a drawing on its page
(where the generator chose to put it) is read from the generator.

"""

from __future__ import annotations

import math
import re
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, TypeAlias

import pytest

from tests.guide_support import (
    PT_PER_MM,
    REPO_ROOT,
    Box,
    CanvasRecorder,
    DrawnCircle,
    DrawnString,
    Point,
    build_case,
    contains,
    load_generator,
    record_page,
    retired_phrases,
)

Route: TypeAlias = tuple[tuple[Point, ...], str, float]

# Specification sections 1.1 and 2: CN105 pin, core colour, board hole.
SPEC_CORES: tuple[tuple[int, str, str], ...] = (
    (1, "#dc2626", "C12"),
    (2, "#111827", "C10"),
    (3, "#eab308", "J5"),
    (4, "#ffffff", "H4"),
    (5, "#2563eb", "J3"),
)
# Specification section 2.1: Pi pin, wire colour, board hole.
SPEC_WIRES: tuple[tuple[int, str, str], ...] = (
    (8, "#2563eb", "A3"),
    (10, "#16a34a", "A4"),
    (1, "#7c3aed", "A5"),
    (6, "#111827", "A10"),
    (4, "#f97316", "A11"),
    (11, "#6b7280", "I9"),
    (9, "#854d0e", "J16"),
)
COLUMN_Y: dict[str, float] = dict(
    zip("ABCDEFGHIJ", (-13.97, -11.43, -8.89, -6.35, -3.81, 3.81, 6.35, 8.89, 11.43, 13.97), strict=True)
)
# Specification section 6: the case, in mm from its centre.
BOARD_Y: float = 17.0
LID_PILOTS: tuple[Point, ...] = tuple((sx * 37.0, sy * 36.4) for sx in (-1, 1) for sy in (-1, 1))
PI_PILOTS: tuple[Point, ...] = tuple((sx * 29.0, y) for sx in (-1, 1) for y in (-10.0, -33.0))
BOARD_PILOTS: tuple[Point, ...] = ((-20.32, 17.0), (20.32, 17.0))
RESTS: tuple[Point, ...] = tuple((sx * 22.225, 17.0 + sy * 15.875) for sx in (-1, 1) for sy in (-1, 1))
PILOT_RADIUS: float = 1.05
# Specification section 9: the six safety rules. Rule 4's "section 4" is the meter-check page. After the last reading,
# rule 1 names the breaker that feeds the indoor unit (often the outdoor unit's), rule 2 says when USB power is needed
# again and that the cable comes out under rule 1, and rule 3 says what the undocumented isolation means while the
# unit has power, which the old "touch only the board" contradicted. Rule 1 opens with why the breaker goes off: the
# mains inside the unit can kill. Rule 6 says that the work may void the unit's warranty.
SPEC_SAFETY: tuple[str, ...] = (
    "Mains voltage inside the indoor unit can kill. Switch off the breaker that feeds it (often the outdoor unit's) "
    "and wait five minutes before you open the unit, plug the cable in or pull it out.",
    "Never power the Pi from USB while its pin-4 wire is connected. The buck converter can push current backwards. "
    "If the Pi ever needs USB power again (on the desk after re-flashing, say), first unplug the cable as rule 1 says "
    "and pull the wire off Pi pin 4.",
    "While the controller is plugged into the unit, connect nothing else to the Pi: no USB, no HDMI, no keyboard. "
    "Whether CN105's ground is isolated from the mains is not documented: while the unit has power, touch the board, "
    "the cable and the Pi only with the meter's probes.",
    "Do every meter check on page 13 before the first power, and the first power without the Pi.",
    "12 V on the Pi's 5 V pin destroys the Pi; a short from CN105's 12 V to ground has blown a fusible resistor inside "
    "an indoor unit (one documented case, an MSZ-GE). Keep bare wire ends apart.",
    "Work on the unit is at your own risk and may void its warranty; if you are not comfortable opening it, do not.",
)
# Specification section 10, word for word, by status, with each status's colour on page 1.
SPEC_PROOF: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "Proven by others",
        "#16a34a",
        (
            "MiniSplitPi ran this circuit with a Pi Zero W on five MSZ-GE indoor units.",
            'Mitsubishi\'s own CN105 interfaces (MAC-5xx, PAC-USWHS002-WF-2) take "DC 12.7 V, max 2 W" from the same '
            "connector: that is what those accessories draw, not a published rating of the connector.",
            "Mitsubishi's WF-2 submittal lists the MSZ-GL family as compatible.",
        ),
    ),
    (
        "Calculated, not measured",
        "#f59e0b",
        (
            "A Zero 2 W limited to one core should draw about 0.8 W idle and about 1.7 W with its processor busy from "
            "CN105 (the buck converter's datasheet shows about 75 to 80 % efficiency at these loads). Wi-Fi bursts may "
            "briefly take more than 2 W.",
        ),
    ),
    (
        "Not proven",
        "#dc2626",
        (
            "Nobody has reported a Zero 2 W on CN105, or this circuit on an MSZ-GL06NA-U2, the target unit. "
            "Mitsubishi's chart for the WF-2 together with a thermostat receiver names only the MSZ-GL**NA-U1, and its "
            "service manual says the -U2 has a different indoor control board and power board from the -U1, so what "
            "holds for other MSZ-GL units may not hold for it.",
            "Nothing in this repository has been built, powered or run on a Pi, and the agent has never talked to a "
            "real indoor unit.",
            "The ElectroCookie board and the two modules have not been measured against the drawing values. The case "
            "has not been printed.",
        ),
    ),
)
# The facts about the WF-2 and the -U2 that the README and the wiring reference must state as the guide does.
PROOF_FACTS: tuple[str, ...] = (
    "PAC-USWHS002-WF-2",
    "lists the MSZ-GL family as compatible",
    "MSZ-GL**NA-U1",
    "MSZ-GL06NA-U2",
    "may not hold for it",
)
# Specification section 7 and the Makefile's bootstrap-rpi target: the commands page 4 prints, in order.
SPEC_PAGE4_COMMANDS: tuple[str, ...] = (
    "make bootstrap-rpi RPI_HOST=pi@<pi>",
    "ssh -t pi@<pi> 'sudo reboot'",
    "nproc",
    "ls -l /dev/serial0",
    "curl http://<pi>:8081/api/health",
    "sudo poweroff",
)
# What each step of deploy/rpi-bootstrap.sh changes, as the script and page 4 both name it.
SPEC_SCRIPT_STEPS: dict[int, tuple[str, ...]] = {
    1: ("enable_uart=1", "dtoverlay=disable-bt"),
    2: ("console",),
    3: ("maxcpus=1",),
    4: ("dtparam=audio=off", "camera_auto_detect=0", "display_auto_detect=0"),
    5: ("python3-serial", "python3-gpiozero", "rsync"),
    6: ("dialout", "gpio"),
    7: ("/opt/ac-control/rpi_agent", "ac-rpi-agent", "ac-wifi-watchdog"),
    8: ("Setup complete",),
}
# Raspberry Pi Imager settings, as docs/hardware/rpi-zero-setup-guide.md gives them.
SPEC_IMAGER: tuple[str, ...] = (
    "Raspberry Pi Zero 2 W",
    "Raspberry Pi OS Lite (64-bit)",
    "Customisation",
    "capital city",
    "Enable SSH",
    "Use public key authentication",
    "~/.ssh/id_ed25519.pub",
    "PWR IN",
)
# The case worker's slice of the closed lid and the sloped tie groove (round 3, enclosure/README.md): what, grams,
# metres and Bambu Studio's total time estimate.
SPEC_SLICES: tuple[tuple[str, str, str, str], ...] = (
    ("Base and lid, one plate", "64.99 g", "21.27 m", "2 h 29 min"),
    ("Base alone", "47.65 g", "15.60 m", "1 h 57 min"),
    ("Lid alone", "17.37 g", "5.69 m", "38 min"),
)
# The case worker's printability check for the Bambu Lab H2C (round 3): the 45 degree limit, the tie groove's 0.4 mm
# flat top as the one bridge, the 0.85 mm floor above it, the 2.1 mm pilot as the smallest gap and the 0.42 mm line.
SPEC_H2C_CHECK: str = (
    "Checked for the H2C: both parts fit its build volume. As they lie on the plate, no face is flatter than 45 "
    "degrees but the 0.4 mm top of the tie groove under the floor, a short bridge; the thinnest wall is 0.85 mm and "
    "the smallest gap 2.1 mm, against a 0.42 mm line. With automatic supports switched on, Bambu Studio adds none. "
    "That is geometry and the slicer's word: the case has not been printed yet."
)
# Specification section 6 and the case generator: the ten tapped holes.
SPEC_TAP_ROWS: tuple[tuple[str, ...], ...] = (
    ("4", "in the corners", "7 mm bosses up to the rim", "7.5 mm", "M2.5 x 8 mm", "the lid"),
    ("4", "under the Pi's holes", "5.5 mm posts, 4.6 mm tall", "5.4 mm", "M2.5 x 6 mm", "the Pi on its four posts"),
    (
        "2",
        "under the board's 3.2 mm holes, beside rows 1 and 17",
        "5.5 mm posts, 7.8 mm tall",
        "5.4 mm",
        "M2.5 x 6 mm",
        "the interface board on its two posts",
    ),
)
# The plan's post colours, its legend's names, the post diameters in mm and their positions.
SPEC_POSTS: tuple[tuple[str, str, float, tuple[Point, ...], bool], ...] = (
    ("Lid screw boss", "#cbd5e1", 7.0, LID_PILOTS, True),
    ("Pi post", "#99f6e4", 5.5, PI_PILOTS, True),
    ("Board post", "#fde68a", 5.5, BOARD_PILOTS, True),
    ("Board rest", "#e5e7eb", 5.5, RESTS, False),
)
# Specification rule 1: the connection to the unit is never described like this.
NOT_OPTIONAL: tuple[str, ...] = (r"\boptional\b", r"\bpending\b", r"\blater phase\b", r"\bout of scope\b")


def hole_mm(hole: str) -> Point:
    """Locate a board hole in board mm (row 1 at -X, column A at -Y), from the specification's formula.

    Args:
        hole: Such as `A3`.

    Returns:
        X and Y from the board centre.

    """
    return (int(hole[1:]) - 9) * 2.54, COLUMN_Y[hole[0]]


def header_pin_mm(pin: int) -> Point:
    """Locate a Pi header pin in case mm: centre line 3.5 mm in from the Pi's +Y edge, pin 1 at -X, odd pins inside.

    Args:
        pin: Physical pin.

    Returns:
        X and Y from the case centre.

    """
    centre_y: float = -21.5 + 15.0 - 3.5
    return ((pin + 1) // 2 - 10.5) * 2.54, centre_y + (1.27 if pin % 2 == 0 else -1.27)


def to_page(centre: Point, scale: float, point: Point) -> Point:
    """Convert case mm to page points.

    Args:
        centre: Page point of the case centre.
        scale: Points per mm.
        point: Case mm.

    Returns:
        Page coordinates.

    """
    return centre[0] + point[0] * scale, centre[1] + point[1] * scale


def normalised(text: str) -> str:
    """Collapse runs of whitespace, so that wrapped lines read as the sentence they came from.

    Args:
        text: Text.

    Returns:
        The text with single spaces.

    """
    return " ".join(text.split())


def record_routes(generator: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[Route]:
    """Record every wire, core and cable the generator draws with its route helper.

    Args:
        generator: Loaded guide generator.
        monkeypatch: Puts the helper back afterwards.

    Returns:
        A list that fills with `(page points, colour, width)` as pages are drawn.

    """
    routes: list[Route] = []
    original: Callable[..., None] = generator._draw_route

    def draw(c: Any, points: tuple[Point, ...], colour: str, width: float = 1.6) -> None:
        """Record a route, then draw it.

        Args:
            c: Canvas.
            points: Page points.
            colour: Its colour.
            width: Line width.

        """
        routes.append((tuple(points), colour, width))
        original(c, points, colour, width)

    monkeypatch.setattr(generator, "_draw_route", draw)
    return routes


def circles_at(recorder: CanvasRecorder, point: Point, radius: float, tolerance: float = 0.05) -> list[DrawnCircle]:
    """Find the circles of one radius centred on a page point.

    Args:
        recorder: What a page drew.
        point: Page point.
        radius: Radius in points.
        tolerance: Allowed distance and radius error.

    Returns:
        The circles.

    """
    return [
        circle
        for circle in recorder.circles
        if math.dist((circle.x, circle.y), point) < tolerance and abs(circle.radius - radius) < tolerance
    ]


def one(strings: list[DrawnString], what: str) -> DrawnString:
    """Require exactly one drawing of a string.

    Args:
        strings: The drawings found.
        what: The string, for the message.

    Returns:
        The one drawing.

    """
    assert len(strings) == 1, (what, strings)
    return strings[0]


def in_order(text: str, phrases: tuple[str, ...] | list[str]) -> None:
    """Require phrases to appear in a text in the given order.

    Args:
        text: The page's text.
        phrases: The phrases, first to last.

    """
    position: int = 0
    for phrase in phrases:
        found: int = text.find(phrase, position)
        assert found >= 0, (phrase, text[position : position + 300])
        position = found + len(phrase)


def content_strings(generator: ModuleType, recorder: CanvasRecorder) -> list[DrawnString]:
    """List the strings a page drew between its header band and its footer rule.

    Args:
        generator: Loaded guide generator.
        recorder: What the page drew.

    Returns:
        The strings.

    """
    header_bottom: float = generator.PAGE_H - generator.HEADER_H
    return [item for item in recorder.strings if item.box[1] < header_bottom and item.box[3] > 28]


def test_page_1_drawing_names_the_unit_cn105_cable_case_pi_board_and_wifi_link(tmp_path: Path) -> None:
    """The overview drawing labels everything the specification asks for, with the agent's and the WebUI's real ports.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 1, tmp_path)
    for label in (
        "Mitsubishi indoor unit",
        "control board",
        "CN105 (red)",
        "five-core cable, Tensility 30-01283",
        "its JST PAP-05V-S plug goes into CN105",
        "the case from above, lid off",
        "Raspberry Pi Zero 2 W",
        "interface board:",
        "seven wires to the Pi",
        "WebUI host",
        "Wi-Fi, 2.4 GHz",
        "WebUI to Pi, port 8081",
        "web page that controls",
        "the unit (port 8000)",
    ):
        one(page.find(label), label)
    cn105: DrawnString = one(page.find("CN105 (red)"), "CN105 (red)")
    centre_x: float = (cn105.box[0] + cn105.box[2]) / 2
    first: DrawnString = one([item for item in page.find("1") if abs(item.box[1] - cn105.box[1]) < 20], "pin 1")
    last: DrawnString = one([item for item in page.find("5") if abs(item.box[1] - cn105.box[1]) < 20], "pin 5")
    assert first.box[2] < centre_x < last.box[0]
    server: str = (REPO_ROOT / "src" / "ac_control" / "rpi_agent" / "server.py").read_text("utf-8")
    cli: str = (REPO_ROOT / "src" / "ac_control" / "cli.py").read_text("utf-8")
    assert "port: int = 8081" in server and '"0.0.0.0:8000"' in cli


def test_page_1_cable_runs_from_the_case_slot_to_cn105_with_its_cores_in_pin_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The jacket leaves the case through its +X wall; the five cores meet CN105's pins 1 to 5 in their colours.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Records the routes.

    """
    generator: ModuleType = load_generator()
    routes: list[Route] = record_routes(generator, monkeypatch)
    page: CanvasRecorder = record_page(generator, 1, tmp_path)
    centre: Point = generator.PAGE1_CASE_CENTRE
    scale: float = generator.PAGE1_CASE_SCALE
    case_right: float = centre[0] + 42.0 * scale
    pins: list[Box] = sorted(
        (rect.box for rect in page.rects if rect.fill == "#d6c27a" and rect.box[0] > case_right),
        key=lambda box: box[0],
    )
    assert len(pins) == 5
    # Each core ends at the foot of its pin.
    pin_points: list[Point] = [((box[0] + box[2]) / 2, box[1]) for box in pins]
    ending: list[tuple[int, str]] = []
    for points, colour, _ in routes:
        for index, point in enumerate(pin_points):
            if math.dist(points[-1], point) < 1.5:
                ending.append((index, colour))
    assert sorted(ending) == [(index, colour) for index, (_, colour, _) in enumerate(SPEC_CORES)]
    jackets: list[Route] = [
        route
        for route in routes
        if route[1] == "#111827"
        and route[0][0][0] < case_right
        and any(abs(x - case_right) < 0.01 and abs(y - (centre[1] + 4.0 * scale)) < 0.01 for x, y in route[0])
    ]
    assert len(jackets) == 1
    end: Point = jackets[0][0][-1]
    assert pin_points[0][0] <= end[0] <= pin_points[-1][0] and end[1] < min(y for _, y in pin_points)


def test_page_1_case_is_the_real_plan_with_the_board_wires_and_cores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The small case is the real plan: ten pilots, the board's used holes, each wire from its hole to its header pin.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Records the routes.

    """
    generator: ModuleType = load_generator()
    routes: list[Route] = record_routes(generator, monkeypatch)
    page: CanvasRecorder = record_page(generator, 1, tmp_path)
    centre: Point = generator.PAGE1_CASE_CENTRE
    scale: float = generator.PAGE1_CASE_SCALE
    for point in (*LID_PILOTS, *PI_PILOTS, *BOARD_PILOTS):
        assert circles_at(page, to_page(centre, scale, point), PILOT_RADIUS * scale), point

    def board_hole(hole: str) -> Point:
        """Locate a board hole on the page.

        Args:
            hole: Hole name.

        Returns:
            Page point.

        """
        x, y = hole_mm(hole)
        return to_page(centre, scale, (x, y + BOARD_Y))

    for pin, colour, hole in SPEC_WIRES:
        assert [
            points
            for points, route_colour, _ in routes
            if route_colour == colour
            and math.dist(points[0], board_hole(hole)) < 0.01
            and math.dist(points[-1], to_page(centre, scale, header_pin_mm(pin))) < 0.01
        ], (pin, hole)
        assert [circle for circle in circles_at(page, board_hole(hole), 0.75 * scale) if circle.fill == "#e2e8f0"]
    for _, colour, hole in SPEC_CORES:
        assert [
            points
            for points, route_colour, _ in routes
            if route_colour == colour and math.dist(points[0], board_hole(hole)) < 0.01
        ], hole
        assert [circle for circle in circles_at(page, board_hole(hole), 0.75 * scale) if circle.fill == "#e2e8f0"]


def test_page_1_safety_box_prints_the_six_rules_numbered_in_red(tmp_path: Path) -> None:
    """All six safety rules of the model, in the specification's order, each numbered in the box's red.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    assert generator.SAFETY_RULES == SPEC_SAFETY
    page: CanvasRecorder = record_page(generator, 1, tmp_path)
    text: str = normalised(page.text())
    one(page.find("2. Safety rules: keep them at every step"), "safety title")
    in_order(text, SPEC_SAFETY)
    # Rule 3 no longer lets anyone touch the powered board by hand; rule 2 unplugs the cable under rule 1.
    assert "touch the board, the cable and the Pi only with the meter's probes" in text
    assert "Touch only the board" not in text and "first unplug the cable as rule 1 says" in text
    numbers: list[DrawnString] = sorted(
        (
            item
            for item in page.strings
            if item.font == "Helvetica-Bold" and item.fill == "#dc2626" and item.text.isdigit()
        ),
        key=lambda item: -item.anchor[1],
    )
    assert [item.text for item in numbers] == ["1", "2", "3", "4", "5", "6"]
    for number, phrase in zip(numbers, SPEC_SAFETY, strict=True):
        first_line: DrawnString = one(
            [
                item
                for item in page.strings
                if item.anchor[1] == pytest.approx(number.anchor[1]) and 0 < item.box[0] - number.box[2] < 8
            ],
            phrase,
        )
        assert first_line.text[:20] == phrase[:20]


def test_page_1_order_of_work_takes_its_pages_from_the_page_table(tmp_path: Path) -> None:
    """Nine stages in strictly ascending page order, each linked, with zero backward page jumps; the lid goes on last.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 1, tmp_path)
    text: str = normalised(page.text())
    one(page.find("3. The order of work"), "order title")
    steps: tuple[tuple[str, str], ...] = (
        # The final cold read of round 3: the log on page 18 is printed before the work starts, and the desk setup
        # is one USB session, not a single boot (a failed check means running the script again).
        ("Read the circuit, sort all parts and tools; print the log (page 18).", "page 2, page 3"),
        ("Set the bare Pi up on USB, then unplug USB.", "page 4"),
        ("Check the bare board at 100 %; print the case and tap ten holes.", "page 5, page 6"),
        ("Cut and tin the link and seven wires; solder parts and Pi wires.", "page 7, page 8, page 9"),
        ("Mark cavity 1 and measure the cable (breaker off); crimp; solder cores.", "page 10, page 11, page 12"),
        ("Do every meter check (cable unplugged, seven wires off the Pi).", "page 13"),
        ("Assemble the case (seven wires stay taped off the Pi).", "page 14"),
        # Specification 2.1: first power, the wires on the Pi and the readings with it running all happen with the
        # lid off; the lid goes on last, before the case is fixed.
        ("Plug in and test first power; put the wires on the Pi. The lid stays off.", "page 15, page 16"),
        ("Commission, then close the lid last and fix the case (log: page 18).", "page 17"),
    )
    in_order(text, [part for step in steps for part in step])
    destinations: set[str] = {destination for destination, _ in page.links}
    assert destinations >= {f"page-{number}" for number in range(2, 19)}


def test_page_1_proof_groups_the_models_claims_by_status(tmp_path: Path) -> None:
    """Each status once, with its colour, then every claim of the model under it, in the specification's words.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    assert tuple((claim.status, claim.text) for claim in generator.PROOF) == tuple(
        (status, claim) for status, _, claims in SPEC_PROOF for claim in claims
    )
    page: CanvasRecorder = record_page(generator, 1, tmp_path)
    text: str = normalised(page.text())
    # The WF-2 is listed for the MSZ-GL family, not shown to work on the target's -U2.
    assert re.search(r"listed for MSZ-GL|compatible with (?:the )?MSZ-GL06NA|U2 is (?:not )?compatible", text) is None
    phrases: list[str] = []
    for status, colour, parts in SPEC_PROOF:
        label: DrawnString = one(page.find(status), status)
        assert [
            rect
            for rect in page.rects
            if rect.fill == colour and rect.box[2] <= label.box[0] and abs(rect.box[1] - label.box[1]) < 3
        ], status
        phrases += [status, *parts]
    in_order(text, phrases)
    # Where the files the pages name come from, and for which version: the project's public repository.
    project: dict[str, Any] = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert (
        f"This guide is for ac-control {project['version']}: the setup script, case files, WebUI files and bill of "
        "materials are in its repository, https://github.com/mxlei01/ac-control." in text
    )
    assert "no public address" not in text


def test_readme_and_wiring_reference_state_the_wf_2_and_u2_facts_as_the_guide_does() -> None:
    """README.md, cn105-wiring.md and the guide's model each give the WF-2's family listing and the -U2's limits."""
    generator: ModuleType = load_generator()
    model: str = " ".join(claim.text for claim in generator.PROOF)
    readme: str = (REPO_ROOT / "README.md").read_text("utf-8").replace("`", "")
    wiring: str = (REPO_ROOT / "docs" / "hardware" / "cn105-wiring.md").read_text("utf-8").replace("`", "")
    for name, text in (("guide", model), ("README.md", readme), ("cn105-wiring.md", wiring)):
        for fact in PROOF_FACTS:
            assert fact in text, (name, fact)
        assert re.search(r"listed for MSZ-GL|U2 is (?:not )?compatible", text) is None, name
    # In Markdown the two asterisks are code, not bold.
    for path in ("README.md", "docs/hardware/cn105-wiring.md"):
        assert "`MSZ-GL**NA-U1`" in (REPO_ROOT / path).read_text("utf-8"), path


def test_page_1_credits_minisplitpi_on_one_line(tmp_path: Path) -> None:
    """One line credits MiniSplitPi with its write-up and code, and links the differences on page 2.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 1, tmp_path)
    line: DrawnString = one([item for item in page.strings if "MiniSplitPi's" in item.text], "credit")
    assert "https://www.zakon.org/robert/projects/MiniSplitPi/" in line.text
    assert "https://github.com/hobbez/MiniSplitPi" in line.text
    assert "page 2" in line.text
    assert [
        box for destination, box in page.links if destination == "page-2" and line.box[1] - 3 < box[1] < line.box[3]
    ]


def test_page_1_explains_power_data_and_the_led_from_the_netlist(tmp_path: Path) -> None:
    """The three columns under the drawing name the pins, the UART settings and the LED test the specification gives.

    Args:
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(load_generator(), 1, tmp_path)
    text: str = normalised(page.text())
    in_order(
        text,
        (
            "Power",
            "CN105 pin 1 gives +12 V. The buck converter makes 5 V from it for the Pi's pin 4.",
            "no USB supply and no switch",
            "Data",
            "(CN105 pins 4 and 5) are 5 V signals",
            "3.3 V for the Pi's UART (pins 10 and 8), 2400 baud, 8 data bits, even parity, 1 stop bit.",
            "Status LED",
            "GPIO17 (pin 11) drives the LED through R1 (1 kOhm) back to pin 9.",
            # Specification 2.1: the closed lid has one 8.0 mm opening, straight above the LED, besides the vents.
            "The case's lid is closed but for one 8 mm opening over the LED and seven vents over the Pi.",
        ),
    )


def test_page_4_commands_are_the_ones_the_makefile_and_setup_guide_run(tmp_path: Path) -> None:
    """Page 4 prints exactly six commands, in order, in Courier; each one the Makefile or the setup guide runs.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 4, tmp_path)
    code: list[DrawnString] = sorted(
        (item for item in page.strings if item.font == "Courier"), key=lambda item: -item.anchor[1]
    )
    assert [item.text for item in code] == list(SPEC_PAGE4_COMMANDS)
    assert all(item.size >= 7.5 for item in code)
    makefile: str = (REPO_ROOT / "Makefile").read_text("utf-8")
    target: str = makefile.split("\nbootstrap-rpi:", 1)[1].split("\n\n", 1)[0]
    assert "$(RPI_HOST)" in target and "sudo bash deploy/rpi-bootstrap.sh" in target
    guide: str = (REPO_ROOT / "docs" / "hardware" / "rpi-zero-setup-guide.md").read_text("utf-8")
    for command in SPEC_PAGE4_COMMANDS[:2] + SPEC_PAGE4_COMMANDS[3:5]:
        assert command.replace("<pi>", "ac-living-room.lan") in guide, command


def test_page_4_lists_the_eight_steps_of_the_setup_script(tmp_path: Path) -> None:
    """Steps [1/8] to [8/8] top to bottom, each naming what the script's own step changes.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 4, tmp_path)
    script: str = (REPO_ROOT / "deploy" / "rpi-bootstrap.sh").read_text("utf-8")
    assert "[8/8]" in script and "[9/8]" not in script and "[1/9]" not in script
    markers: list[DrawnString] = sorted(
        (item for item in page.strings if re.fullmatch(r"\[\d+/\d+\]", item.text)), key=lambda item: -item.anchor[1]
    )
    assert [item.text for item in markers] == [f"[{number}/8]" for number in range(1, 9)]
    lower_edges: list[float] = [item.anchor[1] for item in markers[1:]] + [markers[-1].anchor[1] - 30]
    for number, (marker, lower) in enumerate(zip(markers, lower_edges, strict=True), 1):
        section: str = script.split(f"[{number}/8]", 1)[1].split(f"[{number + 1}/8]", 1)[0]
        row: str = normalised(
            " ".join(
                item.text
                for item in sorted(page.strings, key=lambda item: -item.anchor[1])
                if item.box[0] > marker.box[2] and lower + 1 < item.anchor[1] <= marker.anchor[1] + 0.01
            )
        )
        for literal in SPEC_SCRIPT_STEPS[number]:
            assert literal in section, (number, literal)
            assert literal in row, (number, literal, row)
    text: str = normalised(page.text())
    assert "Do not set AC_PI_ALL_CORES=1." in text and "AC_PI_ALL_CORES=1" in script


def test_page_4_imager_settings_are_the_setup_guides(tmp_path: Path) -> None:
    """The Imager settings and the PWR IN socket are the setup guide's, for the pi account the script needs.

    Args:
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(load_generator(), 4, tmp_path)
    text: str = normalised(page.text())
    guide: str = (REPO_ROOT / "docs" / "hardware" / "rpi-zero-setup-guide.md").read_text("utf-8")
    for literal in SPEC_IMAGER:
        assert literal in text and literal in guide, literal
    assert "Raspberry Pi OS (other) > Raspberry Pi OS Lite (64-bit)" in text
    assert "Raspberry Pi OS (other) → Raspberry Pi OS Lite (64-bit)" in guide
    in_order(
        text, ("Device", "Operating system", "Storage", "Customisation", "Hostname", "User", "pi, with a password")
    )
    script: str = (REPO_ROOT / "deploy" / "rpi-bootstrap.sh").read_text("utf-8")
    assert "id pi" in script


def test_page_4_checks_the_pi_after_the_reboot_then_powers_it_off(tmp_path: Path) -> None:
    """The nproc check prints 1, serial0 points to ttyAMA0, the health reply's fields; then poweroff and unplug USB.

    Args:
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(load_generator(), 4, tmp_path)
    text: str = normalised(page.text())
    in_order(
        text,
        (
            "nproc",
            "It prints 1: Linux runs on one core.",
            "ls -l /dev/serial0",
            "It points to ttyAMA0",
            "curl http://<pi>:8081/api/health",
            'The reply shows "mock_mode": false, and under "gpio" "mock_mode": false.',
            '"connected": false is right here, as no indoor unit is attached;',
            '"link_error" begins "No valid 0x7A handshake reply", not "Cannot open CN105 UART".',
            "sudo poweroff",
            "Wait for the green light to stop, then unplug USB.",
            "Leave the card in: only the indoor unit powers it now.",
        ),
    )
    cn105: str = (REPO_ROOT / "src" / "ac_control" / "rpi_agent" / "cn105.py").read_text("utf-8")
    assert "No valid 0x7A handshake reply" in cn105 and "Cannot open CN105 UART" in cn105
    server: str = (REPO_ROOT / "src" / "ac_control" / "rpi_agent" / "server.py").read_text("utf-8")
    assert '"mock_mode": runtime.requested_mock' in server and '"connected": runtime.cn105.state.connected' in server


def test_page_4_keeps_usb_and_the_units_power_apart_and_asks_for_the_header(tmp_path: Path) -> None:
    """A red note says USB is for this page only and quotes safety rule 2; the header is soldered first if missing.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 4, tmp_path)
    text: str = normalised(page.text())
    title: DrawnString = one(page.find("USB power is for this page only."), "USB note")
    assert title.font == "Helvetica-Bold" and title.fill == "#dc2626"
    assert title.anchor[1] > max(item.anchor[1] for item in page.find("Before you start"))
    assert "USB power and the unit's power are never connected together" in text
    assert normalised(generator.SAFETY_RULES[1]) in text and "first unplug the cable as rule 1 says" in text
    in_order(text, ("2x20 pin header", "needs one soldered first: a 2x20, 2.54 mm male header in its 40 holes"))
    warning: DrawnString = one(page.find("Do not set AC_PI_ALL_CORES=1."), "one-core warning")
    assert warning.fill == "#b45309"
    # No hint of a Pi with a supply of its own: this one runs from the indoor unit. The warning says what the setting
    # it names does (the final cold read of round 3 met it with no explanation).
    assert (
        "Do not set AC_PI_ALL_CORES=1. That setting makes the script skip the one-core limit, which must stay on: this "
        "Pi runs from the indoor unit." in text
    )
    assert "own power supply" not in text
    # The folder is named by the repository it copies, not sent to page 1 to look it up.
    assert (
        "A computer with a card reader, Raspberry Pi Imager, make, rsync and ssh, an SSH key (~/.ssh/id_ed25519.pub) "
        "and the ac-control folder, a copy of https://github.com/mxlei01/ac-control." in text
    )
    assert "this guide comes from" not in text
    # The Pi's draw can be measured on the desk before it goes on CN105, while it boots and runs the setup; the
    # 0.3 A is Mitsubishi's 2 W through the buck; no limit is invented for CN105, and the page says which check
    # decides. The meter is named before the first boot, so that it is in the supply while the Pi boots (the final
    # cold read of round 3).
    in_order(
        text,
        (
            "Before you start",
            "A USB power supply and a micro-USB cable, for this page only, and a USB power meter between them if you "
            "have one (card 5).",
            "2. Boot it on USB power",
            "With the power meter in the supply, note its highest current in boot and setup: on CN105 the Pi takes "
            "about that times 5 V, plus a quarter for the buck. Mitsubishi's CN105 accessories draw at most 2 W (0.3 A "
            "here). No limit is published for CN105; the readings with the Pi running (page 17) decide.",
            "Write the hostname and the peak current in the log (page 18); units.yaml needs the hostname (page 17).",
        ),
    )
    assert "Boot it on USB power, once" not in text and "for the record only" not in text


def test_page_6_plan_is_the_base_at_actual_size(tmp_path: Path) -> None:
    """At 100 % the plan has every pilot and rest where the case has them, with a 50 mm scale check.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 6, tmp_path)
    centre: Point = generator._page5_plan_centre()
    for point in (*LID_PILOTS, *PI_PILOTS, *BOARD_PILOTS):
        assert circles_at(page, to_page(centre, PT_PER_MM, point), PILOT_RADIUS * PT_PER_MM), point
    for point in RESTS:
        assert circles_at(page, to_page(centre, PT_PER_MM, point), 2.75 * PT_PER_MM), point
    assert [
        line
        for line in page.lines
        if abs(line[0][1] - line[1][1]) < 0.01 and abs(abs(line[1][0] - line[0][0]) - 50 * PT_PER_MM) < 0.01
    ]
    one(page.find("Printed at 100 %, the end marks are 50 mm apart."), "scale caption")
    card_title: DrawnString = one(page.find("1. The base from above, at actual size"), "plan title")
    left_edge: float = centre[0] - 42 * PT_PER_MM
    assert generator.MARGIN < left_edge and centre[1] + 41 * PT_PER_MM < card_title.box[1]
    for label in ("Raspberry Pi Zero 2 W", "pin 1", "interface board", "cable slot", "floor tie"):
        one(page.find(label), label)


def test_page_6_legend_matches_the_posts_on_the_plan(tmp_path: Path) -> None:
    """Each kind of post has the legend's colour on the plan, and the legend draws it at actual size by its name.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 6, tmp_path)
    centre: Point = generator._page5_plan_centre()
    for name, colour, diameter, points, pilot in SPEC_POSTS:
        radius: float = diameter / 2 * PT_PER_MM
        for point in points:
            assert [
                circle
                for circle in circles_at(page, to_page(centre, PT_PER_MM, point), radius)
                if circle.fill == colour
            ]
        label: DrawnString = one(page.find(name), name)
        symbols: list[DrawnCircle] = [
            circle
            for circle in page.circles
            if circle.fill == colour
            and abs(circle.radius - radius) < 0.05
            and 0 < label.box[0] - circle.x < 20
            and abs(circle.y - label.anchor[1]) < 14
        ]
        assert len(symbols) == 1, (name, symbols)
        pilots: list[DrawnCircle] = circles_at(page, (symbols[0].x, symbols[0].y), PILOT_RADIUS * PT_PER_MM)
        assert bool(pilots) == pilot, name
    text: str = normalised(page.text())
    assert "Board rest Four, as tall as the board posts, under the board's corner holes; no hole, no screw." in text


def test_page_6_print_facts_are_the_case_slice(tmp_path: Path) -> None:
    """The project file, its presets and the slicer's estimates are the case worker's, as enclosure/README.md has them.

    Args:
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(load_generator(), 6, tmp_path)
    text: str = normalised(page.text())
    readme: str = (REPO_ROOT / "enclosure" / "README.md").read_text("utf-8")
    project: DrawnString = one(page.find("enclosure/output/case/ac_control_case.3mf"), "project")
    assert project.font == "Courier"
    folder: Path = REPO_ROOT / "enclosure" / "output" / "case"
    for name in ("ac_control_case.3mf", "case_base.stl", "case_lid.stl"):
        assert (folder / name).is_file()
    # The two STLs lie in the project's own folder, and the page says so (the final cold read of round 3).
    in_order(
        text,
        (
            "enclosure/output/case/ac_control_case.3mf",
            "case_base.stl floor down",
            "case_lid.stl outer face down, from the same folder, with supports off",
        ),
    )
    for row in SPEC_SLICES:
        in_order(text, row)
    for _, grams, metres, time in SPEC_SLICES:
        assert f"| {grams} | {metres} | {time} |" in readme
    for preset in (
        "Bambu Lab H2C",
        "0.4 mm nozzle",
        "0.20 mm High Quality",
        "Generic PETG",
        "Textured PEI Plate",
        "2 walls, 15 % grid infill, no supports",
    ):
        assert preset in text, preset
    assert "Bambu Studio 02.09.02.62" in text and "Bambu Studio 02.09.02.62" in readme
    assert "These are Bambu Studio 02.09.02.62's total estimates, the printer's own start and end included" in text
    assert "Total estimate" in readme
    # What was checked for the H2C, in the README's numbers, and what it does not prove.
    assert SPEC_H2C_CHECK in text
    for fact in ("0.4 mm bridge", "0.85 mm", "0.42 mm", "45°", "Nothing has been printed"):
        assert fact in readme, fact
    assert "There is no USB opening and no button hole" in text
    assert (
        "The lid is closed but for one 8 mm opening straight above the LED, seven vents over the Pi and four screw "
        "holes." in text
    )


def test_page_6_tap_table_matches_the_case_generator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ten pilots of 2.1 mm, at the depths and in the posts the case generator builds, with the screws they take.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Runs the case generator against stand-ins for Blender.

    """
    _, recorder = build_case(monkeypatch)
    pilots: list[Any] = recorder.named(recorder.cylinders, "Pilot")
    depths: dict[float, set[float]] = {}
    for _, radius, depth, (x, _, _) in pilots:
        assert radius == pytest.approx(PILOT_RADIUS)
        depths.setdefault(round(abs(x), 2), set()).add(round(depth - 1, 2))
    assert len(pilots) == 10
    assert depths == {37.0: {7.5}, 29.0: {5.4}, 20.32: {5.4}}
    page: CanvasRecorder = record_page(load_generator(), 6, tmp_path)
    text: str = normalised(page.text())
    one(page.find("4. Tap the ten holes; the screws"), "tap title")
    in_order(text, ("Holes", "Where", "Printed in", "Pilot depth", "Screws", "They hold"))
    for row in SPEC_TAP_ROWS:
        in_order(text, row)
    assert "All ten screw holes are printed 2.1 mm pilots, and none goes through the bottom." in text
    assert "So you need six M2.5 x 6 mm and four M2.5 x 8 mm screws." in text
    # The lid's screws go in last, on the commissioning page, not with the wires (specification 2.1).
    assert "The screws go in on page 14; the lid's go in last of all, on page 17." in text


def test_page_6_confirms_step_3_board_check_before_printing(tmp_path: Path) -> None:
    """The note confirming Step 3's bare-board check sits above the print card and tapping card, and links page 5.

    Args:
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(load_generator(), 6, tmp_path)
    text: str = normalised(page.text())
    lead: DrawnString = one(page.find("Board checked in Step 3:"), "board check")
    assert lead.fill == "#0f766e"
    for title in ("2. Print it", "3. Check the print and the lid", "4. Tap the ten holes; the screws"):
        assert lead.anchor[1] > one(page.find(title), title).anchor[1]
    assert "matched the 100 % drawing on page 5. If any hole was out by more than 0.3 mm" in text
    assert "enclosure/README.md" in text
    assert any(destination == "page-5" for destination, _ in page.links)


def test_page_6_says_what_to_measure_on_the_print(tmp_path: Path) -> None:
    """The check card gives the case's size and heights, the closed lid laid on the right way round, and the slot.

    Args:
        tmp_path: Per-test temporary directory.

    """
    page: CanvasRecorder = record_page(load_generator(), 6, tmp_path)
    text: str = normalised(page.text())
    in_order(
        text,
        (
            "3. Check the print and the lid",
            "the base is 84 x 82 mm outside and 35.6 mm tall, and the lid is 2.4 mm thick.",
            "The cable slot is 5.4 mm wide and open at the top",
            # The print is checked where PETG goes wrong first: the groove printed over air, strings, the pilots.
            "Push a 2.5 mm cable tie down one floor slot, along the groove underneath and up the other slot, then pull "
            "it out. Cut away any PETG strings there, in the vents and in the lid's opening. Check with the calipers' "
            "depth rod that each pilot is open to its depth (card 4).",
            # The face that lay on the Textured PEI Plate goes outside: the page names it by its texture.
            "Lay the lid on the base the way it will go, the face printed on the plate outside (its textured face): "
            "vents over the Pi's place, the 8 mm opening over the board near the cable slot, the four 3 mm holes over "
            "the lid screw bosses. It takes no tapping. Keep it and its screws aside: it goes on last (page 17).",
            # Then the pilots are tapped, after they were seen open.
            "4. Tap the ten holes; the screws",
        ),
    )


@pytest.mark.parametrize("number", [1, 4, 6])
def test_pages_text_stays_apart_inside_the_content_area(tmp_path: Path, number: int) -> None:
    """No two strings overlap, none leaves the content area, and body and command text are 7.5 pt or larger.

    Args:
        tmp_path: Per-test temporary directory.
        number: Page number.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, number, tmp_path)
    strings: list[DrawnString] = content_strings(generator, page)
    assert strings
    overlaps: list[tuple[str, str]] = [
        (first.text, second.text)
        for index, first in enumerate(strings)
        for second in strings[index + 1 :]
        if first.box[0] < second.box[2]
        and second.box[0] < first.box[2]
        and first.box[1] < second.box[3]
        and second.box[1] < first.box[3]
    ]
    assert overlaps == []
    area: Box = (generator.MARGIN, generator.CONTENT_BOTTOM, generator.PAGE_W - generator.MARGIN, generator.CONTENT_TOP)
    for item in strings:
        assert contains(area, item.box, slack=0.0), (item.text, item.box)
        if item.font in ("Helvetica", "Courier"):
            assert item.size >= 7.5, (item.text, item.size)


@pytest.mark.parametrize("number", [1, 4, 6])
def test_pages_use_no_retired_words_and_never_call_cn105_optional(tmp_path: Path, number: int) -> None:
    """None of the retired vocabulary, no long-lead claim, and nothing calling the connection optional or pending.

    Args:
        tmp_path: Per-test temporary directory.
        number: Page number.

    """
    page: CanvasRecorder = record_page(load_generator(), number, tmp_path)
    text: str = page.text()
    assert retired_phrases(text) == []
    for item in page.strings:
        assert retired_phrases(item.text) == [], item.text
    for pattern in NOT_OPTIONAL:
        assert re.search(pattern, text, re.IGNORECASE) is None, pattern


@pytest.mark.parametrize("number", [1, 3, 4, 6, 10, 14, 15, 17, 18])
def test_page_references_follow_the_page_table_and_are_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    """Renumber every page by 20: each reference the page draws follows, so none is typed; each one is a link.

    The one exception is safety rule 4, whose reference the model writes when it is loaded.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Renumbers the page table.
        number: Page number.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, number, tmp_path)
    for item in page.strings:
        for match in re.finditer(r"\bpage (\d+)\b", item.text):
            left: float = item.box[0]
            assert [
                box
                for destination, box in page.links
                if destination == f"page-{match.group(1)}"
                and box[0] >= left - 1
                and box[1] < item.box[3]
                and box[3] > item.box[1]
            ], item.text
    original: Callable[[str], Any] = generator.guide_page

    def shifted(key: str) -> Any:
        """Give a page with its number raised by 20.

        Args:
            key: Page key.

        Returns:
            The page, renumbered.

        """
        found: Any = original(key)
        return found._replace(number=found.number + 20)

    monkeypatch.setattr(generator, "guide_page", shifted)
    text: str = normalised(record_page(generator, number, tmp_path).text())
    text = text.replace(normalised(generator.SAFETY_RULES[3]), "")
    references: list[int] = [int(found) for found in re.findall(r"\bpage (\d+)\b", text)]
    assert references
    assert all(reference > 20 for reference in references), references
