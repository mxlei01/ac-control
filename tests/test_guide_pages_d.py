"""Check pages 10, 11, 12, 19, 21 and 22 of the build guide against the build specification.

Pages 10, 11 and 12 measure the cable run and mark Cavity 1, crimp and seat the PA plug, and solder the five cable
cores; page 19 plugs in and tests first power without the Pi; page 21 powers on, commissions and fixes the case to the
unit; and page 22 gives the troubleshooting table and printable check log.

"""

from __future__ import annotations

import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.guide_support import (
    REPO_ROOT,
    Box,
    CanvasRecorder,
    DrawnString,
    Point,
    contains,
    load_generator,
    overlapping_strings,
    record_page,
    retired_phrases,
)

PITCH: float = 2.54
COLUMN_Y: dict[str, float] = dict(
    zip("ABCDEFGHIJ", (-13.97, -11.43, -8.89, -6.35, -3.81, 3.81, 6.35, 8.89, 11.43, 13.97), strict=True)
)
BOARD_HALF: Point = (25.4, 19.05)
CARD_FILL: str = "#f8fafc"
SPEC_CAVITIES: tuple[tuple[int, str, str, str, int], ...] = (
    (1, "red", "+12 V", "C12", 55),
    (2, "black", "GND", "C10", 55),
    (3, "yellow", "+5 V", "J5", 105),
    (4, "white", "TX", "H4", 105),
    (5, "blue", "RX", "J3", 105),
)
JACKET_END: Point = (27.9, -13.0)
SPEC_READINGS: tuple[tuple[str, str, str, str], ...] = (
    (
        "A12 or B12",
        "+12 V",
        "row 11 (the Pi's 5 V) and row 13 (the buck's En)",
        "9 to 13 V, the service manual's band; 12 to 13 V is usual, and anything in the band passes",
    ),
    ("B11 or C11", "the Pi's 5 V", "row 10 (ground) and row 12 (+12 V)", "4.9 to 5.25 V"),
    ("G5, H5 or I5", "the unit's 5 V", "row 4 (the unit's TX) and row 6 (ground)", "4.5 to 5.5 V"),
    ("B5 or C5", "the Pi's 3.3 V", "row 4 (the Pi's RX) and row 6 (ground)", "under 0.5 V"),
)
SPEC_RUNNING: tuple[tuple[str, str, str, str], ...] = (
    ("A12 or B12", "+12 V", "row 11 (the Pi's 5 V) and row 13 (the buck's En)", "9 to 13 V"),
    ("B11 or C11", "the Pi's 5 V", "row 10 (ground) and row 12 (+12 V)", "4.8 to 5.25 V"),
)
SPEC_LED_MEANING: str = (
    "The status LED shows the power state the agent last read from the unit: at start-up, at each Refresh Status and "
    "after each command. The agent does not poll in the background, so after a change made with the unit's own remote "
    "the LED (and the WebUI) catch up at the next refresh."
)
SPEC_COMMANDS: tuple[str, ...] = (
    "curl http://<pi>:8081/api/health",
    'curl "http://<pi>:8081/api/state?refresh=1"',
    "curl -fsS -X POST http://127.0.0.1:8081/api/led/test",
)
AGENT_SOURCES: tuple[Path, ...] = tuple(
    REPO_ROOT / "src" / "ac_control" / "rpi_agent" / name for name in ("server.py", "cn105.py", "gpio_controller.py")
)
# The step that makes the unit dead before it is opened, on pages 10 and 19: the remote first and the vane seen closed,
# as the service manual has it, then the breaker, with a note taped over it so that nobody else switches it back on
# while the builder works.
SPEC_BREAKER_STEP: str = (
    "Switch the unit off with its remote and wait until its vane has closed. Then switch off the breaker that feeds it "
    "(often the outdoor unit's): the remote alone is not enough. Tape a note over the breaker so that nobody else "
    "switches it on while you work. Check that the unit is dead: its lamps stay dark and it does not beep at the "
    "remote. Wait five minutes."
)


def hole_xy(hole: str) -> Point:
    """Locate a hole in board mm from the specification's formula.

    Args:
        hole: Hole name such as `C12`.

    Returns:
        X along the rows and Y across them, from the board centre.

    """
    return (int(hole[1:]) - 9) * PITCH, COLUMN_Y[hole[0]]


def cards(page: CanvasRecorder) -> dict[str, Box]:
    """Map each card's title to the card's box.

    Args:
        page: What a page drew.

    Returns:
        Title to `(x0, y0, x1, y1)`.

    """
    boxes: list[Box] = [rect.box for rect in page.rects if rect.rounded and rect.fill == CARD_FILL]
    titles: list[DrawnString] = [
        item for item in page.strings if item.font == "Helvetica-Bold" and item.size == 10 and item.fill == "#ffffff"
    ]
    found: dict[str, Box] = {}
    for title in titles:
        holders: list[Box] = [box for box in boxes if contains(box, title.box)]
        assert len(holders) == 1, title.text
        found[title.text] = holders[0]
    assert len(found) == len(boxes)
    return found


def row_text(strings: list[DrawnString], first: DrawnString) -> str:
    """Join the strings printed on one baseline with a given string, left to right.

    Args:
        strings: Candidate strings.
        first: A string on that baseline.

    Returns:
        The line's text.

    """
    line: list[DrawnString] = [item for item in strings if abs(item.anchor[1] - first.anchor[1]) < 0.01]
    return " ".join(item.text for item in sorted(line, key=lambda item: item.box[0]))


def card_text(page: CanvasRecorder, card: Box) -> str:
    """Join a card's strings in drawing order, with single spaces.

    Args:
        page: What a page drew.
        card: The card's box.

    Returns:
        The text.

    """
    return " ".join(" ".join(item.text for item in page.within(card)).split())


def test_page_10_measures_the_run_and_marks_cavity_1_with_breaker_off_without_jumping_ahead(tmp_path: Path) -> None:
    """Page 10 (Step 8) chooses the unit-side spot, opens the dead unit, paint-dots Cavity 1 and cuts the cable.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 10, tmp_path)
    text: str = " ".join(page.text().split())
    for phrase in (
        # What the visit takes, listed on its own page: the paper and masking tape too, for the note that step 2 tapes
        # over the breaker.
        "You need: Service manual of your exact indoor unit, screwdriver to open the unit, one empty JST PAP-05V-S "
        "housing, paint (for a dot of paint), a tape measure, Tensility 30-01283 cable, wire cutters, and paper and "
        "masking tape for a note on the breaker.",
        # The case's size is on the page that chooses its place (the final cold read of round 3).
        "With the unit still closed, choose the case's place on the side of the indoor unit (Card 2), for a case 84 x "
        "82 mm and 38 mm deep with its lid (page 6): where the cable reaches CN105 without a tight bend or a pull on "
        "the plug",
        # Specification 2.1: the LED sits low, so the place must let you look straight into the opening.
        "and where you can face the lid: the LED is seen if you look straight into the opening, within about 15 "
        "degrees of straight on.",
        SPEC_BREAKER_STEP,
        # The hazards inside the unit, before it is opened.
        "stay clear of the mains terminal block (208/230 V AC) and indoor power board (about 300 V DC)",
        # Nobody has yet seen what the target unit's board prints beside CN105, and a reversed plug passes every meter
        # check: without a printed 1 the builder stops. Step 6 measures with a tape inside the open unit, so step 3
        # names it (the final safety review of round 3).
        "Find the red five-pin CN105 connector and the 1 and 5 printed beside it; if no 1 is printed there, stop. If "
        "the manual gives its pins, they must read 1 +12 V, 2 GND, 3 +5 V, 4 TX, 5 RX (card 3 on page 2); if they "
        "differ, stop. From here on handle only CN105, the housing and the tape measure, kept clear of the terminal "
        "block and the power board.",
        "Find cavity 1 before you seat any contact",
        "Mark that end with a dot of paint",
        # The open unit is the only place to see the room for the F1 holder, which page 17 fits with the unit closed.
        "Find a place near CN105 for the F1 holder and its two joints (page 17), clear of mains wiring, moving parts "
        "and moisture with the panel closed. Write down its length ______, width ______ and depth ______ mm.",
        "the dot, not any number moulded on the housing, decides where the red core goes.",
        # The slot faces down, so the cable comes up into it from below; the 150 mm is for its ends inside the case.
        "Measure the cable's way from CN105 out through an existing gap in the casing (never cut it) to where the "
        "case's cable slot will be, coming up into the slot from below, as it faces down (Card 2). If that way needs a "
        "tight bend, choose the place again.",
        "Close the unit before the breaker goes back on. Cut the cable 150 mm longer, for its ends inside the case, "
        "plus a 150 mm scrap piece",
        # The note that step 2 tapes over the breaker comes off before the breaker goes back on.
        "With the unit closed, take the note off the breaker and switch it back on: the unit runs as before until "
        "Step 17 (page 19) switches it off again.",
        "Each badge gives the breaker's state. Red: the unit has power.",
        "NO: cold air & drips under vanes",
        "Cavity 1 (paint dot)",
        # Specification 2.1 and 2.3: the case goes on the outside, and the closed lid is why it may. The cable slot
        # stays open above the cable: it faces down. A small child's finger passes the 8 mm opening, so the page says
        # whose finger cannot, and that nothing is pushed through the openings.
        "MiniSplitPi fixed its case to the outside of the unit, on the side or underneath. The closed lid is why the "
        "case may go outside: once it is on, no adult's finger can reach the powered board and nothing can drop onto "
        "it, and the only openings left are the 8 mm one over the LED, the vents over the Pi and the 5.4 mm cable slot "
        "above the cable. Push nothing through them and keep the case out of children's reach: whether CN105 is "
        "isolated from the mains is not documented (safety rule 3). Under a wall unit are its outlet and vanes, whose "
        "cold air and drips can still reach those "
        "openings, so pick a spot on the side where the front panel still opens. The case goes on with its cable slot "
        "facing down, so that the cable hangs below the case: drips run off the cable before they reach the slot, and "
        "the lid faces out.",
    ):
        assert phrase in text, phrase
    # The badges are the breaker's state at each step: on while the spot is chosen with the unit closed, off from
    # switching it off until the unit is closed, and on again at the end.
    states: list[str] = [
        item.text
        for item in sorted(page.strings, key=lambda item: -item.anchor[1])
        if item.text in ("OFF", "ON", "ON, THEN OFF") and item.fill == "#ffffff"
    ]
    assert states == ["ON", "OFF", "OFF", "OFF", "OFF", "OFF", "ON"]
    assert "breaker is back on" in text


def test_page_11_crimps_the_contacts_with_drawings_cavity_table_and_fallback(tmp_path: Path) -> None:
    """Page 11 (Step 9) gives the crimp figures, 2.1 kg pull test, drawings A/B/C, cavity table and factory fallback.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 11, tmp_path)
    card: Box = cards(page)["3. Cavity, core and hole"]
    cells: list[DrawnString] = page.within(card)
    for pin, colour, signal, hole, length in SPEC_CAVITIES:
        (cavity,) = [item for item in cells if item.text == str(pin)]
        assert row_text(cells, cavity) == f"{pin} {colour} {signal} {hole} {length} mm", pin
    fig_card: Box = cards(page)["2. The contact, enlarged"]
    inside: list[str] = [item.text for item in page.within(fig_card)]
    assert [t[0] for t in inside if re.match(r"[ABC]\. ", t)] == ["A", "B", "C"]
    text: str = " ".join(page.text().split())
    for phrase in (
        "Strip one core 2.0 to 2.1 mm (keep every strand; no solder)",
        # JST asks for its own tooling: the kit's die is a trial against that advice.
        "try the DxCRIMP kit's JST-PH die first (not JST's tooling, and not yet tried on this contact), and JST "
        "WC-620, the tool JST lists, if its crimps fail step 2.",
        "hang a weight of 2.1 kg from the core (a bag with 2.1 litres of water will do)",
        "crimp height is 0.60 ± 0.05 mm",
        "red in 1, black in 2, yellow in 3, white in 4 and blue in 5",
        "If crimping fails: use JST APAPA22K305 factory-crimped PA leads (DigiKey 455-3086-ND)",
        "(heat-shrink on the core first, solder, shrink it over the joint)",
    ):
        assert phrase in text, phrase


def test_page_12_solders_the_five_cable_cores_and_routes_them_safely(tmp_path: Path) -> None:
    """Page 12 (Step 10) strips 110 mm of jacket, checks via B05B-PASK, solders joints 30-34 and checks stray strands.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 12, tmp_path)
    text: str = " ".join(page.text().split())
    for phrase in (
        "strip the jacket back 110 mm",
        "black and red 55 mm; yellow, white and blue 105 mm",
        # JST's handling precautions allow only the mating header in the contacts for a continuity check.
        "probe each contact through the JST B05B-PASK test header (nothing else goes into the plug: a probe can spread "
        "its contacts) to its tinned core end: each beeps.",
        "in this order: black C10, red C12, yellow J5, white H4 and blue J3 (blue in J3, not A3",
        "Yellow, white and blue go round the row-17 end, off the board, along the column-J edge",
        "Remove the test header. Support the jacket so it cannot pull on a joint.",
        "Pause after the red wire.",
        "look under a magnifier for stray strands reaching rows 11 and 13: C11 and C13, and B11, D11, B13 and D13",
        "Fix any fault before soldering yellow, white and blue.",
        "check all 34 underside joints and the 16 module pads on top",
        "Leave all power disconnected for the meter checks.",
    ):
        assert phrase in text, phrase
    assert text.index("Remove the test header") < text.index("solder underneath in this order")
    assert text.index("Pause after the red wire") < text.index("After red, look") < text.index("Gently tug each core")
    top_card: Box = cards(page)["2. The cores on the board (top side)"]
    named: set[str] = {item.text for item in page.within(top_card) if re.fullmatch(r"[A-J]\d{1,2}", item.text)}
    assert named == {hole for _, _, _, hole, _ in SPEC_CAVITIES}
    assert page.find("to CN105")


def test_page_19_plugs_into_cn105_and_takes_the_four_first_power_readings_without_the_pi(tmp_path: Path) -> None:
    """Page 19 (Step 17) checks breaker OFF -> ON, THEN OFF, empty probe holes and the four DC pass bands.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 19, tmp_path)
    card1: Box = cards(page)["1. Plug in and power the board alone"]
    assert (
        "Stop unless F1 is verified, fitted and tested, with the bench supply removed. Plug the cable into CN105"
        in card_text(page, card1)
    )
    states: list[str] = [
        item.text
        for item in sorted(page.within(card1), key=lambda item: -item.anchor[1])
        if item.text in ("OFF", "ON", "ON, THEN OFF") and item.fill == "#ffffff"
    ]
    assert states == ["OFF", "OFF", "OFF", "ON, THEN OFF"]
    card2: Box = cards(page)["2. First power, without the Pi"]
    cells: list[DrawnString] = page.within(card2)
    text2: str = card_text(page, card2)
    for holes, strip, neighbours, band in SPEC_READINGS:
        (first,) = [item for item in cells if item.text == holes]
        assert row_text(cells, first).startswith(f"{holes} {strip} "), holes
        assert neighbours in text2 and band in text2, holes
    # The note goes back on the breaker with it, as after the last reading.
    assert "Any reading outside its band? Breaker off, note back on it; find out why before you go on." in text2
    assert "3. Empty holes to rest probes in" in cards(page)
    # The final safety review of round 3: one way to probe a powered board on every page. The probes go in and move
    # only while the board is dead; a helper works the breaker, as on page 21. The note that step 1 tapes over the
    # breaker comes off only when the helper takes the breaker over, and goes back on after the last reading.
    text1: str = card_text(page, card1)
    assert (
        "A helper takes the note off and works the breaker, and the probes go in and move only while the board is "
        "dead. For each of the four readings in Card 2: with the breaker off, rest both tips; your helper switches the "
        "breaker on; read; your helper switches it off, and once the meter reads under 1 V you move the red tip to the "
        "next. After the last reading the breaker stays off and the note goes back on it: lift both tips out." in text1
    )
    assert "Switch the breaker on. Touch" not in text1
    assert "red in turn, moved only while the breaker is off (step 4):" in text2
    # Step 3's "unplug and stop" leads somewhere: the plug is made again on a new housing, its cavity 1 taken from the
    # old plug as it sat in CN105, and checked again before it goes back in (the final cold read of round 3).
    assert (
        "If the blue core sat at the 1. Before you unplug, put a dot of paint on the end of the housing that sits over "
        "the 1. Unplug it (above), hold a new JST PAP-05V-S housing the same way round beside it and dot the same end. "
        "Cut the five cores off behind the old contacts, then crimp and seat five new ones from the new dot, red in "
        "cavity 1 (page 11). Do K1 and K2 (page 13) and the plug check of page 12 again before you plug it in." in text2
    )


def test_page_21_commissions_adds_units_yaml_measures_running_rails_and_fixes_the_case(tmp_path: Path) -> None:
    """Page 21 (Step 19) prints the three agent commands, valid units.yaml, two running readings and safe case mounting.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 21, tmp_path)
    # Card 1 sets the WebUI host up before the breaker goes on, so that the board never waits powered for it.
    card1: Box = cards(page)["1. Before you switch on: the WebUI"]
    yaml_lines: list[str] = [
        item.text for item in sorted(page.within(card1), key=lambda item: -item.anchor[1]) if item.font == "Courier"
    ]
    assert yaml_lines == [
        "units:",
        '  - slug: "living-room"',
        '    name: "Living Room AC"',
        '    host: "ac-living-room.local"',
        "    port: 8081",
    ]
    yaml: Any = pytest.importorskip("yaml")
    entry: Any = yaml.safe_load("\n".join(yaml_lines))["units"][0]
    assert entry == {"slug": "living-room", "name": "Living Room AC", "host": "ac-living-room.local", "port": 8081}
    assert card_text(page, card1).startswith(
        "1. Before you switch on: the WebUI The breaker is still OFF from Step 18: set this up first, at your computer "
        "(or any time after page 4)."
    )
    card2: Box = cards(page)["2. Power on and check over Wi-Fi"]
    commands: list[str] = [
        item.text for item in sorted(page.within(card2), key=lambda item: -item.anchor[1]) if item.font == "Courier"
    ]
    assert commands == list(SPEC_COMMANDS)
    text2: str = card_text(page, card2)
    for phrase in (
        # The note on the breaker since Step 17 comes off as this step switches the breaker on.
        "The lid stays off and the case rests flat on the cardboard box: keep children and pets away. Take the note "
        "off the breaker, switch it ON and wait a minute for the Pi to start.",
        "connect nothing else to the Pi (no USB, HDMI or keyboard) and never power it from USB while its pin-4 wire is "
        "connected (rules 2 and 3, page 1).",
        "Red: the unit has power. From here until card 3 switches it off, touch the board only with the meter's "
        "probes, by their grips.",
        "4. In the WebUI, press Sync Home Config",
        # The unit is not left running when card 3 cuts the breaker (the final safety review of round 3).
        "and its POWER button switches the unit on or off. Leave it off for card 3.",
        # Health reports the handshake made at start-up; it does not make a new one (the final cold read).
        '(health reports only the result of the start-up handshake): curl "http://<pi>:8081/api/state?refresh=1"',
    ):
        assert phrase in text2, phrase
    states2: list[str] = [
        item.text
        for item in sorted(page.within(card2), key=lambda item: -item.anchor[1])
        if item.text in ("OFF", "ON", "ON, THEN OFF") and item.fill == "#ffffff"
    ]
    assert states2 == ["ON"]
    card3: Box = cards(page)["3. Two readings with the Pi running"]
    text3: str = card_text(page, card3)
    for holes, _, neighbours, band in SPEC_RUNNING:
        assert holes in text3 and neighbours in text3 and band in text3
    # Specification 2.1: the readings with the Pi running are taken with the lid off; each probe goes in while the
    # board is dead and is held still while the unit runs.
    # The final safety review of round 3: the board is checked dead before a tip goes in, the tips are held until the
    # breaker is off again, the helper does everything else while they are held, and a slip has its own rule.
    for phrase in (
        "Shut the Pi down (ssh -t pi@<pi> 'sudo poweroff', then wait 30 s) and switch the breaker OFF: the probes go "
        "in only while the board is dead.",
        "With the unit's lamps dark, rest the black tip in A6 or C6 and the red tip in A12 or B12 (table): the meter "
        "reads under 1 V. Hold both still by their grips until the breaker is off again in step 4: a slip from row 12 "
        "to row 11 puts 12 V on the running Pi and destroys it, or can short its 3.3 V.",
        "Your helper switches the breaker ON and, once Refresh Status shows the unit, runs it from the WebUI so that "
        "the vanes move. Read +12 V.",
        # The shutdown command and its wait stand once, in step 1; after the last reading the note goes back on the
        # breaker, which stays off while card 4 puts the lid on and fixes the case.
        "Your helper switches the unit off in the WebUI, then shuts the Pi down and switches the breaker OFF (step 1); "
        "once the meter reads under 1 V, lift the red tip out. Do steps 2 to 4 again with the red tip in B11 or C11 "
        "for the Pi's 5 V; then lift both tips out, and the note goes back on the breaker.",
        "If a tip leaves its hole, or you must let go: lift it clear and do not put it back until your helper has shut "
        "the Pi down and switched the breaker off; then start again at step 2. Outside a band, or a Pi that restarts: "
        "the same, then see page 22.",
    ):
        assert phrase in text3, phrase
    assert "Shut the Pi down (ssh -t pi@<pi> 'sudo poweroff', then wait 30 s), switch the breaker OFF and lift" not in (
        text3
    )
    # What card 3 needs, read just before it: the helper's part, where to stand, and why the readings are taken.
    helper: str = " ".join(page.text().split())
    assert (
        "Before card 3. Its two readings show whether the unit's supply carries the Pi: under its load the Pi's 5 V "
        "may sit a little lower than at the first power. They need a helper at the breaker and the computer: from its "
        "step 2 until the breaker is off again, the helper does the WebUI, every SSH command and the breaker, and you "
        "only hold the probes and read the meter. Stand steady at the case's height, your wrists on the box, the meter "
        "where you can read it without moving the probes." in helper
    )
    states3: list[str] = [
        item.text
        for item in sorted(page.within(card3), key=lambda item: -item.anchor[1])
        if item.text in ("OFF", "ON", "ON, THEN OFF") and item.fill == "#ffffff"
    ]
    assert states3 == ["ON, THEN OFF", "OFF", "ON", "ON, THEN OFF"]
    card4: str = card_text(page, cards(page)["4. Close the lid, fix the case, switch on"])
    assert "removable adhesive strips" in card4
    assert "over SSH, uptime -s shows" in card4
    # Then, in this order: the lid laid on and checked, then screwed on, the case fixed slot down, power on.
    in_order: list[str] = [
        "The lid goes on last: once it is on, it covers every hole the readings use. Lay it on, the face printed on "
        "the plate outside, vents over the Pi, opening over the LED (the opening at the cable's end). Look "
        "straight into the opening: you see the LED. If not, the lid is turned round or upside down. Then keep the "
        "wires clear of the rim and drive the four M2.5 x 8 mm corner screws snug.",
        "The lid from above, the right way round:",
        "Clean the spot Step 8 chose on the unit's side and stick the case's flat bottom there with its cable slot "
        "facing down, so that the cable hangs below the case",
        # The note put back after card 3 comes off as the breaker goes on, and goes back on with the breaker if the
        # first day shows a fault.
        "Take the note off the breaker and switch it ON; after a minute Refresh Status shows the unit again. Watch it "
        "a few times on the first day. If the Pi restarts by itself (over SSH, uptime -s shows a start time later than "
        'when you switched the breaker on; "uptime_seconds" also resets on agent restarts), the unit shows an error, '
        "or vanes or fan misbehave: shut down, breaker off with the note on it, wait five minutes, unplug the cable "
        "(page 19, card 2) and find out why (page 22).",
    ]
    position: int = 0
    for phrase in in_order:
        found: int = card4.find(phrase, position)
        assert found >= 0, phrase
        position = found + len(phrase)
    card4_box: Box = cards(page)["4. Close the lid, fix the case, switch on"]
    states: list[str] = [
        item.text
        for item in sorted(page.within(card4_box), key=lambda item: -item.anchor[1])
        if item.text in ("OFF", "ON", "ON, THEN OFF") and item.fill == "#ffffff"
    ]
    assert states == ["OFF", "OFF", "ON"]
    # The command to type stands whole on one line, not split after "uptime".
    assert any("uptime -s" in item.text for item in page.within(card4_box))
    later: str = " ".join(page.text().split())
    # Titled for when it applies, as it sits before card 3 in the left column (the final safety review of round 3).
    assert (
        "After installation: later readings. Any reading after the lid is on: shut the Pi down, switch the breaker "
        "off, tape the note over it, wait five minutes and take the lid off. Place the probes while the breaker is "
        "off; a helper takes the note off and switches it on while you hold them still, and shuts the Pi down and "
        "switches the breaker off again before a tip moves. Only the probes touch the board (safety rule 3). To close "
        "up: Pi shut down, breaker off, note back on it; screw the lid on (vents over the Pi, opening over the LED), "
        "then take the note off and switch the breaker on." in later
    )
    full: str = " ".join(page.text().split())
    assert "Step 19: Commission, then close the lid and fix the case" in full
    assert (
        "Installation complete: The lid is screwed on, vents over the Pi, opening over the LED; the case is stuck "
        "cleanly to the side of the indoor unit, the breaker is ON" in full
    )
    sources: str = "\n".join(path.read_text("utf-8") for path in AGENT_SOURCES)
    for field in ("connected", "link_error", "mock_mode", "room_temp", "driven"):
        assert f'"{field}"' in sources or re.search(rf"^\s+{field}: ", sources, re.MULTILINE), field


def test_page_22_troubleshooting_table_and_printable_check_log(tmp_path: Path) -> None:
    """Page 22 holds the specification's troubleshooting table (with LED_MEANING) and the 9-row printable check log.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 22, tmp_path)
    card1: Box = cards(page)["1. If something is wrong"]
    cells: list[DrawnString] = page.within(card1)
    for symptom, check in (
        ("The Pi does not start", "Lid off and probes placed as above: measure the Pi's 5 V strip"),
        ('"connected": false ("unanswered"', 'Ask again with "?refresh=1" first.'),
        ("The LED stays dark in the LED test", "The LED the wrong way round, or the wires on pins 9 and 11."),
        ("The LED does not match the unit", "The status LED shows the power state the agent last read from the unit"),
        (
            "You need to switch the breaker off",
            "If the Pi answers, shut it down first: ssh -t pi@<pi> 'sudo poweroff',",
        ),
        ("The Pi restarts by itself, or a reading", "The unit's supply may not carry this Pi"),
    ):
        (first,) = [item for item in cells if item.text == symptom]
        assert row_text(cells, first).startswith(f"{symptom} {check}"), symptom
    text1: str = card_text(page, card1)
    assert generator.LED_MEANING == SPEC_LED_MEANING and SPEC_LED_MEANING in text1
    # Specification 2.1: with the lid on, it covers every hole the readings use, so every reading starts by taking it
    # off safely.
    # The final safety review of round 3: the same way of probing as page 21, card 3, wherever a reading is taken.
    assert text1.startswith(
        "1. If something is wrong Any reading after the lid is on: shut the Pi down, switch the breaker off, tape the "
        "note over it, wait five minutes and take the lid off. Place the probes while the breaker is off; a helper "
        "takes the note off and switches it on while you hold them still, and shuts the Pi down and switches the "
        "breaker off again before a tip moves. Only the probes touch the board (safety rule 3). To close up: Pi shut "
        "down, breaker off, note back on it; screw the lid on (vents over the Pi, opening over the LED), then take the "
        "note off and switch the breaker on. Every fix: shut the Pi down if it answers (last row), switch the breaker "
        "off, tape the note over it, wait five minutes and take the lid off."
    )
    assert "With the unit idle (lid off and probes placed as above, black in A6 or C6)" in text1
    assert "breaker on, probes only" not in text1
    # The Zero W is set up with its own Imager choices, not page 4's (the final cold read of round 3).
    assert (
        "In Raspberry Pi Imager choose Device Raspberry Pi Zero and Raspberry Pi OS (other) > Raspberry Pi OS Lite "
        "(32-bit); set the rest up on the desk as page 4 describes, its header fitted as that page says and nothing "
        "on it; take the installed Pi off as safety rules 1 and 2 say." in text1
    )
    card2: Box = cards(page)["2. Printable bench and commissioning check log"]
    text2: str = card_text(page, card2)
    # Printed before the work starts, so that each gate is written down as it is passed (the final cold read).
    assert "Print this sheet before you start (page 3) and write down each gate before moving to the next page:" in (
        text2
    )
    assert "First power without Pi (9-13 V, 4.9-5.25 V, 4.5-5.5 V, < 0.5 V), then breaker OFF" in text2
    for stage in ("Step 2 (page 4)", "Step 3 (page 5)", "Step 9 (page 11)", "Step 11 (page 13)", "Step 19 (page 21)"):
        assert stage in text2, stage
    assert "continuity A11-pin 2, A5-pin 17, A10-pin 14; lid still off" in text2
    assert (
        "Lid off, running load (vanes moving): +12 V (9-13 V), Pi 5 V (4.8-5.25 V); LED 3 blinks. Then shut down, "
        "breaker OFF, lid on (vents over the Pi, opening over the LED), case fixed, breaker ON" in text2
    )
    assert "[ ] Lid on [ ] Fixed" in text2


@pytest.mark.parametrize("number", [10, 11, 12, 15, 16, 17, 18, 19, 21, 22])
def test_pages_print_no_overlap_no_retired_words_and_body_text_large_enough(tmp_path: Path, number: int) -> None:
    """No two strings overlap, every string in the content area is inside a card or note, and body text >= 7.5 pt.

    Args:
        tmp_path: Per-test temporary directory.
        number: Page number.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, number, tmp_path)
    assert overlapping_strings(page.strings) == []
    note_fills: set[str] = {fill for fill, _, _ in generator.NOTE_TONES.values()}
    boxes: list[Box] = list(cards(page).values()) + [
        rect.box for rect in page.rects if rect.rounded and rect.fill in note_fills
    ]
    assert len(cards(page)) >= 2
    for item in page.strings:
        if generator.CONTENT_BOTTOM < item.box[1] < generator.CONTENT_TOP:
            assert any(contains(box, item.box) for box in boxes), (number, item.text)
        if item.font in ("Helvetica", "Courier"):
            assert item.size >= 7.5, item.text
    assert retired_phrases(page.text()) == []
    assert re.search(r"\blong(?:er)? (?:lead|leg)\b", page.text()) is None


# Sentences that keep the reader safe, each typed as the page must print it, on the page whose step needs it. The
# review of round 3 found that a page could lose any of these and every test would still pass.
SAFETY_SENTENCES: tuple[tuple[int, str], ...] = (
    (
        8,
        "A bridge to row 11 puts 12 V on the Pi and destroys it; one to row 13, or Vin to En on top, destroys the buck "
        "and can short the unit's 12 V supply.",
    ),
    (9, "Keep joint 27 (orange A11, 5 V) small; check under a magnifier that nothing nears row 12 (+12 V)."),
    (
        12,
        "A strand to row 11 puts 12 V on the Pi. A strand to row 13 puts it on the buck's En (page 8).",
    ),
    (13, "The cable is not plugged into the indoor unit."),
    (13, "for K9 and K12 untape an end, probe, re-tape. Pin 1 purple, 4 orange, 6 black, 8 blue, 9 brown, 10 green, "),
    (13, "Cavity n holds the core of CN105 pin n: 1 red, 2 black, 3 yellow, 4 white, 5 blue."),
    (13, "If any check fails, power nothing: fix the fault and do all twelve again."),
    # JST's handling precautions allow only the mating header in the plug's contacts for a continuity check.
    (
        13,
        '"Plug contact n" means the socket contact in cavity n of the cable\'s PA plug: probe it only through the JST '
        "B05B-PASK test header.",
    ),
    (19, SPEC_BREAKER_STEP),
    (
        19,
        "Inside the unit the terminal block carries the mains (208/230 V AC) and the indoor power board a "
        "high-voltage DC fan supply (about 300 V): touch a metal part of the unit's frame first to discharge static, "
        "then handle only CN105 and the plug.",
    ),
    (19, "If the service manual gives CN105's pins, they must read 1 +12 V, 2 GND, 3 +5 V, 4 TX, 5 RX"),
    (19, "if the blue core is there, unplug and stop"),
    (19, "Put the F1 holder in the place you chose on page 10. Route the cable out"),
    (
        19,
        "Rest the case beside it, next to its chosen spot, on a cardboard box at the unit's height.",
    ),
    (
        19,
        "Touch nothing but the meter's probes, by their grips: whether CN105's ground is isolated from the mains is "
        "not documented (safety rule 3, page 1).",
    ),
    (
        19,
        "Rest each tip in an empty hole of its strip, so that the hole holds it, and lift it straight out: a tip that "
        "slips onto the next strip shorts the two strips, which can put 12 V on the buck's En or the Pi's 5 V.",
    ),
    (
        19,
        "To unplug the cable. Shut the Pi down first if it runs. Switch the breaker off, tape the note over it, check "
        "that the unit is dead and wait five minutes (card 1, step 1), then open the unit, press the plug's latch and "
        "pull the housing straight off CN105, never the cores.",
    ),
    (
        19,
        "Check before Step 18: All four DC voltage readings sat inside their pass bands, and the breaker is back OFF "
        "with the note on it before you touch any wire.",
    ),
    # The final safety review of round 3 found that a page could lose each of these and every test would still pass.
    # The note that step 1 tapes over the breaker stays on when the unit is closed: it comes off only in step 4, where
    # the helper takes the breaker over.
    (19, "(do not bundle it with them). Close the unit. Rest the case beside it, next to its chosen spot"),
    (
        19,
        "First power without the Pi, the case's lid off: the seven wires stay off the Pi header, each female end "
        "taped. Keep children and pets away while the lid is off. Touch nothing but the meter's probes",
    ),
    (
        21,
        "The lid stays off and the case rests flat on the cardboard box: keep children and pets away. Take the note "
        "off the breaker, switch it ON and wait a minute for the Pi to start.",
    ),
    (
        19,
        "A helper takes the note off and works the breaker, and the probes go in and move only while the board is "
        "dead.",
    ),
    (19, "After the last reading the breaker stays off and the note goes back on it: lift both tips out."),
    (12, "Black and red lie on the board between hole rows, clear of A12, B12, B11 and C11 (probe holes at the unit)."),
    (21, "Hold both still by their grips until the breaker is off again in step 4"),
    (
        21,
        "If a tip leaves its hole, or you must let go: lift it clear and do not put it back until your helper has shut "
        "the Pi down and switched the breaker off; then start again at step 2.",
    ),
    (22, "red tips in G3 and G4, where a slip reaches row 5 (the unit's 5 V)."),
    # The note goes back on the breaker after the first power and is still on it while the wires go onto the Pi.
    (
        20,
        "Confirm the breaker is OFF after Step 17 (page 19), with the note still on it. Never plug wires onto a live "
        "Pi or board.",
    ),
    (20, "each must beep: A11 to Pi pin 2 (both 5 V), A5 to pin 17 (both 3.3 V) and A10 to pin 14 (ground)."),
    (22, "A tip that slips to the next row can put 12 V on the Pi."),
    (22, "To solder, also unplug the cable (page 19, card 2) and do every check on page 13 again before power."),
)


@pytest.mark.parametrize(("number", "sentence"), SAFETY_SENTENCES)
def test_safety_sentences_stand_on_the_pages_that_need_them(tmp_path: Path, number: int, sentence: str) -> None:
    """Each safety sentence is printed, word for word, on the page of the step it guards.

    Args:
        tmp_path: Per-test temporary directory.
        number: Page number.
        sentence: The sentence.

    """
    text: str = " ".join(record_page(load_generator(), number, tmp_path).text().split())
    assert sentence in text


@pytest.mark.parametrize(("number", "states"), [(19, ["OFF", "OFF", "OFF", "ON, THEN OFF"]), (20, ["OFF"])])
def test_breaker_badges_give_the_breakers_state_at_each_step(tmp_path: Path, number: int, states: list[str]) -> None:
    """Pages 19 and 20 show the breaker off whenever a hand goes into the unit or onto a wire, on only to measure.

    Args:
        tmp_path: Per-test temporary directory.
        number: Page number.
        states: The badges, top to bottom.

    """
    page: CanvasRecorder = record_page(load_generator(), number, tmp_path)
    shown: list[str] = [
        item.text
        for item in sorted(page.strings, key=lambda item: -item.anchor[1])
        if item.text in ("OFF", "ON", "ON, THEN OFF") and item.fill == "#ffffff"
    ]
    assert shown == states


# What the cold reader of round 3 had to guess or could not do, now printed on the page of the step.
READER_GAPS: tuple[tuple[int, str], ...] = (
    (3, "The drawing does not show which end of the real housing is cavity 1: mark it against the 1 printed beside"),
    (
        6,
        "with supports off: the only slopes are the tie groove's 45 degree ones under the floor, and support there "
        "would block the tie.",
    ),
    (7, "about 8 mm, tinned about 8 mm, tinned"),
    # The final cold read of round 3: the text and drawing B said two things of the jumper's offcut, and row 9 was
    # called empty though J9 holds R1.
    (7, "That female end goes on the Pi; discard the rest of the jumper."),
    (9, "Lead grey (I9) along row 9 and brown (J16) along row 14, over holes that hold nothing, off column A."),
    (11, "Hold the contact by its mating box in pliers, not by the crimp, and hang a weight of 2.1 kg"),
    (
        11,
        "A contact goes in only one way round: if it will not click, pull it out, turn it over and try again; never "
        "force it.",
    ),
)


@pytest.mark.parametrize(("number", "sentence"), READER_GAPS)
def test_pages_print_what_the_cold_reader_had_to_guess(tmp_path: Path, number: int, sentence: str) -> None:
    """Each answer is printed, word for word, on the page of the step that needs it.

    Args:
        tmp_path: Per-test temporary directory.
        number: Page number.
        sentence: The sentence.

    """
    text: str = " ".join(record_page(load_generator(), number, tmp_path).text().split())
    assert sentence in text


# Round 4 (version 0.1.6 of the agent): a reading the unit does not answer is named in the state's "unanswered" list
# and on the WebUI card, and the serial speed is a setting of the agent's systemd unit, 2400 unless set to 9600.
SPEC_STATE_EXPECT: str = 'under "state", "connected": true, "room_temp" (the room in °C) and "unanswered": []'
# The speed is set in one file on the Pi that the agent's unit (`deploy/systemd/ac-rpi-agent.service`) reads at each
# start, with these commands word for word; the drop-in route is no longer described.
SPEC_SETTINGS_FILE: str = "/etc/default/ac-rpi-agent"
SPEC_SPEED_9600: str = (
    "ssh -t pi@<pi> 'echo RPI_AGENT_BAUD=9600 | sudo tee /etc/default/ac-rpi-agent && sudo systemctl restart "
    "ac-rpi-agent.service'"
)
SPEC_SPEED_2400: str = (
    "ssh -t pi@<pi> 'sudo rm /etc/default/ac-rpi-agent && sudo systemctl restart ac-rpi-agent.service'"
)
SPEC_HEALTH: str = "curl http://<pi>:8081/api/health"
SPEC_UNIT_SETTINGS_LINE: str = "EnvironmentFile=-/etc/default/ac-rpi-agent"
SPEC_SILENT_ROW_END: str = (
    "Only if those readings are right, every check on page 13 passed and it stays false: try 9600 baud, under this "
    "table."
)
# The note is described truthfully for a unit that never answered, it is not a wiring fault, the controller works
# without the reading, and the builder logs it and goes on.
# The red note's row applies only while the link is up; while it is down "unanswered" may list both readings, as
# the row for "connected": false says.
SPEC_UNANSWERED_ROW: tuple[str, str] = (
    'A red note on the card, or a name in "unanswered" while "connected" is true: the unit did not answer the room '
    "temperature or compressor status",
    "Not a wiring fault: the link is up, and the settings request, which goes over the same two wires, was answered. "
    "The card shows the last value stored, or a placeholder if the unit has never reported one. Ask again (Refresh "
    "Status, or ?refresh=1). If it stays, the unit does not answer that request; the controller works without it: "
    "commands and the LED do not use that reading. Write it in the check log below (Step 19, red note) and go on with "
    "page 21 where you were.",
)
SPEC_SILENT_SYMPTOM: str = (
    '"connected": false ("unanswered" may then list both readings; that is expected while the link is down)'
)
# The fallback Pi's row, worded so that it keeps four lines with any page number.
SPEC_FALLBACK_PI: str = (
    "A Raspberry Pi Zero W, MiniSplitPi's board on CN105, takes the same seven wires and setup script."
)
SPEC_SPEED_TITLE: str = '"connected" still false after the readings in that row: try 9600 baud.'
# The last paragraph: a unit that answers at neither speed is reported in an issue on the project's repository, the
# one case in which SwiCago's library is copied in.
SPEC_SPEED_TEXT: tuple[str, ...] = (
    "Only if every check on page 13 passed. Look again at the Pi's header first: blue on pin 8, green on pin 10 (no "
    "meter reading tells them apart). The unit may answer only at 9600 baud (the MSZ-GL is reported at 2400). On your "
    "computer, type this as one line (sudo may ask for the pi account's password):",
    "Wait about 10 s (the agent answers only once it has opened the port and tried the handshake), then:",
    'It shows "baudrate": 9600; if curl cannot connect yet, wait a few seconds and run it again. Ask again with curl '
    '"http://<pi>:8081/api/state?refresh=1". If it answers, write the speed in the check log and go on with page 21 '
    "where you were (a re-flashed or replacement Pi starts at 2400). If not, go back to 2400:",
    'If it answered at neither speed, stop there: shut the Pi down, switch the breaker off and write "neither speed" '
    "in the check log. Report it in an issue at github.com/mxlei01/ac-control: that is when the project copies "
    "SwiCago's library in, builds it and ships it with its releases. Nothing more is tried at the bench.",
)
SPEC_LOG_NOTE_ROW: tuple[str, str, str] = (
    "Step 19 (page 21)",
    "Red note on the card after Refresh Status (table above): which reading; serial speed",
    "[ ] None   Note: _________   Baud: ____",
)
AGENT_UNIT: Path = REPO_ROOT / "deploy" / "systemd" / "ac-rpi-agent.service"
# Wording retired from the guide: the drop-in route to the serial speed, a list "emptied at the start" of a refresh,
# a note that calls a placeholder the last value the unit reported, the one wording of curl's failure to connect that
# curl 8 does not print, and the second framing of the unit that answers at neither speed.
RETIRED_ROUND_4: tuple[str, ...] = (
    "systemctl edit",
    "drop-in",
    "[service]",
    "emptied at the start",
    "the last value the unit reported",
    "the last one it reported",
    'curl says "connection refused"',
    "decided to copy swicago's library in",
    "the question goes back to the",
)


def test_the_guide_models_the_unanswered_readings_and_the_serial_speed_as_the_agent_has_them() -> None:
    """The state command's expectation, the two speed commands word for word, and the agent's own names."""
    generator: ModuleType = load_generator()
    assert generator.command("state").expect == SPEC_STATE_EXPECT
    speed, back = generator.command("speed-9600"), generator.command("speed-2400")
    assert (speed.text, speed.where) == (SPEC_SPEED_9600, "on your computer")
    assert (back.text, back.where) == (SPEC_SPEED_2400, "on your computer")
    assert speed.expect == 'after about 10 s the health reply shows "baudrate": 9600'
    assert back.expect == 'after about 10 s the health reply shows "baudrate": 2400'
    assert generator.command("health").text == SPEC_HEALTH
    assert (generator.AGENT_SETTINGS_FILE, generator.AGENT_START_WAIT) == (SPEC_SETTINGS_FILE, 10.0)
    assert (
        generator.UART_SPEED_VARIABLE,
        generator.UART_DEFAULT_SPEED,
        generator.UART_OTHER_SPEED,
        generator.AGENT_SERVICE,
    ) == ("RPI_AGENT_BAUD", 2400, 9600, "ac-rpi-agent.service")
    # The drop-in route is gone from the model: no command opens an editor.
    assert [item.key for item in generator.COMMANDS if "systemctl edit" in item.text] == []
    # The footer's speed stays the one the target unit's family is reported at.
    assert generator.UART_SHORT == "2400 8E1"
    # The agent reports the speed in use and the list of readings that are not the unit's answers.
    sources: str = "\n".join(path.read_text("utf-8") for path in AGENT_SOURCES)
    assert '"baudrate": runtime.cn105.baudrate' in sources
    assert re.search(r"^    unanswered: List\[str\] = field\(", sources, re.MULTILINE)
    assert 'READING_NAMES: Dict[int, str] = {0x03: "room_temp", 0x06: "operating"}' in sources


def test_the_agents_unit_file_reads_the_settings_file_the_guide_names() -> None:
    """The unit keeps 2400, reads the optional settings file after it, and its comment gives the guide's commands."""
    unit: str = AGENT_UNIT.read_text("utf-8")
    lines: list[str] = unit.splitlines()
    assert 'Environment="RPI_AGENT_BAUD=2400"' in lines
    # Optional (the leading "-"), after the unit's own 2400, which a setting in the file overrides.
    assert lines.count(SPEC_UNIT_SETTINGS_LINE) == 1
    assert lines.index(SPEC_UNIT_SETTINGS_LINE) > lines.index('Environment="RPI_AGENT_BAUD=2400"')
    folded: str = " ".join(line.lstrip("#").strip() for line in lines if line.startswith("#"))
    assert SPEC_SPEED_9600 in folded
    assert SPEC_SPEED_2400 in folded
    assert 'Environment="RPI_AGENT_BAUD=9600"' not in unit


def test_page_21_counts_the_room_temperature_only_with_nothing_unanswered_or_a_note_logged(tmp_path: Path) -> None:
    """The state check, the WebUI check and the closing bar ask for no red note, or one logged on page 22.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 21, tmp_path)
    text2: str = card_text(page, cards(page)["2. Power on and check over Wi-Fi"])
    state: str = (
        'Under "state", "connected": true, "room_temp" (the room in °C) and "unanswered": []. If not, see page 22.'
    )
    webui: str = (
        "4. In the WebUI, press Sync Home Config (then Refresh Status if empty): the card shows the room temperature "
        "and no red note (or one logged on page 22), and its POWER button switches the unit on or off. Leave it off "
        "for card 3."
    )
    assert state in text2
    assert webui in text2
    # In the card's order: the state command, what it shows, the LED test, then the WebUI.
    assert text2.index('curl "http://<pi>:8081/api/state?refresh=1"') < text2.index(state) < text2.index(webui)
    assert text2.index("curl -fsS -X POST http://127.0.0.1:8081/api/led/test") < text2.index(webui)
    full: str = " ".join(page.text().split())
    assert (
        "the breaker is ON, the WebUI shows the room temperature with no red note on the card (or one logged on page "
        "22), and you will check the unit a few times on day one." in full
    )
    assert "the card shows room temperature" not in full
    assert "WebUI shows room temperature" not in full


def test_page_22_says_when_and_how_to_try_9600_and_what_a_red_note_means(tmp_path: Path) -> None:
    """The silent unit's row points under the table; the red note's row lets the builder log it and go on.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    rows: dict[str, str] = dict(generator.TROUBLESHOOTING)
    assert generator.SILENT_SYMPTOM == SPEC_SILENT_SYMPTOM
    silent: str = rows[SPEC_SILENT_SYMPTOM]
    assert silent.startswith('Ask again with "?refresh=1" first.')
    assert silent.endswith(SPEC_SILENT_ROW_END)
    # 9600 comes only after the wiring and the readings that prove it.
    assert silent.index("J3 and H4 about 5 V") < silent.index("Only if those readings are right")
    symptom, check = SPEC_UNANSWERED_ROW
    assert rows[symptom] == check
    order: list[str] = [row_symptom for row_symptom, _ in generator.TROUBLESHOOTING]
    assert order.index(SPEC_SILENT_SYMPTOM) + 1 == order.index(symptom)
    page: CanvasRecorder = record_page(generator, 22, tmp_path)
    card1: Box = cards(page)["1. If something is wrong"]
    text1: str = card_text(page, card1)
    assert SPEC_SILENT_ROW_END in text1
    assert check in text1
    # Each symptom is printed whole in its cell: the red note's row only with the link up.
    assert f"{SPEC_SILENT_SYMPTOM} Ask again with" in text1
    assert f"{symptom} Not a wiring fault" in text1
    assert SPEC_FALLBACK_PI in text1
    assert text1.index(SPEC_SILENT_ROW_END) < text1.index(check)
    # The check log has a place for the note, after Step 18 and before the readings with the Pi running.
    log_rows: list[tuple[str, ...]] = [tuple(str(cell) for cell in row) for row in generator._page22_log_rows()]
    assert log_rows.count(SPEC_LOG_NOTE_ROW) == 1
    note_row: int = log_rows.index(SPEC_LOG_NOTE_ROW)
    assert log_rows[note_row - 1][0] == "Step 18 (page 20)"
    assert log_rows[note_row + 1][1].startswith("Lid off, running load (vanes moving)")
    text2: str = card_text(page, cards(page)["2. Printable bench and commissioning check log"])
    assert " ".join(" ".join(SPEC_LOG_NOTE_ROW).split()) in text2


def test_page_22_prints_the_speed_commands_as_command_lines_word_for_word(tmp_path: Path) -> None:
    """Under the table, the speed steps in order, each command in Courier at the body size, as page 21 prints them.

    The command that sets 9600 is wider than the page at that size, so it is printed over two lines in one band,
    broken after its `&&`; joined with a space, the two lines give it word for word.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 22, tmp_path)
    card1: Box = cards(page)["1. If something is wrong"]
    inside: list[DrawnString] = sorted(page.within(card1), key=lambda item: -item.anchor[1])
    code: list[DrawnString] = [item for item in inside if item.font == "Courier"]
    assert [item.text for item in code] == [
        "ssh -t pi@<pi> 'echo RPI_AGENT_BAUD=9600 | sudo tee /etc/default/ac-rpi-agent &&",
        "  sudo systemctl restart ac-rpi-agent.service'",
        SPEC_HEALTH,
        SPEC_SPEED_2400,
    ]
    assert " ".join(item.text.strip() for item in code[:2]) == SPEC_SPEED_9600
    # The same size as page 21's commands, and as the body text.
    assert {item.size for item in code} == {generator.BODY_SIZE}
    assert generator.command_lines(SPEC_SPEED_9600, 10_000.0) == (SPEC_SPEED_9600,)
    # Under the table: the lead-in in bold, then the text and commands in the order they are done.
    table_bottom: float = min(
        item.anchor[1] for item in inside if item.text.startswith("as MiniSplitPi's had; a power cut")
    )
    (title,) = [item for item in inside if item.text == SPEC_SPEED_TITLE]
    assert title.font == "Helvetica-Bold" and title.anchor[1] < table_bottom
    text1: str = card_text(page, card1)
    position: int = text1.index(SPEC_SPEED_TITLE)
    for part in (
        SPEC_SPEED_TEXT[0],
        SPEC_SPEED_9600.split(" && ", maxsplit=1)[0],
        SPEC_SPEED_TEXT[1],
        SPEC_HEALTH,
        SPEC_SPEED_TEXT[2],
        SPEC_SPEED_2400,
        SPEC_SPEED_TEXT[3],
    ):
        found: int = text1.find(part, position)
        assert found > position, part
        position = found
    # The drop-in route is not described, and no line of the page is wider than its card.
    assert all(contains(card1, item.box) for item in inside)


def test_no_page_keeps_the_wording_round_4_retired(tmp_path: Path) -> None:
    """No page of the guide speaks of the drop-in, a list emptied at each refresh, or the old note's claim.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    for number in range(1, len(generator.PAGES) + 1):
        text: str = " ".join(record_page(generator, number, tmp_path).text().split()).lower()
        assert [phrase for phrase in RETIRED_ROUND_4 if phrase in text] == [], number
