"""Check that the Markdown documents and the bill of materials print what the guide's data model holds.

The guide, the wiring reference, the README, the Pi setup guide and the bill of materials each print some of the same
facts: the meter checks, the six safety rules, what the status LED shows, the calculated power draw, and (round 3)
the closed lid that goes on last, the LED sitting low under its opening and the pages' titles. The guide's own tests
pin its model to the specification; these tests require the other documents to print the model's words, so that a
change made in one place fails here until every document follows it.

Round 4 adds what the documents say about the Pi agent's signalling in version 0.1.6: the serial speed and how to
set it, the readings a refresh names as unanswered, the HTTP code of each command's outcome, and the comparison with
SwiCago/HeatPump's library. Those statements are held to typed literals and to the agent's own code.

"""

from __future__ import annotations

import csv
import dataclasses
import re
import sys
import tomllib
from http import HTTPStatus
from fnmatch import fnmatchcase
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from ac_control.rpi_agent import cn105, server

from tests.guide_support import (
    GENERATOR,
    REPO_ROOT,
    load_generator,
    record_document,
    record_page,
    retired_phrases,
    tall_led_phrases,
)
from tests.test_licence import readme_section, repository_files, text_files
from tests.test_sources import SERVICE_MANUAL, WIRELESS_INTERFACE_NO_SELF_INSTALL, WIRELESS_INTERFACE_NOT_RESPONSIBLE

WIRING: Path = REPO_ROOT / "docs" / "hardware" / "cn105-wiring.md"
SETUP: Path = REPO_ROOT / "docs" / "hardware" / "rpi-zero-setup-guide.md"
README: Path = REPO_ROOT / "README.md"
DOCS_README: Path = REPO_ROOT / "docs" / "README.md"
BOM_CSV: Path = REPO_ROOT / "docs" / "bom" / "bill-of-materials.csv"
DEPLOY_README: Path = REPO_ROOT / "deploy" / "README.md"
EXAMPLE_README: Path = REPO_ROOT / "examples" / "ac-control-home" / "README.md"
CASE_README: Path = REPO_ROOT / "enclosure" / "README.md"
# The Markdown documents these tests hold to the guide. The case's README (enclosure/README.md) is the case's own page;
# it speaks of the Blender program's window, so it is left out of the vocabulary check.
DOCUMENTS: tuple[Path, ...] = (README, DOCS_README, WIRING, SETUP, DEPLOY_README, EXAMPLE_README)
# A link to a page of the guide whose label names it ("Guide, page 20: plug the wires onto the Pi and check three
# pins", "Step 18: ...", "Step 18 — ..."), and prose that names a page after its number ("guide page 5, check the bare
# board" or "guide page 13 (meter checks before any power)").
GUIDE_LINK: re.Pattern[str] = re.compile(
    r"\[\**([^\]]*?)\**\]\([^)\s]*ac-control-soldering-and-setup-guide\.pdf#page=(\d+)\)"
)
GUIDE_PROSE: re.Pattern[str] = re.compile(r"guide page (\d+)(?:, | \()([a-z][^).;]*)", re.IGNORECASE)
# Round 3, specification 2.1 as corrected after the safety review: one 8 mm opening in a closed lid, the LED's rim
# 2 mm above the board as before the round, its tip about 12.1 mm under the lid, its 24 degree beam about 3.1 mm from
# the middle at the lid's outer face, and the LED seen by looking straight into the opening, within about 15 degrees.
SPEC_LED_OPENING: float = 8.0
SPEC_LED_RIM_ABOVE_BOARD: float = 2.0
SPEC_LED_VIEWING_ANGLE: float = 24.0
# The figures worked out from the case (enclosure/README.md): 35.6 - (12.6 + 2 + 8.89) = 12.11 mm under the lid,
# atan(4.0 / 14.51) = 15.4 degrees to the opening's far edge, 14.51 x tan(12 degrees) = 3.08 mm of beam.
CASE_LED_TIP_GAP: float = 12.11
CASE_LED_VIEW_ANGLE: float = 15.4
CASE_LED_BEAM_RADIUS: float = 3.08
# The two pages round 3 renamed, as the guide worker's report gives their titles.
RENAMED_PAGES: dict[int, str] = {
    20: "Step 18: Plug the wires onto the Pi and check three pins",
    21: "Step 19: Commission, then close the lid and fix the case",
}


@pytest.fixture(scope="module")
def guide() -> ModuleType:
    """Load the guide generator once for this module.

    Returns:
        The loaded generator.

    """
    return load_generator()


def _plain(text: str) -> str:
    """Write Markdown text the way the guide's model writes it: no backticks, `kOhm` for kΩ and `-` for an en dash.

    Args:
        text: Markdown text.

    Returns:
        The text in the model's spelling.

    """
    return text.replace("`", "").replace("kΩ", "kOhm").replace("–", "-")


def _section(text: str, heading: str, end: str) -> str:
    """Cut the part of a document from a heading line to the next line that starts with a marker.

    Args:
        text: The document.
        heading: The line that starts the part.
        end: The start of the line after the part.

    Returns:
        The lines in between.

    """
    lines: list[str] = text.splitlines()
    start: int = lines.index(heading) + 1
    stop: int = next(index for index in range(start, len(lines)) if lines[index].startswith(end))
    return "\n".join(lines[start:stop])


def test_wiring_reference_prints_the_guides_meter_checks(guide: ModuleType) -> None:
    """The wiring reference's table has each of the guide's checks, in order, with the same words in every column.

    Args:
        guide: The guide generator.

    """
    text: str = WIRING.read_text("utf-8")
    rows: list[tuple[str, ...]] = [
        tuple(_plain(cell.strip()) for cell in line.strip("|").split("|"))
        for line in text.splitlines()
        if re.match(r"\| K\d+ \|", line)
    ]
    assert rows == [(check.key, check.check, check.expect, check.catches) for check in guide.METER_CHECKS]
    worked_out: list[str] = [check.key for check in guide.METER_CHECKS if check.worked_out]
    assert (
        f"The readings in {', '.join(worked_out[:-1])} and {worked_out[-1]} are worked out from the module "
        "schematics, not measured." in text
    )


def test_documents_count_the_guides_meter_checks(guide: ModuleType) -> None:
    """Every document that counts the meter checks gives the guide's number and its last key.

    Args:
        guide: The guide generator.

    """
    count: int = len(guide.METER_CHECKS)
    span: str = f"K1 to {guide.METER_CHECKS[-1].key}"
    word: str = guide.number_word(count)
    wiring: str = WIRING.read_text("utf-8")
    assert f"{word.capitalize()} checks, {span}," in wiring
    assert f"The {word} meter checks, {span}," in wiring
    assert f"The {word} checks, {span}," in DOCS_README.read_text("utf-8")
    # The README names the page by its full title, as the guide prints it.
    assert f"Do all {word} checks of [Step 11: Meter checks before any power]" in README.read_text("utf-8")
    for path in (WIRING, DOCS_README, README, SETUP):
        assert (
            re.search(
                r"\b(eleven|thirteen) (meter )?checks\b|\bK1 to K(?!" + str(count) + r"\b)\d+", path.read_text("utf-8")
            )
            is None
        ), path.name


@pytest.mark.parametrize(
    ("path", "pattern"),
    [(WIRING, r"^(\d)\. (.+)$"), (README, r"^> (\d)\. (.+)$")],
    ids=["cn105-wiring.md", "README.md"],
)
def test_documents_print_the_guides_six_safety_rules_word_for_word(guide: ModuleType, path: Path, pattern: str) -> None:
    """The wiring reference and the README's caution box print the guide's rules, in order, word for word.

    Args:
        guide: The guide generator.
        path: The document.
        pattern: How the document numbers a rule.

    """
    text: str = path.read_text("utf-8")
    part: str = _section(text, "## Safety rules", "Where the rules come from") if path == WIRING else text
    rules: list[tuple[str, str]] = re.findall(pattern, part, re.MULTILINE)
    if path == README:
        rules = rules[: len(guide.SAFETY_RULES)]
    assert rules == [(str(number), rule) for number, rule in enumerate(guide.SAFETY_RULES, 1)]


def test_documents_say_what_the_led_shows_in_the_guides_words(guide: ModuleType) -> None:
    """The wiring reference, the setup guide and the LED's line of the bill of materials print the guide's sentences.

    Args:
        guide: The guide generator.

    """
    meaning: str = guide.LED_MEANING
    shows: str = meaning.removeprefix("The status LED ")
    assert shows != meaning
    assert shows in WIRING.read_text("utf-8")
    assert f"the status LED {shows}" in SETUP.read_text("utf-8")
    with BOM_CSV.open(encoding="utf-8-sig", newline="") as handle:
        led: list[dict[str, str]] = [row for row in csv.DictReader(handle) if row["Item"].startswith("LED")]
    assert len(led) == 1
    assert meaning in led[0]["Purpose"]
    assert "shows the power state the agent last read from the unit" in README.read_text("utf-8")


def test_documents_give_the_guides_calculated_power_draw(guide: ModuleType) -> None:
    """The README, the wiring reference and the setup guide give the guide's calculated draw and its Wi-Fi caveat.

    Args:
        guide: The guide generator.

    """
    (calculated,) = [claim.text for claim in guide.PROOF if claim.status == "Calculated, not measured"]
    draw, bursts = calculated.split(". ", 1)
    figures: str = draw.split(" draw ", 1)[1]
    assert figures.startswith("about 0.8 W idle")
    for path in (README, WIRING, SETUP):
        text: str = path.read_text("utf-8")
        assert figures in text, path.name
        assert bursts.rstrip(".") in text, path.name
    (target,) = [claim.text for claim in guide.PROOF if "the target unit" in claim.text]
    first: str = target.split(". ", 1)[0]
    for path in (README, WIRING):
        assert first.removeprefix("Nobody").lower() in path.read_text("utf-8").replace("`", "").lower(), path.name


def test_a_shutdown_sent_over_ssh_gets_a_terminal_for_sudos_password(guide: ModuleType) -> None:
    """Every `ssh ... 'sudo ...'` the documents print has `-t`, as the guide's shutdown command does.

    Imager's user keeps its password for sudo, so without a terminal the command fails with "a terminal is required
    to read the password" and the reader goes on to cut the power of a Pi that was never shut down.

    Args:
        guide: The guide generator.

    """
    assert guide.command("shutdown").text.startswith("ssh -t ")
    for path in (WIRING, SETUP, README, DOCS_README, REPO_ROOT / "enclosure" / "README.md"):
        text: str = path.read_text("utf-8")
        assert re.findall(r"ssh (?!-t )[^`\n]*'sudo ", text) == [], path.name


def _where(path: Path) -> str:
    """Name a document by its path in the repository, so that the two README.md files are told apart.

    Args:
        path: The document.

    Returns:
        Such as `docs/README.md`.

    """
    return str(path.relative_to(REPO_ROOT))


def _short_title(title: str) -> str:
    """Drop a step page's "Step N: " from its title.

    Args:
        title: A page's title.

    Returns:
        The title as a sentence names the page, such as `Plug the wires onto the Pi and check three pins`.

    """
    return re.sub(r"^Step \d+: ", "", title)


def _page_names(text: str) -> list[tuple[int, str]]:
    """Find every place a document names a page of the guide in words: link labels and prose after a page number.

    Args:
        text: The document.

    Returns:
        `(page, words)` for each, the words being what follows the label's colon or dash, or the page number in prose.

    """
    found: list[tuple[int, str]] = []
    for match in GUIDE_LINK.finditer(text):
        label: str = match.group(1)
        parts: list[str] = re.split(r":| —", label, maxsplit=1)
        if len(parts) == 2:
            found.append((int(match.group(2)), parts[1].strip()))
    found += [(int(match.group(1)), match.group(2).strip()) for match in GUIDE_PROSE.finditer(text)]
    return found


def test_documents_name_each_guide_page_by_its_title(guide: ModuleType) -> None:
    """Every link label or prose phrase that names a guide page gives its title, whole or cut short at its end.

    Args:
        guide: The guide generator.

    """
    titles: dict[int, str] = {page.number: page.title for page in guide.GUIDE_PAGES}
    assert {number: titles[number] for number in RENAMED_PAGES} == RENAMED_PAGES
    named: int = 0
    # The case's README names guide pages too; only its "Blender window" keeps it out of the vocabulary check.
    for path in (*DOCUMENTS, CASE_README):
        for page, words in _page_names(path.read_text("utf-8")):
            title: str = _short_title(titles[page]).lower()
            assert title.startswith(words.lower()) or words.lower().startswith(title), (_where(path), page, words)
            # The renamed pages go by their whole new titles (the final safety review of round 3 found page 20
            # named by the first half of its title).
            if page in RENAMED_PAGES:
                assert words.lower() == title, (_where(path), page, words)
            named += 1
    assert named >= 60, named
    # The renamed pages are linked by their new titles in the README's order of work.
    readme: str = README.read_text("utf-8")
    for number, title in RENAMED_PAGES.items():
        assert f"[{title}](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page={number})" in readme


def test_documents_print_the_guides_lid_sentences(guide: ModuleType) -> None:
    """The lid goes on last, which way round it goes and how a later reading takes it off, in the guide's own words.

    Args:
        guide: The guide generator.

    """
    for path in (README, WIRING, SETUP):
        assert guide.LID_LAST in path.read_text("utf-8"), _where(path)
    for path in (WIRING, SETUP):
        assert guide.LID_REOPEN in path.read_text("utf-8"), _where(path)
    for path in (README, DOCS_README, WIRING, SETUP):
        assert guide.LID_WAY_ROUND in path.read_text("utf-8"), _where(path)
    # Nothing speaks of a window in the lid or of probing through it.
    for path in DOCUMENTS:
        assert retired_phrases(path.read_text("utf-8")) == [], _where(path)


@pytest.mark.parametrize(
    ("path", "heading", "end"),
    [
        (WIRING, "### The wires onto the Pi, then power with it", "Guide pages 19, 20, 21 and 22"),
        (SETUP, "## 5. Commissioning at the indoor unit", "From then on the status LED"),
    ],
    ids=["cn105-wiring.md", "rpi-zero-setup-guide.md"],
)
def test_written_guides_close_the_lid_after_the_readings_and_before_fixing_the_case(
    guide: ModuleType, path: Path, heading: str, end: str
) -> None:
    """The readings with the Pi running are taken with the lid off; then shut down, lid on, case fixed, breaker on.

    Args:
        guide: The guide generator.
        path: The written guide.
        heading: The heading of its part on commissioning.
        end: The start of the line after that part.

    """
    order: list[str] = list(guide.INSTALL_STEPS)
    assert order.index("commission") < order.index("close-lid") < order.index("mount")
    part: str = _section(path.read_text("utf-8"), heading, end)
    readings: str = next(line for line in part.splitlines() if "measure once more" in line)
    assert "the lid still off" in readings
    position: int = 0
    for marker in (
        "measure once more",
        "'sudo poweroff'",
        guide.LID_LAST,
        "removable adhesive strips",
        # The note on the breaker since the readings comes off as the breaker goes on, once the case is fixed.
        "Take the note off the breaker and switch it on",
    ):
        found: int = part.find(marker, position)
        assert found > position, (marker, _where(path))
        position = found


def test_documents_give_the_leds_height_and_the_lids_opening(guide: ModuleType, tmp_path: Path) -> None:
    """The LED's height, its tip under the lid, how it is seen and the lid's one opening, in the guide's numbers.

    Args:
        guide: The guide generator.
        tmp_path: Per-test temporary directory, for drawing the guide's page on where the case goes.

    """
    assert (guide.LED_RIM_ABOVE_BOARD, guide.CASE.led_opening, guide.LED_PART.viewing_angle) == (
        SPEC_LED_RIM_ABOVE_BOARD,
        SPEC_LED_OPENING,
        SPEC_LED_VIEWING_ANGLE,
    )
    assert (round(guide.led_tip_gap(), 2), round(guide.led_view_angle(), 1)) == (CASE_LED_TIP_GAP, CASE_LED_VIEW_ANGLE)
    assert round(guide.led_beam_radius(), 2) == CASE_LED_BEAM_RADIUS
    wiring: str = WIRING.read_text("utf-8")
    # The soldering order ends the LED's step as the guide does: 2 mm under its rim, and nothing after it.
    (led,) = [step for step in guide.SOLDER_STEPS if step.title == "LED"]
    leave: str = f"Leave {guide.LED_RIM_ABOVE_BOARD:g} mm under its rim."
    assert led.text.endswith(leave), led.text
    order: list[str] = _section(wiring, "### Soldering order", "6. ").splitlines()
    (step,) = [line for line in order if line.startswith("5. ")]
    assert step.endswith(leave), step
    # Heights above the board: the LED's tip at the rim's height plus the MV5754A's 8.89 mm, the lid's underside at
    # the base's height less the board's top.
    tip: float = guide.LED_RIM_ABOVE_BOARD + guide.LED_PART.height
    lid: float = guide.CASE.tray_height - guide.board_top()
    assert (round(tip, 2), round(lid, 2)) == (10.89, 23.0)
    assert (
        f"LED at most {tip:.1f} mm (its rim {guide.LED_RIM_ABOVE_BOARD:g} mm up); the lid's underside is {lid:.1f} mm "
        "above the board, so the LED's tip is about " in wiring
    )
    assert f"about {guide.led_tip_gap():.1f} mm under it, and the lid's {guide.CASE.led_opening:g} mm opening" in wiring
    assert f"so the tip is at most {tip:.2f} mm above the board, {guide.led_tip_gap():.2f} mm under the lid." in wiring
    assert f"the opening's far edge is {guide.led_view_angle():.1f}° off the lid's normal" in wiring
    assert (
        f"so the LED is seen if you {guide.LED_LOOK}, within about {guide.led_view_angle():.0f}° of straight on, and "
        "not from the side." in wiring
    )
    # The viewing angle bounds the brightest part of a diffused LED's light, not all of it (the final reviews of
    # round 3): no document says that all of the beam passes through the opening.
    assert (
        f"DigiKey gives its viewing angle as {guide.LED_PART.viewing_angle:g}°, the cone inside which it is at least "
        f"half as bright as straight on, and from the tip that cone is about {guide.led_beam_radius():.1f} mm in "
        f"radius at the lid's outer face, inside the opening's {guide.CASE.led_opening / 2:.1f} mm, so the brightest "
        "part of the beam passes through the opening" in wiring
    )
    for path in (*DOCUMENTS, CASE_README):
        assert "all of it passes through" not in path.read_text("utf-8"), _where(path)
    for path in (README, DOCS_README):
        text: str = path.read_text("utf-8")
        assert f"its rim {guide.LED_RIM_ABOVE_BOARD:g} mm above the board, straight under the lid's opening" in text, (
            _where(path)
        )
    # How the LED is seen, in the guide's words, wherever a document lays the lid on or says what the LED shows.
    look: str = f"{guide.LED_LOOK[0].upper()}{guide.LED_LOOK[1:]}: you see the LED"
    for path in (WIRING, SETUP):
        assert look in path.read_text("utf-8"), _where(path)
    assert (
        f"It is seen if you look straight into the lid's {guide.CASE.led_opening:g} mm opening, within about "
        f"{guide.led_view_angle():.0f}° of straight on." in SETUP.read_text("utf-8")
    )
    assert "laying the lid on and looking straight into its opening for the LED" in DOCS_README.read_text("utf-8")
    for path in (*DOCUMENTS, CASE_README):
        text = " ".join(path.read_text("utf-8").split())
        assert re.search(r"\bLook in\b|look in to see|looking in for", text) is None, _where(path)
        assert tall_led_phrases(text) == [], _where(path)
    # Where the case goes: the guide's reason, that the closed lid is why the case may go outside, word for word. It
    # keeps an adult's fingers off the powered board, no more: a small child's finger passes the 8 mm opening. The
    # cable slot stays open above the cable, so it is one of the openings named. Wherever the reason stands, the
    # documents add what the openings still let in and why it matters: CN105's isolation from the mains is not
    # documented. The guide's page says "them" where the documents say "those openings".
    reason: str = (
        "The closed lid is why the case may go outside: once it is on, no adult's finger can reach the powered board "
        "and nothing can drop onto it, and the only openings left are the 8 mm one over the LED, the vents over the Pi "
        "and the 5.4 mm cable slot above the cable."
    )
    push: str = (
        "Push nothing through those openings and keep the case out of children's reach: whether CN105 is isolated "
        "from the mains is not documented (safety rule 3)."
    )
    push_on_the_page: str = (
        "Push nothing through them and keep the case out of children's reach: whether CN105 is isolated from the "
        "mains is not documented (safety rule 3)."
    )
    assert f"{reason} {push_on_the_page}" in record_page(guide, guide.page_number("cable-measure"), tmp_path).text()
    assert f"{reason} {push}" in wiring
    assert (
        "(the closed lid is why the case may go outside: once it is on, no adult's finger can reach the powered board "
        "and nothing can drop onto it; the only openings left are the 8 mm one over the LED, the vents over the Pi and "
        "the 5.4 mm cable slot above the cable, which faces down)" in wiring
    )
    assert (
        "The case's closed lid is why the case may go outside: once it is on, no adult's finger can reach the powered "
        "board and nothing can drop onto it, and the only openings left are the 8 mm one over the LED, the vents over "
        f"the Pi and the 5.4 mm cable slot above the cable. {push}" in README.read_text("utf-8")
    )
    case: str = CASE_README.read_text("utf-8")
    assert (
        "The closed lid is why the case may go in this place: once it is on, no adult's finger can reach the powered "
        "board and nothing can drop onto it, and the only openings left are the 8 mm one over the LED, the vents over "
        f"the Pi and the 5.4 mm cable slot above the cable. {push}" in case
    )
    assert (
        "Once it is on, no adult's finger can reach the powered board: besides the two 3.6 × 2.8 mm slots in the "
        "floor, which are for the cable tie and face the indoor unit, the only openings left are the 8 mm one over "
        "the LED, the vents over the Pi and the 5.4 mm cable slot above the cable, all narrower than an adult's "
        "fingertip; a small child's finger can pass the 8 mm opening, so keep the case out of children's reach." in case
    )
    assert "Its one opening is 8.0 mm across (narrower than an adult's fingertip), centred" in case
    # The case generator's docstring and the comment on the opening say the same.
    generator: str = (REPO_ROOT / "enclosure" / "generate_case.py").read_text("utf-8")
    assert "the status LED, so no adult's finger can reach the powered board once the lid is on." in generator
    assert "# The lid's one opening over the LED: 8.0 mm across, narrower than an adult's fingertip." in generator


def test_readme_says_the_case_is_checked_for_the_h2c_and_not_printed() -> None:
    """The README states the H2C check, points at the case's figures, and says that nothing has been printed."""
    text: str = README.read_text("utf-8")
    (claim,) = [line for line in text.splitlines() if line.startswith("- **Checked, not printed**")]
    assert "Bambu Lab H2C" in claim
    assert "without supports" in claim
    assert "](enclosure/README.md#printing-on-a-bambu-lab-h2c)" in claim
    assert claim.endswith("nothing has been printed yet.")
    assert "## Printing on a Bambu Lab H2C" in CASE_README.read_text("utf-8")


def test_documents_describe_the_signal_library_port_and_the_oracle() -> None:
    """The README and the docs index describe `src/ac_control/mitsi/` and no longer call the saved code unused."""
    for path in (README, DOCS_README):
        text: str = path.read_text("utf-8")
        assert "`src/ac_control/mitsi/`" in text, _where(path)
        assert "The Pi agent does not use it" in text, _where(path)
        assert "as an oracle" in text, _where(path)
        assert re.search(r"nothing in this project imports|reference only\)|imports, lints, tests", text) is None
    readme: str = README.read_text("utf-8")
    assert "│   ├── mitsi/" in readme


# Safety sentences of the written guides, typed as each document must print them. The review of round 3 found that
# the lid's order, the breaker's state or a stop could be turned round in a document and every test would still pass.
DOCUMENT_SAFETY_SENTENCES: tuple[tuple[Path, str], ...] = (
    # The note on the breaker comes off only when the helper takes the breaker over for the readings.
    (WIRING, "each female end taped, and the case's lid is off. A helper takes the note off and works the breaker."),
    (WIRING, "never probe inside the unit while it is powered."),
    # The unit is open for the F1 holder's place in Step 8 only, so Step 15 compares and Step 17 puts it there.
    (
        WIRING,
        "Check the empty insulated holder and its joints against the space noted in Step 8, stop if they do not fit, "
        "then fit it in the red wire close to pin 1.",
    ),
    (WIRING, "put the F1 holder in the place chosen in Step 8, close the unit, rest the open case beside it"),
    (
        WIRING,
        "if the blue core is there, the contacts are numbered from the wrong end: unplug and stop, as a reversed plug "
        "passes every meter check. To unplug, with the breaker off, the note on it and the unit dead for five minutes, "
        "press the plug's latch and pull the housing straight off CN105, never the cores.",
    ),
    (
        WIRING,
        "measure once more, the probes placed only while the board is dead: shut the Pi down (`ssh -t pi@<pi> 'sudo "
        "poweroff'`, then wait 30 s) and switch the breaker off;",
    ),
    (
        WIRING,
        "A tip that slips from row 12 to row 11 puts 12 V on the running Pi and destroys it, and a slip can also short "
        "its 3.3 V.",
    ),
    (
        WIRING,
        "With the breaker off, lay it on, the face printed on the plate outside, vents over the Pi, opening over the "
        "LED: the opening is at the cable's end. Look straight into the opening: you see the LED. If not, the lid is "
        "turned round or upside down. Then keep the wires clear of the rim and drive the four `M2.5 × 8 mm` corner "
        "screws snug.",
    ),
    (
        WIRING,
        "fix the case's flat bottom there with its cable slot facing down, so that the cable hangs below the case",
    ),
    (WIRING, "Before the breaker goes on again, with it still off, set up the WebUI host"),
    # The final safety review of round 3: one way to probe a powered board, the helper's part while the tips are held,
    # what to do on a slip, and every breaker state of the written walk-through, each found unpinned by a mutation.
    (
        WIRING,
        "The probes go in and move only while the board is dead: place them with the breaker off, have a helper "
        "switch it on, read, have the helper switch it off again (shutting the Pi down first if it runs), and move a "
        "tip only once the meter reads under 1 V.",
    ),
    (
        WIRING,
        "Touch nothing but the meter's probes, by their grips: whether CN105's ground is isolated from the mains is "
        "not documented (rule 3).",
    ),
    (
        WIRING,
        "for each strip, rest the tips with the breaker off, the helper switches it on, you read, the helper switches "
        "it off, and you move the red tip only once the meter reads under 1 V:",
    ),
    # The note goes back on the breaker after the first power, is still on it while the wires go onto the Pi, and
    # comes off as the breaker is switched on with the Pi.
    (WIRING, "If all four pass, the breaker stays off for the next steps, with the note back on it."),
    (
        WIRING,
        "If any reading is outside its band, switch the breaker off, put the note back on it and find out why before "
        "going on.",
    ),
    (
        WIRING,
        "1. With the breaker off and the note still on it, untape the seven wires and push them onto the Pi header",
    ),
    (WIRING, "4. Take the note off the breaker and switch it on. The Pi starts in about a minute."),
    (WIRING, "2. Breaker still off and the case's lid still off, three continuity checks"),
    (
        WIRING,
        "hold both still by their grips until the breaker is off again; a helper switches the breaker on and, once "
        "Refresh Status shows the unit, runs it from the WebUI so that the vanes move;",
    ),
    (
        WIRING,
        "the helper switches the unit off in the WebUI, shuts the Pi down (`ssh -t pi@<pi> 'sudo poweroff'`, then "
        "waits 30 s) and switches the breaker off, and once the meter reads under 1 V you lift the red tip out.",
    ),
    # After the readings with the Pi running the note goes back on the breaker, stays on while the lid goes on and the
    # case is fixed, and comes off as the breaker is switched on; it goes on again if the unit has to be unplugged.
    (
        WIRING,
        "Do the same with the red tip in B11 or C11 for the Pi's 5 V (4.8 to 5.25 V), then lift both tips out with "
        "the breaker off, and the note goes back on it.",
    ),
    (WIRING, "9. Take the note off the breaker and switch it on; after about a minute, Refresh Status in the WebUI"),
    (
        WIRING,
        "shut the Pi down if it answers (`ssh -t pi@<pi> 'sudo poweroff'`, then wait 30 s), breaker off with the note "
        "on it, wait five minutes, unplug the cable (press the latch and pull the housing, never the cores)",
    ),
    (
        WIRING,
        "If a tip leaves its hole, or you must let go: lift it clear and do not put it back until your helper has "
        "shut the Pi down and switched the breaker off; then start that reading again.",
    ),
    (WIRING, "8. Breaker still off, clean the spot on the side of the unit"),
    # The unit is made dead as its service manual has it: the remote first and the vane seen closed, then the breaker,
    # with a note taped over it. The manual says nothing of a note: it is this design's own addition, and the note on
    # rule 1 says so. A board that prints no 1 beside CN105 stops the build: a reversed plug passes every meter check.
    # The plug is probed through the test header and nothing else.
    (
        WIRING,
        "The service manual has the unit switched off with its remote first, and the breaker turned off once the "
        "horizontal vane has closed. The note taped over the breaker is this design's own addition: it keeps anyone "
        "else from switching the breaker back on while you work, and it stays there whenever the breaker is off and "
        "nobody stands at it.",
    ),
    # The walk-through's steps 8 and 13 make the unit dead as guide pages 10 and 15 do, and step 8 and the crimping
    # steps stop where no 1 is printed beside CN105, as guide page 10 does.
    (
        WIRING,
        "Switch the unit off with its remote and wait until its vane has closed, switch the breaker OFF, tape a note "
        "over it and wait 5 minutes, open the unit per its service manual, find the `1` and `5` printed beside CN105 "
        "(if no `1` is printed there, stop), check any pinout it gives against `1 +12 V, 2 GND, 3 +5 V, 4 TX, 5 RX`, "
        "paint-dot Cavity 1 on the empty `PAP-05V-S` housing over the printed `1`, measure the cable run",
    ),
    (
        WIRING,
        "(page 19): unit off with its remote and vane closed, breaker OFF with a note taped over it + 5 min wait, plug "
        "into CN105 (`red` on `1`;",
    ),
    # The note comes off the breaker only where a step switches the breaker on, as on guide pages 10, 15, 16 and 17:
    # at the end of the walk-through's step 8; in its step 17 and in the first power, when the helper takes the
    # breaker over, and back on after the last reading; still on in its step 18; off in its step 19.
    (
        WIRING,
        "close the unit, cut the cable `run + 150 mm` (plus a 150 mm practice scrap), take the note off the breaker "
        "and switch the breaker back ON.",
    ),
    (
        WIRING,
        "close the unit, rest the open case beside it on a cardboard box at the unit's height, and measure the four DC "
        "rails in empty probe holes without the Pi: a helper takes the note off and works the breaker; for each, rest "
        "the tips with the breaker OFF, the helper switches it ON, read, the helper switches it OFF, and the red tip "
        "moves only once the meter reads under 1 V. The breaker stays OFF after the last, with the note back on it.",
    ),
    (
        WIRING,
        "(page 20): with the breaker OFF and the note still on it, push the seven female wires onto the Pi header",
    ),
    (WIRING, "Then, with the lid still off, take the note off the breaker, switch it ON, run `/api/health`"),
    (
        WIRING,
        "have the helper switch the unit off, shut the Pi down and switch the breaker OFF again before you lift the "
        "tips out; after the second reading the note goes back on the breaker. Then lay the lid on",
    ),
    (
        WIRING,
        "stick the case to the side of the unit with its cable slot facing down, take the note off the breaker and "
        "switch it back ON. The lid goes on last:",
    ),
    (WIRING, "(do not bundle it with them). Close the unit. Rest the case beside it, next to its chosen spot"),
    # The room for the F1 holder is measured in the open unit, checked before the cut and used at the installation.
    (
        WIRING,
        "find a place near CN105 for the F1 holder and its two joints, clear of mains wiring, moving parts and "
        "moisture with the panel closed, and write down its length, width and depth, close the unit",
    ),
    (WIRING, "The interface board carries an Adafruit MPM3610 buck converter"),
    (WIRING, "against the space noted in Step 8 and stop before the cut if they do not fit."),
    (WIRING, "Put the F1 holder in the place chosen in Step 8. Route the cable out"),
    (
        WIRING,
        "against the JST housing drawing and against the indoor board's markings (the 1 and 5 printed beside CN105; if "
        "no 1 is printed there, stop): the wire-entry face and the mating face are mirror images",
    ),
    (
        WIRING,
        "1. Switch the unit off with its remote and wait until its vane has closed; then switch off the breaker that "
        "feeds it (often the outdoor unit's; the remote alone is not enough) and tape a note over the breaker so that "
        "nobody else switches it on while you work.",
    ),
    (
        WIRING,
        "Its pins are numbered as the board prints them, with 1 and 5 marked beside the connector. If your board "
        "prints no 1 beside CN105, stop and do not plug the cable in: a reversed plug passes every meter check, and "
        "nothing may be probed inside a powered unit to find pin 1. The service manual's drawing of the "
        "MSZ-GL06NA-U2's control board shows a circled 1 beside CN105, at the end next to the board's 12 V test "
        "point; no report or photograph of a real -U2 board has been found.",
    ),
    # The paragraph links the drawing it describes (the address of record is in tests/test_sources.py).
    (
        WIRING,
        f" · [Service manual, page 39: the -U2's control board]({SERVICE_MANUAL}#page=39) · [Community pin table]",
    ),
    (
        WIRING,
        "with pins 1 and 5 marked beside it. If your board prints no 1 beside CN105, stop and do not plug the cable "
        "in. If the service manual gives CN105's pins",
    ),
    (
        WIRING,
        "6. **Check the plug.** Probe the plug only through a matching five-pin PA test header (JST `B05B-PASK`): "
        "JST's precautions allow nothing but the mating header in the contacts for a continuity check, because "
        "anything else can deform them.",
    ),
    (
        WIRING,
        '"Plug contact n" means the socket contact in cavity n of the cable\'s PA plug: probe it only through the '
        "`B05B-PASK` test header.",
    ),
    (
        SETUP,
        "If something is wrong, check it as below. Every reading with power on is taken with the probe tips resting in "
        "empty holes, placed while the board is dead, as above: a tip that slips onto the next strip can put 12 V on "
        "the buck's `En` or on the Pi's 5 V and destroy them.",
    ),
    (
        WIRING,
        "put a dot of paint on top of the Pi beside pin 1 (not on the pin)",
    ),
    (SETUP, "A tip that slips from row 12 to row 11 puts 12 V on the running Pi and destroys it."),
    (
        SETUP,
        "The helper switches the unit off in the WebUI, shuts the Pi down and switches the breaker off; once the meter "
        "reads under 1 V, move the red tip to B11 or C11",
    ),
    (SETUP, "While you hold the probes, the helper does the WebUI, every SSH command and the breaker."),
    (SETUP, "the unit obeys a command from it. Leave the unit off for the readings below."),
    (WIRING, "the unit obeys a command. Leave the unit off for the readings below."),
    (
        SETUP,
        "If a tip leaves its hole, or you must let go: lift it clear and do not put it back until your helper has "
        "shut the Pi down and switched the breaker off; then start that reading again.",
    ),
    (
        CASE_README,
        "each with the probes placed while the breaker is off and a helper at the breaker and the WebUI",
    ),
    # The note goes on the breaker after the first power, comes off as it goes on for commissioning, goes back on
    # before the lid, comes off once the case is fixed, and goes on again for any later measurement.
    (
        CASE_README,
        "6. After that first power, with the breaker off again and a note taped over it so that nobody else switches "
        "it on (guide page 20, plug the wires onto the Pi and check three pins), push the seven wires",
    ),
    (
        CASE_README,
        "7. With the breaker still off, set up the WebUI host; then take the note off the breaker, power on, "
        "commission the controller",
    ),
    (
        CASE_README,
        "8. Then shut the Pi down, switch the breaker off, put the note back on it and lay the lid on, the face "
        "printed on the plate",
    ),
    (
        CASE_README,
        "Fix the case to the unit with its cable slot facing down, take the note off and switch the breaker on again",
    ),
    (CASE_README, "Fix it with the Pi shut down, the breaker off and the lid on"),
    # A later measurement: the helper who works the breaker takes the note off, and it is back on before the lid.
    (
        CASE_README,
        "8. Any measurement after that: shut the Pi down, switch the breaker off, tape the note over it, wait five "
        "minutes and take the lid off. Place the probes while the breaker is off; a helper takes the note off and "
        "switches it on while you hold them still, and shuts the Pi down and switches the breaker off again before a "
        "tip moves. Only the probes touch the board (safety rule 3). To close up: Pi shut down, breaker off, note back "
        "on it; screw the lid on, then take the note off and switch the breaker on.",
    ),
    (
        CASE_README,
        "With the cable still unplugged, do meter checks K1, K2, K3, K4, K6, K7 and K11 again (guide page 13)",
    ),
    (README, "each with the probes placed while the breaker is off and a helper doing the WebUI"),
    (
        README,
        "(page 19) without the Pi, each probe placed and moved while the breaker is off and a helper at the breaker;",
    ),
    # The note taped over the breaker is on it while the wires go onto the Pi, comes off as the breaker goes on, goes
    # back on after the readings with the Pi running and stays on while the lid goes on and the case is fixed; a later
    # fix, the first day's unplugging and a return to the desk tape it over the breaker too.
    (
        SETUP,
        "plugs the seven wires onto the Pi with the breaker off, a note taped over it so that nobody else switches it "
        "on, and runs three power-pin continuity checks.",
    ),
    (
        SETUP,
        "With the lid still off and the case resting flat on the cardboard box, take the note off the breaker and "
        "switch it on.",
    ),
    # While the tips are held, the helper does the SSH command and the breaker; the reader only lifts the tips out.
    (
        SETUP,
        "- Then your helper shuts the Pi down (`ssh -t pi@ac-living-room.lan 'sudo poweroff'`, then waits 30 s), "
        "switches the breaker off and puts the note back on it; lift the tips out.",
    ),
    (
        SETUP,
        "without pulling on the cable. Take the note off the breaker and switch it on again; after about a minute, "
        "Refresh Status in the WebUI shows the unit again.",
    ),
    (
        SETUP,
        "Every fix: shut the Pi down if it answers, switch the breaker off, tape the note over it, wait five minutes "
        "and take the lid off; to solder, also unplug the cable",
    ),
    (
        SETUP,
        "(`ssh -t pi@ac-living-room.lan 'sudo poweroff'`, then wait 30 s), breaker off with the note on it, wait five "
        "minutes, unplug the cable, and investigate.",
    ),
    (
        SETUP,
        "shut it down over SSH, switch off the breaker that feeds the indoor unit, tape the note over it and wait five "
        "minutes, unplug the cable from CN105, and pull the seven wires off the Pi's header",
    ),
    # The crimping steps hold the empty housing over CN105 inside the open unit, as Step 8 does: the note is on the
    # breaker for that too.
    (
        WIRING,
        "Hold the empty housing over CN105 with the unit open (breaker off, a note taped over it and the unit dead for "
        "five minutes, as in Step 8), latch on the side of the header's lock",
    ),
    (SETUP, "measure once more, the probes placed only while the board is dead"),
    (
        SETUP,
        "With the breaker off, lay it on, the face printed on the plate outside, vents over the Pi, opening over the "
        "LED: the opening is at the cable's end. Look straight into the opening: you see the LED; if not, the lid is "
        "turned round or upside down.",
    ),
    (SETUP, "Before the breaker goes on, set up the WebUI host"),
    (
        CASE_README,
        "**Which way round the lid goes**: vents over the Pi, opening over the LED, and the face that lay on the print "
        "plate (textured, on the Textured PEI Plate) outside.",
    ),
    (
        CASE_README,
        "Lay the lid on and look straight into the opening before driving its screws: if you do not see the LED, the "
        "lid is turned round or upside down.",
    ),
    (
        CASE_README,
        "In another slicer, print the base floor down and the lid outer face down **with supports off**: the only "
        "slopes are the tie groove's 45° ones under the floor, and support there would block the tie.",
    ),
    (
        CASE_README,
        "Fix the case with its cable slot facing down, so that the cable hangs below it and drips run off the cable "
        "before they reach the slot; the lid faces out.",
    ),
)


@pytest.mark.parametrize(
    ("path", "sentence"),
    DOCUMENT_SAFETY_SENTENCES,
    ids=[f"{path.name}-{index}" for index, (path, _) in enumerate(DOCUMENT_SAFETY_SENTENCES)],
)
def test_written_guides_print_their_safety_sentences(path: Path, sentence: str) -> None:
    """Each safety sentence stands, word for word, in the document that walks the reader through that step.

    Args:
        path: The document.
        sentence: The sentence.

    """
    assert sentence in path.read_text("utf-8"), _where(path)


# Forms that the note on the breaker retired: a later reading or a fix that switched the breaker off with no note
# taped over it, the card on unplugging the cable that sent the reader back to card 1 for the note, and the breaker
# switched on at the end of guide page 21 with the note still on it; then the first day's unplugging with no note on
# the breaker, and a later reading closed up "the same way in reverse", which never put the note back.
RETIRED_BREAKER_FORMS: tuple[str, ...] = (
    "switch the breaker off, wait five minutes and take the lid off",
    "(card 1, steps 1 and 2)",
    "Switch the breaker ON; after a minute",
    "breaker off, wait five minutes, unplug",
    "Close up the same way in reverse",
)


def test_no_document_and_no_guide_page_leaves_the_note_off_a_switched_off_breaker(
    guide: ModuleType, tmp_path: Path
) -> None:
    """The guide's pages and the three documents that follow its steps keep none of the forms the note retired.

    Args:
        guide: The guide generator.
        tmp_path: Per-test temporary directory.

    """
    texts: dict[str, str] = {_where(path): path.read_text("utf-8") for path in (WIRING, SETUP, CASE_README)}
    for number, recorder in enumerate(record_document(guide, tmp_path), 1):
        texts[f"guide page {number}"] = recorder.text()
    for where, text in texts.items():
        folded: str = " ".join(text.split()).casefold()
        for form in RETIRED_BREAKER_FORMS:
            assert form.casefold() not in folded, (where, form)


# Where a stranger starts, after the six safety rules: nothing is built or run on hardware (the tests do run), no
# warranty, what the manual of Mitsubishi's own CN105 interface says on its pages 2 and 5 (addresses of record in
# tests/test_sources.py), local rules, children and pets. Rule 6, right above, says that the work may void the unit's
# warranty, so this paragraph does not say it again. The link to the licence is fitted to each file's folder.
SPEC_NO_WARRANTY: str = (
    "Nothing has been built or run on hardware yet, and the design comes with no warranty ([LICENSE]({licence})). "
    "Mitsubishi's manual for its own CN105 interface says that users should not install even that interface "
    f"themselves ([Wireless Interface 2 manual, page 2]({WIRELESS_INTERFACE_NO_SELF_INSTALL})), and that Mitsubishi "
    "Electric is not responsible for a fault of, or loss or damage to, any system or product that arises from "
    "connecting or using a third-party wireless interface with its equipment "
    f"([page 5]({WIRELESS_INTERFACE_NOT_RESPONSIBLE})); this controller is such an interface. Where you live, "
    "opening the indoor unit and plugging anything into CN105 may be reserved for a qualified person. Keep children "
    "and pets away while the unit is open, and while the board has power with the case's lid off."
)
SPEC_LAST_RULE: str = (
    "6. Work on the unit is at your own risk and may void its warranty; if you are not comfortable opening it, do not."
)
# What follows the six rules, word for word and line by line: the README's caution box, the wiring reference's list.
SPEC_AFTER_THE_RULES: dict[Path, str] = {
    README: (
        f"> {SPEC_LAST_RULE}\n>\n> {SPEC_NO_WARRANTY.format(licence='LICENSE')}\n>\n"
        "> [The rules with their sources](docs/hardware/cn105-wiring.md#safety-rules)\n"
    ),
    WIRING: f"{SPEC_LAST_RULE}\n\n{SPEC_NO_WARRANTY.format(licence='../../LICENSE')}\n\nWhere the rules come from:\n",
}
# The Pi's documents say that the outputs they show are the expected ones: some are the operating system's or curl's.
SPEC_NOT_RUN_ON_A_PI: str = (
    "Nothing here has run on a real Pi yet: the setup script and the agent are tested only on sample files and a "
    "simulated unit, so the outputs shown below are the expected ones, not copied from a Pi."
)
# Where it stands: right under the setup guide's caution box, and first in the Pi part of the deployment guide.
SPEC_NOT_RUN_PLACES: dict[Path, str] = {
    SETUP: f"[All safety rules](./cn105-wiring.md#safety-rules)\n\n{SPEC_NOT_RUN_ON_A_PI}\n\nWhere this page fits",
    DEPLOY_README: f"## Raspberry Pi Zero 2 W controllers\n\n{SPEC_NOT_RUN_ON_A_PI}\n\nEach controller's Pi is set up",
}


@pytest.mark.parametrize(
    ("path", "passage"),
    SPEC_AFTER_THE_RULES.items(),
    ids=lambda value: _where(value) if isinstance(value, Path) else "",
)
def test_after_the_six_rules_the_documents_say_nothing_is_built_and_there_is_no_warranty(
    path: Path, passage: str
) -> None:
    """Right after the last rule, inside the README's caution box, stands the no-warranty paragraph, word for word.

    Args:
        path: The document.
        passage: The last rule, the paragraph and what follows it.

    """
    assert passage in path.read_text("utf-8"), _where(path)


@pytest.mark.parametrize(
    ("path", "passage"), SPEC_NOT_RUN_PLACES.items(), ids=lambda value: _where(value) if isinstance(value, Path) else ""
)
def test_the_pi_documents_say_nothing_has_run_on_a_real_pi(path: Path, passage: str) -> None:
    """The setup guide under its caution box and the Pi part of the deployment guide first say the outputs are unrun.

    Args:
        path: The document.
        passage: The sentence with what comes right before and after it.

    """
    assert passage in path.read_text("utf-8"), _where(path)


STARTER_PYPROJECT: Path = REPO_ROOT / "examples" / "ac-control-home" / "pyproject.toml"
# The starter's dependency and its source, as uv reads them from the parsed file: this repository's public Git address.
SPEC_STARTER_DEPENDENCIES: list[str] = ["ac-control[webui]>=0.1.0"]
SPEC_STARTER_SOURCE: dict[str, str] = {"git": "https://github.com/mxlei01/ac-control.git"}
# How each document says where the starter gets `ac-control` from, and that a wheel of one's own is the other way.
SPEC_STARTER_ROUTE: dict[Path, tuple[str, ...]] = {
    README: (
        "Its `pyproject.toml` installs `ac-control` from this repository's Git address. To run a build of your own "
        "instead (a fork, or changes not yet pushed), build a wheel with `uv build --wheel`,",
        "when you use a wheel of your own, bump the version,",
    ),
    EXAMPLE_README: (
        "1. The template's `pyproject.toml` installs `ac-control` from its public Git repository; keep that source. "
        "To run a build of your own instead, run `uv build --wheel` in the package checkout,",
        "For local development against a checkout of `ac-control`, switch the dependency source",
        "When you use a wheel of your own, bump the `ac-control` version,",
    ),
    DEPLOY_README: (
        "The starter installs `ac-control` from its public Git repository; to run a build of your own, track the "
        "built wheel and its lockfile alongside the Makefile and systemd unit instead.",
        "To update `ac-control` from its public Git repository, run `uv lock --upgrade-package ac-control`",
        "When you use a wheel of your own, bump the `ac-control` version,",
    ),
}


# The starter's README: secrets stay in `.env`, it names no file the starter does not have, and its time zone example.
SPEC_STARTER_SECRETS: str = (
    "Keep secrets only in the local `.env`, which is gitignored, and never commit it, encrypted or not."
)
SPEC_STARTER_TIME_ZONE: str = (
    "Set `AC_TIME_ZONE` to your IANA time zone, for example `Europe/Berlin`; it defaults to UTC."
)
# The deployment guide speaks of a virtual machine in general; TrueNAS is one example of a host.
SPEC_VM_START: str = (
    "If Ubuntu runs as a virtual machine, set the VM to start with its host (TrueNAS calls this Autostart). On Ubuntu,"
)
SPEC_VM_ACCOUNT: str = "Replace `YOUR_ACCOUNT` with the GitHub account that holds the private repository."
# Rule 3's note says what the closed lid does, as the lid sentence does: it keeps an adult's fingers off the board. It
# names the cable slot among the openings of the case (the slot is in the base's wall, not in the lid), and ends with
# the meter that the readings on a powered board call for; the sentence before it already gives the reason.
SPEC_RULE_3_LID: str = (
    "The case has no openings for the Pi's sockets and is closed but for one 8 mm opening over the LED, the vents over "
    "the Pi and the cable slot, so once the lid is on, no adult's finger can reach the board."
)
SPEC_RULE_3_METER: str = "Use a meter rated CAT II 300 V or better, with finger guards on its probes."


def test_the_starters_readme_keeps_secrets_in_env_and_names_no_missing_file() -> None:
    """The secrets sentence stays, the README names no `.sops.yaml` and no SOPS at all, and the zone is Berlin's.

    The disk is not asked whether the starter holds a `.sops.yaml`: a copy left over in a working folder would change
    the result. Whether git tracks one is asked in `tests/test_sources.py`.

    """
    text: str = EXAMPLE_README.read_text("utf-8")
    assert SPEC_STARTER_SECRETS in text
    assert SPEC_STARTER_TIME_ZONE in text
    assert "sops" not in text.lower()


def test_the_deployment_guide_starts_a_virtual_machine_with_its_host_whatever_the_host() -> None:
    """The VM setup names TrueNAS only as an example, and the account to put in the clone address is said plainly."""
    text: str = DEPLOY_README.read_text("utf-8")
    assert SPEC_VM_START in text
    assert SPEC_VM_ACCOUNT in text
    assert text.count("TrueNAS") == 1


def test_rule_3s_note_says_the_closed_lid_keeps_fingers_off_the_board() -> None:
    """The note under rule 3 claims no more for the lid than the lid sentence does, and ends with the meter's rating."""
    text: str = WIRING.read_text("utf-8")
    (note,) = [line for line in text.splitlines() if line.startswith("- **Rule 3.**")]
    assert note.startswith(
        "- **Rule 3.** Mitsubishi says not to earth its own Wireless Interface 2 inside the air conditioner. "
        f"{SPEC_RULE_3_LID} "
    )
    assert note.endswith(f"and only while the lid is off. {SPEC_RULE_3_METER}")
    assert "nothing touches the board" not in text


def test_the_starter_installs_ac_control_from_the_public_git_address() -> None:
    """The starter's `pyproject.toml` has the Git source the documents give; its local swap names no system.

    The source is read from the parsed file, under `[tool.uv.sources]`, where uv looks for it.

    """
    text: str = STARTER_PYPROJECT.read_text("utf-8")
    starter: dict[str, Any] = tomllib.loads(text)
    assert starter["project"]["dependencies"] == SPEC_STARTER_DEPENDENCIES
    assert starter["tool"]["uv"]["sources"] == {"ac-control": SPEC_STARTER_SOURCE}
    lines: list[str] = text.splitlines()
    assert "# For local development against a sibling ../ac-control checkout, swap to:" in lines


@pytest.mark.parametrize(
    ("path", "sentences"),
    SPEC_STARTER_ROUTE.items(),
    ids=lambda value: _where(value) if isinstance(value, Path) else "",
)
def test_documents_say_the_starter_installs_from_git_and_a_wheel_of_ones_own_is_the_other_way(
    path: Path, sentences: tuple[str, ...]
) -> None:
    """The README, the starter's README and the deployment guide give the Git address first, a local wheel second.

    Args:
        path: The document.
        sentences: What it says, word for word, whitespace folded.

    """
    text: str = " ".join(path.read_text("utf-8").split())
    assert [sentence for sentence in sentences if sentence not in text] == [], _where(path)
    # Commissioning is the first power-up at the indoor unit: building or updating a wheel is not.
    assert [form for form in ("during commissioning", "wheel-based commissioning") if form in text.lower()] == []


@pytest.mark.parametrize("path", [README, DOCS_README, WIRING, SETUP, CASE_README], ids=lambda path: path.name)
def test_no_document_says_the_lid_and_the_vents_are_the_only_openings(path: Path) -> None:
    """The cable slot stays open above the cable once the lid is on: no document may leave it out of the openings.

    Args:
        path: The document.

    """
    text: str = " ".join(path.read_text("utf-8").split())
    assert re.search(r"only openings?(?: left)? (?:are|is) the 8 mm one over the LED and the vents", text) is None
    if "only openings" in text:
        assert "the 5.4 mm cable slot above the cable" in text, _where(path)


def _band(expect: str) -> str:
    """Cut a reading's pass band from what the model says to expect.

    Args:
        expect: Such as `4.9 to 5.25 V (the buck gives about 5.07 V)`.

    Returns:
        Such as `4.9 to 5.25 V`; `under 0.5 V` stays as it is.

    """
    found: re.Match[str] | None = re.match(r"(?:\d+(?:\.\d+)? to \d+(?:\.\d+)? V|under \d+(?:\.\d+)? V)", expect)
    assert found is not None, expect
    return found.group(0)


def test_written_guides_give_the_guides_pass_bands(guide: ModuleType) -> None:
    """The wiring reference's first-power table and both written guides' running readings use the guide's bands.

    The final safety review of round 3 widened a band in a written guide, and every test still passed.

    Args:
        guide: The guide generator.

    """
    wiring: str = WIRING.read_text("utf-8")
    table: dict[str, str] = {
        cells[0]: cells[2]
        for line in wiring.splitlines()
        if line.startswith("| ") and len(cells := [cell.strip() for cell in line.strip("|").split("|")]) == 3
    }
    for reading in guide.FIRST_POWER_READINGS:
        holes: str = guide.either(guide.seat_holes(reading.terminal))
        assert table[holes].startswith(_band(reading.expect)), (holes, table[holes])
    assert [_band(reading.expect) for reading in guide.FIRST_POWER_READINGS] == [
        "9 to 13 V",
        "4.9 to 5.25 V",
        "4.5 to 5.5 V",
        "under 0.5 V",
    ]
    supply, pi_5v = guide.RUNNING_READINGS
    assert (_band(supply.expect), _band(pi_5v.expect)) == ("9 to 13 V", "4.8 to 5.25 V")
    assert f"read +12 V ({_band(supply.expect)})" in wiring
    assert f"for the Pi's 5 V ({_band(pi_5v.expect)})" in wiring
    setup: str = SETUP.read_text("utf-8")
    assert f"+12 V must read {_band(supply.expect)}." in setup
    assert f"do the same for the Pi's 5 V, {_band(pi_5v.expect)}." in setup


CODE_README: Path = REPO_ROOT / "docs" / "references" / "code" / "README.md"
AGENT_UNIT: Path = REPO_ROOT / "deploy" / "systemd" / "ac-rpi-agent.service"
# The recorded SwiCago data and the test that drives the agent over it (`tests/data/swicago/README.md`).
SWICAGO_DATA: Path = REPO_ROOT / "tests" / "data" / "swicago"
SWICAGO_TEST: Path = REPO_ROOT / "tests" / "pi_standalone" / "test_cn105_swicago_recorded.py"
# The serial speed, its option, its variable and the unit that sets it (`docs/hardware/cn105-wiring.md`, "What the
# agent says to the unit").
SPEC_BAUD_RATES: tuple[int, ...] = (2400, 9600)
SPEC_DEFAULT_BAUD: int = 2400
SPEC_BAUD_OPTION: str = "--baud"
SPEC_BAUD_VARIABLE: str = "RPI_AGENT_BAUD"
SPEC_AGENT_SERVICE: str = "ac-rpi-agent.service"
# The state field that names the readings a refresh did not get, and its two values.
SPEC_UNANSWERED_FIELD: str = "unanswered"
SPEC_READING_NAMES: tuple[str, ...] = ("room_temp", "operating")
# The HTTP code of each outcome of a command (the same section of `docs/hardware/cn105-wiring.md`).
SPEC_APPLIED: int = 200
SPEC_UNCONFIRMED: int = 202
SPEC_ERROR_ANSWER: int = 502
SPEC_NOT_SENT: int = 503
# The totals of the comparison run with SwiCago's library, as `docs/hardware/cn105-wiring.md` ("How the signalling was
# checked") gives them.
SPEC_RECORDED_TOTALS: tuple[tuple[int, str], ...] = (
    (5906, "set-frame cases"),
    (3199, "reply streams"),
    (9, "acknowledgement cases"),
    (21, "connect cases"),
    (6, "info requests"),
)
# What tests/data/swicago/ keeps of them: every case but the 12 connect cases that differ only in how late the
# simulated unit answers (that folder's README, "What was left out").
SPEC_CONNECT_LEFT_OUT: int = 12
SPEC_KEPT_TOTALS: tuple[tuple[int, str], ...] = (
    (5906, "set-frame cases"),
    (3199, "reply streams"),
    (9, "acknowledgement cases"),
    (9, "connect cases"),
    (6, "info requests"),
)
# How a line of the data's README names each of those subjects, and the totals small enough to be written as words.
RECORDED_SUBJECTS: dict[str, str] = {
    "set-frame cases": r"set[ _-]?frame",
    "reply streams": r"stream",
    "acknowledgement cases": r"ack",
    "connect cases": r"connect",
    "info requests": r"info",
}
NUMBER_WORDS: dict[int, str] = {6: "six", 9: "nine", 21: "twenty-one"}
# The serial speed is set in one file on the Pi that the agent's unit (`deploy/systemd/ac-rpi-agent.service`) reads at
# each start, with these commands word for word in every document; a re-flashed Pi starts at 2400 again.
SPEC_SETTINGS_FILE: str = "/etc/default/ac-rpi-agent"
SPEC_UNIT_SETTINGS_LINE: str = "EnvironmentFile=-/etc/default/ac-rpi-agent"
SPEC_SPEED_9600: str = (
    "ssh -t pi@<pi> 'echo RPI_AGENT_BAUD=9600 | sudo tee /etc/default/ac-rpi-agent && sudo systemctl restart "
    "ac-rpi-agent.service'"
)
SPEC_SPEED_2400: str = (
    "ssh -t pi@<pi> 'sudo rm /etc/default/ac-rpi-agent && sudo systemctl restart ac-rpi-agent.service'"
)
SPEC_SPEED_WAIT: str = (
    "Wait about 10 seconds (the agent answers HTTP only after it has opened the port and tried the handshake), then "
    '`curl http://<pi>:8081/api/health` shows `"baudrate": 9600`.'
)
SPEC_SPEED_KEPT: str = "The setting lives on the Pi's card: a re-flashed or replacement Pi starts at 2400 again."
# The documents that print the speed commands.
SPEED_DOCUMENTS: tuple[Path, ...] = (SETUP, DEPLOY_README, WIRING)
# Around the speed commands: sudo may ask for a password; right after its restart the agent may not listen yet, and
# curl 8 says so as "Couldn't connect to server" (curl 8.7.1 on macOS, checked on 2026-12-04), older versions as
# "Connection refused", so the condition is named rather than one wording; a unit that answers at 9600 sends the
# builder back to guide page 21; and a unit that answers at neither speed ends the work at the bench, where each
# document cites the reference code README's section on what copying SwiCago's library in would take.
SPEC_SPEED_SUDO: str = "(`sudo` may ask for the `pi` account's password):"
SPEC_SPEED_CANNOT_CONNECT: str = (
    'If `curl` cannot connect yet ("Couldn\'t connect to server", or "Connection refused" in older versions), wait a '
    "few seconds and run it again."
)
SPEC_SPEED_ANSWERS: str = (
    "If it answers, write the speed in the check log on guide page 22 (troubleshooting and check log) and go on with "
    "guide page 21 (commission, then close the lid and fix the case) where you were."
)
SPEC_SPEED_NEITHER: str = (
    "If the unit answers at neither speed, stop there: once it is back at 2400, shut the Pi down, switch the breaker "
    "off and write in the check log on guide page 22 (troubleshooting and check log) that it answered at neither "
    "speed. Report it in an issue at <https://github.com/mxlei01/ac-control/issues>: that is when this project "
    "copies SwiCago's library into the repository, builds it there and ships it with its releases. The reference "
    "code's README, [Not copied: SwiCago/HeatPump]({link}), says what that takes and what it would and would not "
    "change. Nothing more is tried at the bench."
)
SPEC_SPEED_NEITHER_LINKS: dict[Path, str] = {
    SETUP: "../references/code/README.md#not-copied-swicagoheatpump",
    DEPLOY_README: "../docs/references/code/README.md#not-copied-swicagoheatpump",
    WIRING: "../references/code/README.md#not-copied-swicagoheatpump",
}
# One phrasing, wherever a document says what follows when the unit answers at neither speed (or, the same case,
# does not answer at commissioning after the wiring checks and the 9600 setting): the builder reports it in an issue
# on the project's repository, which is when the project copies the library in, builds it and ships it, and nothing
# more is tried at the bench. Each Markdown document cites the reference code README's section between the two.
# Page 22 has no room for that citation and says the same in fewer words, with the repository's address unlinked.
SPEC_NEITHER_CORE: str = (
    "Report it in an issue at <https://github.com/mxlei01/ac-control/issues>: that is when this project copies "
    "SwiCago's library into the repository, builds it there and ships it with its releases."
)
SPEC_NEITHER_PAGE18: str = (
    "Report it in an issue at github.com/mxlei01/ac-control: that is when the project copies SwiCago's library in, "
    "builds it and ships it with its releases."
)
SPEC_NEITHER_CITATION: str = (
    "The reference code's README, [Not copied: SwiCago/HeatPump]({link}), says what that takes and what it would and "
    "would not change."
)
SPEC_NEITHER_STOP: str = "Nothing more is tried at the bench."
# Where it is said, how often, and the link each citation uses (the reference code README cites itself in words).
SPEC_NEITHER_PLACES: dict[Path, tuple[int, str]] = {
    SETUP: (1, "../references/code/README.md#not-copied-swicagoheatpump"),
    DEPLOY_README: (1, "../docs/references/code/README.md#not-copied-swicagoheatpump"),
    WIRING: (2, "../references/code/README.md#not-copied-swicagoheatpump"),
    README: (1, "docs/references/code/README.md#not-copied-swicagoheatpump"),
}
SPEC_NEITHER_CODE_README: str = "The rest of this section says what that takes and what it would and would not change."
# The agent's starting values, which an unanswered reading keeps until the unit answers it (cn105.ACState).
SPEC_STARTING_ROOM: float = 24.0
SPEC_STARTING_OPERATING: bool = False
# How the documents describe the card's note and the value beside it: true when the unit has never answered, and not
# quoted from the WebUI.
SPEC_NOTE_VALUE: str = "the last one stored, or a placeholder if the unit has never reported one"
# Sentences that the agent's changes in version 0.1.6 made wrong, and wording retired since: the drop-in route to the
# serial speed, a list emptied at the start of each refresh, the note that called a placeholder the last value the unit
# reported, the four names of the 0x06 reading, the claims the reviews found too absolute or too final. No document
# may keep them (whitespace folded, compared in lower case).
RETIRED_PROTOCOL_STATEMENTS: tuple[str, ...] = (
    "does not keep the `0x80` flag",
    "carries both the one-byte and the 0.5 °c encoding",
    "sends a set temperature in both the one-byte form",
    "use 2400 baud only",
    "as a rejection",
    "http 502 when the unit rejects it",
    "means it answered the status requests",
    "a 2400 baud serial line",
    "emptied at the start",
    "the last value the unit reported",
    "the card keeps the last value",
    "keeps its own last value",
    "in the most recent refresh, an empty list",
    "in a drop-in for its systemd unit",
    'environment="rpi_agent_baud=9600"',
    "set the drop-in back",
    "a drop-in like this one",
    "operating status",
    "operating state",
    "closed each of them",
    "closed each in",
    "and the unit then answers it",
    "whether the msz-gl answers it, and the room-temperature request",
    "unlike both references",
    "and every command, except",
    "half a degree on a unit that reports its setpoint only in the one-byte form",
    "your-node",
    "found no such case",
    "found no case where the signalling needs",
    "nobody has reported a -u2",
    'if `curl` says "connection refused"',
    "the question goes back to the",
    "the case for which the project's owner decided",
)
# The 0x06 reading by any name but "compressor status": "status" before request, reply or 0x06.
STATUS_WITHOUT_COMPRESSOR: re.Pattern[str] = re.compile(r"(?<!compressor[ -])\bstatus (?=request|repl|\(`?0x06)")
# What the comparison with SwiCago's library found, in the words of every document that states it: the bytes, not
# whether the signalling works on a real unit.
SPEC_COMPARISON_RESULT: str = (
    "comparison found that the agent already sends SwiCago's bytes, so nothing calls for SwiCago's code yet"
)
# The longest prose line of the code README, which is wrapped by hand: its longest line today has 109 characters.
SPEC_CODE_README_WIDTH: int = 110
# Every Markdown file whose links and statements these tests read about the agent's signalling.
PROTOCOL_DOCUMENTS: tuple[Path, ...] = (*DOCUMENTS, CODE_README)


def _folded(path: Path) -> str:
    """Read a document with its whitespace folded to single spaces, so that a sentence wrapped over lines is found.

    Args:
        path: The document.

    Returns:
        The text on one line.

    """
    return " ".join(path.read_text("utf-8").split())


def _agent_speed(monkeypatch: pytest.MonkeyPatch, argv: list[str], variable: str | None) -> int:
    """Start the agent's command line as systemd would, and return the serial speed it hands to the server.

    Args:
        monkeypatch: pytest's monkeypatch fixture.
        argv: Arguments after the program name.
        variable: The value of the speed's environment variable, or None to leave it unset.

    Returns:
        The `baudrate` the agent's `main()` passes to `create_server`.

    """
    calls: list[dict[str, Any]] = []

    class StoppedServer:
        """A server that returns at once instead of serving."""

        def serve_forever(self) -> None:
            """Return at once."""

    def fake_create_server(**kwargs: Any) -> tuple[StoppedServer, None]:
        """Record the arguments instead of starting an agent.

        Args:
            **kwargs: What `main()` passes.

        Returns:
            A server that stops at once, and no runtime.

        """
        calls.append(kwargs)
        return StoppedServer(), None

    monkeypatch.delenv(SPEC_BAUD_VARIABLE, raising=False)
    if variable is not None:
        monkeypatch.setenv(SPEC_BAUD_VARIABLE, variable)
    monkeypatch.setattr(sys, "argv", ["rpi_agent.server", *argv])
    monkeypatch.setattr(server, "create_server", fake_create_server)
    monkeypatch.setattr(server.logging, "basicConfig", lambda **_: None)
    server.main()
    assert len(calls) == 1
    return int(calls[0]["baudrate"])


def test_the_agent_takes_the_serial_speed_the_documents_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """The speeds, the default, the option, the variable and the unit file's lines are those the documents give.

    Args:
        monkeypatch: pytest's monkeypatch fixture.

    """
    assert (cn105.SUPPORTED_BAUD_RATES, cn105.DEFAULT_BAUD_RATE) == (SPEC_BAUD_RATES, SPEC_DEFAULT_BAUD)
    default, other = SPEC_BAUD_RATES
    assert _agent_speed(monkeypatch, [], None) == default
    assert _agent_speed(monkeypatch, [], str(other)) == other
    assert _agent_speed(monkeypatch, [SPEC_BAUD_OPTION, str(other)], None) == other
    with pytest.raises(SystemExit):
        _agent_speed(monkeypatch, [SPEC_BAUD_OPTION, "4800"], None)
    # The unit file sets the default.
    assert f'Environment="{SPEC_BAUD_VARIABLE}={default}"' in AGENT_UNIT.read_text("utf-8").splitlines()


def test_the_agents_unit_file_reads_the_file_the_documents_name() -> None:
    """The unit reads the optional settings file after its own 2400, and its comment gives the documents' commands."""
    lines: list[str] = AGENT_UNIT.read_text("utf-8").splitlines()
    assert lines.count(SPEC_UNIT_SETTINGS_LINE) == 1
    assert SPEC_UNIT_SETTINGS_LINE == f"EnvironmentFile=-{SPEC_SETTINGS_FILE}"
    assert lines.index(SPEC_UNIT_SETTINGS_LINE) > lines.index(f'Environment="{SPEC_BAUD_VARIABLE}={SPEC_DEFAULT_BAUD}"')
    comment: str = " ".join(line.lstrip("#").strip() for line in lines if line.startswith("#"))
    assert SPEC_SPEED_9600 in comment
    assert SPEC_SPEED_2400 in comment


def test_documents_say_how_and_when_to_set_the_serial_speed(guide: ModuleType) -> None:
    """The setup, deploy and wiring documents print the speed commands word for word, and say when to try 9600.

    Args:
        guide: The guide generator, whose page 22 prints the same commands.

    """
    default, other = SPEC_BAUD_RATES
    assert (guide.command("speed-9600").text, guide.command("speed-2400").text) == (SPEC_SPEED_9600, SPEC_SPEED_2400)
    assert guide.command("health").text == "curl http://<pi>:8081/api/health"
    assert guide.AGENT_SETTINGS_FILE == SPEC_SETTINGS_FILE
    # The two UART wires on the Pi, which no meter reading tells apart, are looked at again first.
    pi_tx, pi_rx = guide.wire_for_net("PI_TX"), guide.wire_for_net("PI_RX")
    wires: str = (
        f"again at the two UART wires on the Pi, {pi_tx.colour} on pin {pi_tx.pin} and {pi_rx.colour} on pin "
        f"{pi_rx.pin}, which no meter reading can tell apart"
    )
    assert wires.startswith("again at the two UART wires on the Pi, blue on pin 8 and green on pin 10")
    for path in SPEED_DOCUMENTS:
        text: str = path.read_text("utf-8")
        folded: str = _folded(path)
        # Each command on a line of its own in a code block, as it is typed.
        for line in (SPEC_SPEED_9600, SPEC_SPEED_2400):
            assert re.search(rf"^ *{re.escape(line)}$", text, re.MULTILINE), (_where(path), line)
        assert SPEC_SPEED_WAIT in folded, _where(path)
        assert SPEC_SPEED_KEPT in folded, _where(path)
        assert wires.lower() in folded.lower(), _where(path)
        assert text.index(SPEC_SPEED_9600) < _folded_index(text, SPEC_SPEED_WAIT) < text.index(SPEC_SPEED_2400)
    # When: only once the wiring is proven, since public reports put the target unit's family at the default.
    assert (
        "Only if those readings are right, every meter check passed and it still stays false: look again at the two "
        "UART wires on the Pi" in _folded(SETUP)
    )
    assert (
        f"If they are right, the unit may be one that answers only at {other} baud (public reports put the MSZ-GL "
        f"family at {default})." in _folded(SETUP)
    )
    tx_core, rx_core = guide.core_for_net("UNIT_TX").hole, guide.core_for_net("UNIT_RX").hole
    assert (
        f'Try {other} only for a unit that never answers the handshake (`"connected": false`, also after '
        in _folded(DEPLOY_README)
    )
    assert (
        "although every meter check of the build passed and the readings of the [setup guide's section 5]"
        "(../docs/hardware/rpi-zero-setup-guide.md#5-commissioning-at-the-indoor-unit) are right (the strips of "
        f"{pi_tx.hole} and {pi_rx.hole} about 3.3 V, those of {rx_core} and {tx_core} about 5 V)"
    ) in _folded(DEPLOY_README)
    assert "the strips of A3 and A4 about 3.3 V, those of J3 and H4 about 5 V" in _folded(DEPLOY_README)
    wiring: str = _folded(WIRING)
    assert (
        f"Try {other} only when the unit never answers the handshake at {default} although every meter check passed"
        in wiring
    )
    assert f"Public reports put the MSZ-GL family at {default}" in wiring
    assert (
        f"`{SPEC_BAUD_VARIABLE}={other}` in the file `{SPEC_SETTINGS_FILE}`, which its systemd unit, "
        f"`{SPEC_AGENT_SERVICE}`, reads at each start"
        in wiring
        and f"or `{SPEC_BAUD_OPTION} {other}` on its command line. Only {default} and {other} are accepted" in wiring
    )
    assert "`GET /api/health` reports the speed in use as `baudrate`" in wiring
    assert f"(9600 for indoor-unit families that answer only there: `{SPEC_BAUD_OPTION} {other}` or " in _folded(README)
    assert f"`{SPEC_BAUD_VARIABLE}={other}`)" in _folded(README)
    # The setup guide's section 6 says where the speed is read from, and the re-flashed Pi needs it again.
    assert (
        f"reads the optional file `{SPEC_SETTINGS_FILE}` at each start (`{SPEC_UNIT_SETTINGS_LINE}`), whose settings "
        "override its own." in _folded(SETUP)
    )
    assert "a re-flashed or replacement Pi starts at 2400 again, so set it again as [section 5]" in _folded(SETUP)


def test_documents_say_what_to_expect_around_the_speed_steps_and_when_to_stop() -> None:
    """A password for sudo, curl tried again, where to go on at 9600, and a unit silent at both speeds that ends it.

    Each sentence stands where the builder needs it: the password before the command that sets 9600; a curl that
    cannot connect yet after the wait; the way back to guide page 21 once the unit answers, before going back to 2400;
    the stop after the command that goes back.

    """
    for path in SPEED_DOCUMENTS:
        folded: str = _folded(path)
        neither: str = SPEC_SPEED_NEITHER.format(link=SPEC_SPEED_NEITHER_LINKS[path])
        for sentence in (SPEC_SPEED_SUDO, SPEC_SPEED_CANNOT_CONNECT, SPEC_SPEED_ANSWERS, neither):
            assert folded.count(sentence) == 1, (_where(path), sentence)
        assert folded.index(SPEC_SPEED_SUDO) < folded.index(SPEC_SPEED_9600), _where(path)
        assert (
            folded.index(SPEC_SPEED_WAIT)
            < folded.index(SPEC_SPEED_CANNOT_CONNECT)
            < folded.index(SPEC_SPEED_ANSWERS)
            < folded.index(SPEC_SPEED_2400)
            < folded.index(neither)
        ), _where(path)
    # The wiring reference's section on the comparison says the same, and cites the same section of the code README.
    checked: str = " ".join(
        _section(WIRING.read_text("utf-8"), "### How the signalling was checked", "### Where the agent still").split()
    )
    assert (
        "after the wiring checks and the 9600 setting, report it in an issue at "
        "<https://github.com/mxlei01/ac-control/issues>: that is when this project copies SwiCago's library into the "
        "repository, builds it there and ships it with its releases. The reference code's README, [Not copied: "
        "SwiCago/HeatPump](../references/code/README.md#not-copied-swicagoheatpump), says what that takes and what it "
        "would and would not change. Nothing more is tried at the bench." in checked
    )


def test_every_document_and_page_18_say_alike_what_follows_when_the_unit_answers_at_neither_speed(
    guide: ModuleType,
) -> None:
    """One phrasing: report it in an issue, which is when the library is copied in, and nothing more at the bench.

    The Markdown documents cite the reference code README's section on what that takes between the two sentences; the
    code README says it is that section; guide page 22 says the same in its own two sentences, without a citation.
    None hands the question back to a person any more.

    Args:
        guide: The guide generator, whose page 22 prints its own copy.

    """
    for path, (count, link) in SPEC_NEITHER_PLACES.items():
        said: str = f"{SPEC_NEITHER_CORE} {SPEC_NEITHER_CITATION.format(link=link)} {SPEC_NEITHER_STOP}"
        assert _folded(path).lower().count(said.lower()) == count, _where(path)
    code: str = _folded(CODE_README)
    assert f"{SPEC_NEITHER_CORE} {SPEC_NEITHER_CODE_README} {SPEC_NEITHER_STOP}".lower() in code.lower()
    assert code.index("## Not copied: SwiCago/HeatPump") < code.lower().index(SPEC_NEITHER_CORE.lower())
    page18: str = " ".join(text for kind, text in guide._speed_steps() if kind == "text")
    assert page18.count(f"{SPEC_NEITHER_PAGE18} {SPEC_NEITHER_STOP}") == 1
    for path in (*PROTOCOL_DOCUMENTS, GENERATOR):
        text: str = _folded(path).lower()
        assert "goes back to the owner" not in text and "goes back to the project's owner" not in text, path


def test_documents_say_the_red_note_applies_only_while_the_link_is_up() -> None:
    """The note is shown only with the link up; while it is down "unanswered" may list both readings, as expected."""
    setup: str = _folded(SETUP)
    assert 'The note is shown only while `"connected"` is true: the CN105 link is up' in setup
    assert (
        'While the link is down, `"unanswered"` may list both readings; that is expected, and the red-note entry '
        "below does not apply." in setup
    )
    assert setup.index('While the link is down, `"unanswered"` may list') < setup.index("**A red note on the card")
    assert (
        'The note, and a name in `state.unanswered`, mean this only while `"connected"` is true: while the link is '
        "down the list may hold both readings, which is expected, and the card shows the link's reason instead of the "
        "note." in _folded(WIRING)
    )


def _folded_index(text: str, sentence: str) -> int:
    """Find a sentence in a document whose lines may wrap it, as an index into the document's text.

    Args:
        text: The document.
        sentence: The sentence, with single spaces.

    Returns:
        The index in `text` of the sentence's first word, at the place where the whole sentence stands.

    """
    pattern: str = r"\s+".join(re.escape(word) for word in sentence.split())
    found: re.Match[str] | None = re.search(pattern, text)
    assert found is not None, sentence
    return found.start()


@pytest.mark.parametrize("path", PROTOCOL_DOCUMENTS, ids=_where)
def test_no_document_describes_the_drop_in_route_to_the_serial_speed(path: Path) -> None:
    """No sentence pairs a systemd drop-in with the serial speed; the speed is set in one file on the Pi.

    Args:
        path: The document.

    """
    sentences: list[str] = re.split(r"(?<=[.:;])\s", _folded(path))
    speed: tuple[str, ...] = ("baud", "9600", SPEC_BAUD_VARIABLE.lower(), "serial speed")
    paired: list[str] = [
        sentence
        for sentence in sentences
        if "drop-in" in sentence.lower() and any(word in sentence.lower() for word in speed)
    ]
    assert paired == []


def test_the_state_names_unanswered_readings_as_the_documents_say() -> None:
    """`ACState` has the field the documents name, and the documents give its refined meaning."""
    assert SPEC_UNANSWERED_FIELD in [item.name for item in dataclasses.fields(cn105.ACState)]
    assert tuple(cn105.READING_NAMES.values()) == SPEC_READING_NAMES
    assert SPEC_UNANSWERED_FIELD in cn105.ACState().to_dict()
    room, operating = SPEC_READING_NAMES
    wiring: str = _folded(WIRING)
    assert (
        f'`state.{SPEC_UNANSWERED_FIELD}` lists each reading (`"{room}"`, `"{operating}"`) whose value in the state is '
        "not the unit's answer to the agent's latest request for it: both are listed from start-up, a name comes off "
        "the list when its request is answered and goes back on when its request gets no valid reply, and a refresh "
        "that stops before it asks (no handshake reply, no settings reply, a serial error) leaves the list as it was."
    ) in wiring
    assert f"(the agent lists it in `state.{SPEC_UNANSWERED_FIELD}`)" in wiring
    # No red note means an answer only after a Refresh Status has asked.
    assert (
        "and after a Refresh Status a room temperature on the dashboard with no red note on the card means it answered "
        "the room-temperature request" in wiring
    )
    setup: str = _folded(SETUP)
    assert (
        f"Every state the agent returns carries `{SPEC_UNANSWERED_FIELD}`: the readings (`{room}`, `{operating}`) "
        "whose value in the state is not the unit's answer to the agent's latest request for it. Both are listed from "
        "start-up." in setup
    )
    assert "a refresh that stops before it asks (no handshake reply, no settings reply, a serial error) leaves" in setup
    # The agent's starting values, which the setup guide names.
    state: cn105.ACState = cn105.ACState()
    assert (state.room_temp, state.operating) == (SPEC_STARTING_ROOM, SPEC_STARTING_OPERATING)
    assert f"which is the agent's starting value ({SPEC_STARTING_ROOM:g}.0 °C, not running)" in setup
    code: str = _folded(CODE_README)
    assert f"names it in `state.{SPEC_UNANSWERED_FIELD}`; only the settings request (`0x02`) decides the link." in code
    assert "both from start-up until the unit answers them" in code
    # Only the settings request decides the link, in every document that says what a refresh asks.
    for path in (WIRING, CODE_README):
        assert "only the settings request (`0x02`) decides the link" in _folded(path).lower(), _where(path)


def test_the_agent_lists_both_readings_until_the_unit_answers_them(tmp_path: Path) -> None:
    """A fresh controller lists both readings, and a refresh that stops before it asks leaves the list as it was.

    The behaviour `docs/hardware/cn105-wiring.md` ("What the agent says to the unit") describes.

    Args:
        tmp_path: Per-test temporary directory, which holds no serial port.

    """
    controller: cn105.MitsubishiCN105 = cn105.MitsubishiCN105(serial_port=str(tmp_path / "no-such-port"))
    assert sorted(controller.state.to_dict()[SPEC_UNANSWERED_FIELD]) == sorted(SPEC_READING_NAMES)
    before: list[str] = list(controller.state.unanswered)
    # The port cannot be opened, so the refresh stops before it asks for anything.
    controller.poll_status()
    assert controller.state.connected is False
    assert controller.state.unanswered == before


def test_documents_describe_the_red_note_truthfully_and_let_the_builder_go_on() -> None:
    """The note's value is the last one stored or a placeholder; it is no wiring fault and is logged.

    The documents describe the WebUI's note without quoting it, but use its three phrases.

    """
    wiring: str = _folded(WIRING)
    setup: str = _folded(SETUP)
    for path, text in ((WIRING, wiring), (SETUP, setup)):
        assert SPEC_NOTE_VALUE in text, _where(path)
        assert "not a wiring fault" in text.lower(), _where(path)
        assert "the controller works without that reading" in text, _where(path)
        assert "A command that fails shows its own failure instead." in text, _where(path)
    assert (
        "a red note on the card says the indoor unit did not answer the room temperature (0x03) or the compressor "
        "status (0x06)" in setup.lower()
    )
    assert "its red note says which reading the unit did not answer" in wiring
    assert (
        "After any confirmed reply (a refresh, or a command that succeeded) whose state lists a reading, the WebUI "
        "shows a red note on the card that says which reading the unit did not answer" in wiring
    )
    assert (
        "After any confirmed reply (a Refresh Status, or a command that succeeded) whose state lists a reading, the "
        "WebUI shows a red note on the card that says which reading the unit did not answer" in setup
    )
    # The builder writes it in the check log and goes on.
    assert "write it in the check log on guide page 22 (troubleshooting and check log) and go on." in setup
    assert "write the note in the check log on guide page 22 (troubleshooting and check log) and go on." in wiring
    for path, text in ((WIRING, wiring), (SETUP, setup)):
        assert "with one you have written in the check log on guide page 22 (troubleshooting and check log" in text, (
            _where(path)
        )


@pytest.mark.parametrize("path", PROTOCOL_DOCUMENTS, ids=_where)
def test_documents_name_the_0x06_reading_compressor_status(path: Path) -> None:
    """The `0x06` reading has one name, "compressor status", wherever a document names it.

    Args:
        path: The document.

    """
    assert STATUS_WITHOUT_COMPRESSOR.findall(_folded(path)) == []


def test_documents_say_what_the_agent_does_after_and_before_a_command_in_plain_words() -> None:
    """What both references do after a command, the settings read first, the form a command takes."""
    wiring: str = _folded(WIRING)
    for sentence in (
        "`mitsi.py`, and SwiCago with its automatic updates on, judge success from what the unit then reports "
        "(SwiCago without them takes any `0x61` as success).",
        "Unlike `mitsi.py`, and SwiCago with its automatic updates, the agent never sends a command again by itself.",
        "If the agent has not read the unit's settings since it started, it reads them just before the command; if "
        "the unit does not answer, nothing is sent",
        "The POWER button always reads the settings first anyway.",
        "The agent writes each command in the form the unit's own replies show it uses",
        "and units running SwiCago-based controllers are expected to answer it;",
    ):
        assert sentence in wiring, sentence
    assert (
        "If the unit answers a command with its error code (`0xFF`, the first data byte of its `0x61` reply), the "
        "agent still reads the settings back" in _folded(SETUP)
    )
    assert (
        "the info requests and every command that changes a setting, except a half-degree temperature on a unit that "
        "works in whole degrees, which it sends as `mitsi.py` does." in _folded(README)
    )


def test_what_only_a_real_unit_can_settle_starts_with_whether_it_obeys_at_all() -> None:
    """The first point is whether the unit obeys at all; the setpoint form and the captures' layout are named too."""
    part: str = _section(WIRING.read_text("utf-8"), "### What only a real unit can settle", "At commissioning,")
    titles: list[str] = re.findall(r"^- \*\*(.+?)\*\*", part, re.MULTILINE)
    assert titles[0] == "Whether the unit obeys at all."
    assert titles == [
        "Whether the unit obeys at all.",
        "Pacing and read-back.",
        "Reply time and reconnecting.",
        "The `0x06` and `0x03` requests.",
        "The wide vane.",
        "The first data byte of a `0x61` reply.",
        "The setpoint form, and half degrees on a unit in one-byte temperature mode.",
        "The serial speed.",
        "The pin markings.",
    ]
    folded: str = " ".join(part.split())
    for phrase in (
        "Whether the MSZ-GL06NA-U2 answers the handshake and acts on power, mode, temperature, fan and vane commands, "
        "and whether its replies use the layout of the public captures",
        "no public report found names a -U2",
        "Which setpoint form the unit reports (data byte 11 with bit `0x80`, or the one-byte form only).",
        "Whether the MSZ-GL answers the compressor-status request (`0x06`) and the room-temperature request (`0x03`).",
        # The service manual draws the -U2's control board with a 1 beside CN105 (page 39); whether a real board
        # prints it is for the unit to show.
        "- **The pin markings.** Whether a real MSZ-GL06NA-U2 control board prints the 1 beside CN105 that the "
        "service manual's drawing shows (page 39), and which end of the `PAP-05V-S` housing is then cavity 1.",
    ):
        assert phrase in folded, phrase


class _FakeController:
    """A stand-in for the agent's CN105 controller whose command ends with a chosen outcome."""

    def __init__(self, outcome: Exception | None) -> None:
        """Keep the outcome.

        Args:
            outcome: The exception the command raises, or None for a command the read-back shows.

        """
        self.outcome: Exception | None = outcome
        self.state: cn105.ACState = cn105.ACState()

    def apply_settings(self, **_: Any) -> cn105.ACState:
        """End a settings command with the chosen outcome.

        Args:
            **_: The settings.

        Returns:
            The state, when the outcome is success.

        Raises:
            Exception: The chosen outcome.

        """
        if self.outcome is not None:
            raise self.outcome
        return self.state

    def toggle_power(self) -> cn105.ACState:
        """End a toggle with the chosen outcome.

        Returns:
            The state, when the outcome is success.

        """
        return self.apply_settings()


class _FakeRuntime:
    """A stand-in for the agent's runtime: the controller and the payload the handler sends back."""

    def __init__(self, outcome: Exception | None) -> None:
        """Make the controller.

        Args:
            outcome: The command's outcome.

        """
        self.cn105: _FakeController = _FakeController(outcome)

    def get_payload(self, refresh: bool = False) -> dict[str, Any]:
        """Return the state as the agent's payload carries it.

        Args:
            refresh: Ignored.

        Returns:
            The payload.

        """
        return {"state": self.cn105.state.to_dict(), "refresh": refresh}


def _status_of(path: str, outcome: Exception | None) -> int:
    """Send one command through the agent's own request handler and return the HTTP status it answers with.

    Args:
        path: `/api/state` or `/api/toggle`.
        outcome: How the command ends.

    Returns:
        The status code.

    """
    handler_class: type = server.make_handler(cast(Any, _FakeRuntime(outcome)))
    handler: Any = object.__new__(handler_class)
    sent: list[int] = []
    handler._send_json = lambda status, data: sent.append(int(status))
    handler._handle_post(path, {"mode": "COOL"})
    assert len(sent) == 1
    return sent[0]


@pytest.mark.parametrize("path", ["/api/state", "/api/toggle"])
def test_the_agent_answers_each_command_outcome_with_the_code_the_documents_give(path: str) -> None:
    """Shown by the read-back 200, acknowledged but not shown 202, error code not shown 502, not sent 503.

    Args:
        path: The command's endpoint.

    """
    assert (HTTPStatus.OK, HTTPStatus.ACCEPTED, HTTPStatus.BAD_GATEWAY, HTTPStatus.SERVICE_UNAVAILABLE) == (
        SPEC_APPLIED,
        SPEC_UNCONFIRMED,
        SPEC_ERROR_ANSWER,
        SPEC_NOT_SENT,
    )
    assert _status_of(path, None) == SPEC_APPLIED
    assert _status_of(path, cn105.CN105UnconfirmedError("not shown", {"mode": "COOL"})) == SPEC_UNCONFIRMED
    assert _status_of(path, cn105.CN105CommandRejectedError("0xFF and not shown")) == SPEC_ERROR_ANSWER
    assert _status_of(path, cn105.CN105LinkError("not sent")) == SPEC_NOT_SENT


def test_documents_give_the_code_of_each_command_outcome() -> None:
    """The wiring reference, the setup guide and the code README give each outcome its code, in the same words."""
    wiring: str = _folded(WIRING)
    for sentence in (
        f"- HTTP {SPEC_APPLIED} when the read-back shows every requested value.",
        f"- HTTP {SPEC_UNCONFIRMED}, applied but not confirmed, when the unit acknowledged the command (`0x61`) but "
        "the read-back does not show it",
        "is read back like any other answer: "
        f"HTTP {SPEC_APPLIED} when the read-back shows every requested value, with the code logged as a warning, and "
        f"HTTP {SPEC_ERROR_ANSWER} otherwise, with the code and what the read-back showed, or that it was not "
        "answered.",
        f"- HTTP {SPEC_NOT_SENT} when the command was not sent or not acknowledged: the serial port cannot be used, "
        "the unit does not answer the handshake, it has never shown its settings and does not answer the settings "
        "request before the first command, or it does not answer the command.",
        f'nothing is sent: the caller gets HTTP {SPEC_NOT_SENT}, "command not sent".',
    ):
        assert sentence in wiring, sentence
    setup: str = _folded(SETUP)
    for sentence in (
        f"A command gets HTTP {SPEC_NOT_SENT} when it is not sent (the UART is unavailable, the unit does not answer "
        "the handshake, or it has never shown its settings and does not answer the settings request the agent sends "
        "before its first command) or the indoor unit does not acknowledge it.",
        f"the agent still reads the settings back, as after any other answer: HTTP {SPEC_APPLIED} when the settings "
        f"then show it, HTTP {SPEC_ERROR_ANSWER} with the code and what the read-back showed, or that it was not "
        "answered, when they do not.",
        f"the agent answers HTTP {SPEC_UNCONFIRMED} with `applied: true`, `confirmed: false`",
    ):
        assert sentence in setup, sentence
    code: str = _folded(CODE_README)
    assert f"reports an error (HTTP {SPEC_ERROR_ANSWER}) only when the read-back does not show the command" in code
    assert f"sends nothing without it (HTTP {SPEC_NOT_SENT})" in code


@pytest.mark.parametrize("path", PROTOCOL_DOCUMENTS, ids=_where)
def test_no_document_keeps_a_protocol_statement_that_version_0_1_6_made_wrong(path: Path) -> None:
    """The flag that was not kept, both temperature forms at once, 2400 only, 0xFF as a rejection, and the like.

    Args:
        path: The document.

    """
    text: str = _folded(path).lower()
    assert [phrase for phrase in RETIRED_PROTOCOL_STATEMENTS if phrase in text] == []


def _recorded_totals_sentence() -> str:
    """Write the totals of the recorded data as the documents give them.

    Returns:
        Such as `5906 set-frame cases, ..., 21 connect cases and 6 info requests`.

    """
    parts: list[str] = [f"{total} {subject}" for total, subject in SPEC_RECORDED_TOTALS]
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def test_documents_say_how_the_signalling_was_checked_against_swicagos_library() -> None:
    """The method, the totals, where the record lives, the project's rule, the result and what it does not prove."""
    totals: str = _recorded_totals_sentence()
    assert totals.startswith("5906 set-frame cases, 3199 reply streams, ")
    ((run_connect, _),) = [item for item in SPEC_RECORDED_TOTALS if item[1] == "connect cases"]
    ((kept_connect, _),) = [item for item in SPEC_KEPT_TOTALS if item[1] == "connect cases"]
    assert run_connect - SPEC_CONNECT_LEFT_OUT == kept_connect
    left_out: str = f"the {SPEC_CONNECT_LEFT_OUT} connect cases that differ only in how late the unit answers"
    assert f"every one of those cases but {left_out} (so {kept_connect} connect cases are kept)" in _folded(WIRING)
    assert f"all but {left_out}" in _folded(CODE_README)
    for path in (WIRING, CODE_README):
        text: str = _folded(path)
        assert totals in text, _where(path)
        assert "`tests/data/swicago/`" in text, _where(path)
        assert "`tests/pi_standalone/test_cn105_swicago_recorded.py`" in text, _where(path)
        assert "commit `dc898d5`" in text, _where(path)
        assert "outside this repository" in text, _where(path)
    wiring: str = _folded(WIRING)
    for sentence in (
        "This project's rule, set on 2026-12-04, is that SwiCago's code is copied into this repository, built here and "
        "shipped with the releases only if the signalling does not work without it. This comparison found that the "
        "agent already sends SwiCago's bytes, so nothing calls for SwiCago's code yet, and it stays out.",
        "The first real proof is commissioning on the target unit, guide page 21 (commission, then close the lid and "
        "fix the case).",
        "It compares the agent with SwiCago's library and a simulated unit, not with a real one",
        "the wide vane on a unit with or without the `0x80` flag, the agent puts the same bytes on the wire as "
        "SwiCago's library, and both decode every value of every table alike.",
        "Nothing in this project has talked to a real indoor unit yet.",
    ):
        assert sentence in wiring, sentence
    code: str = _folded(CODE_README)
    # The code README states the rule as the project's, as the wiring reference does; and what is undecided about the
    # agent's decoding is left open, not to a person.
    assert (
        "This project's rule, set on 2026-12-04, is that SwiCago's library is to be copied into this repository, built "
        "here and shipped with the releases only if the signalling does not work without it." in code
    )
    assert "with a high nibble of 0 or 8) is left open: no real unit has been seen to send any of these bytes." in code
    for path, sentence in (
        (CODE_README, f"The {SPEC_COMPARISON_RESULT}, and it stays out."),
        (WIRING, f"This {SPEC_COMPARISON_RESULT}, and it stays out."),
        (README, f"and the {SPEC_COMPARISON_RESULT}."),
    ):
        assert sentence in _folded(path), _where(path)
    assert "the first real proof is commissioning on the target unit." in code
    for path in (WIRING, CODE_README, README):
        text: str = _folded(path)
        assert "This holds until commissioning" in text, _where(path)
        assert (
            "if the unit does not answer the agent there, after the wiring checks and the 9600 setting, report it in "
            "an issue at <https://github.com/mxlei01/ac-control/issues>: that is when this project copies swicago's "
            "library into the repository, builds it there and ships it with its releases." in text.lower()
        ), _where(path)
        assert (
            "Copying SwiCago's code in would not by itself change the bytes the agent sends for the dashboard's "
            "commands, apart from the few differences" in text
        ), _where(path)
        assert "the serial speed above all." in text, _where(path)
    # Said without a version: a first public release has no earlier versions to point at.
    for path in (WIRING, CODE_README):
        text = _folded(path)
        assert "The agent closes five of them in this project's own code" in text, _where(path)
        assert (
            "makes the sixth, the serial speed, a setting: SwiCago tries 9600 by itself; the agent must be set to it."
            in (text)
        ), _where(path)
    # The text on what copying it in would ask is a paragraph of its own.
    assert "\n\nCopying it in would ask for this" in CODE_README.read_text("utf-8")
    # The code README is wrapped by hand at about 100 characters: no line of its prose is much longer, but a line
    # that is one link and the rows of its tables.
    long_lines: list[str] = [
        line
        for line in CODE_README.read_text("utf-8").splitlines()
        if len(line) > SPEC_CODE_README_WIDTH and not line.startswith(("|", "["))
    ]
    assert long_lines == []
    readme: str = _folded(README)
    assert "SwiCago's code is not in this repository: it would be copied in only if the signalling did not work " in (
        readme
    )
    assert "Nothing has yet talked to a real indoor unit; commissioning is the first real proof." in readme
    for path in (README, DOCS_README):
        assert "`tests/data/swicago/`" in path.read_text("utf-8"), _where(path)


def _slugs(markdown: str) -> set[str]:
    """Return the anchors GitHub gives a Markdown file's headings.

    Args:
        markdown: The file's text.

    Returns:
        Each heading's anchor: lower case, without punctuation, spaces as hyphens, repeats numbered.

    """
    prose: str = re.sub(r"^```.*?^```$", "", markdown, flags=re.DOTALL | re.MULTILINE)
    seen: dict[str, int] = {}
    found: set[str] = set()
    for heading in re.findall(r"^#{1,6} (.+)$", prose, flags=re.MULTILINE):
        slug: str = re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
        count: int = seen.get(slug, 0)
        seen[slug] = count + 1
        found.add(slug if count == 0 else f"{slug}-{count}")
    return found


def test_every_link_to_a_part_of_a_document_finds_its_heading() -> None:
    """Each relative link with an anchor (`cn105-wiring.md#where-the-agent-still-differs-...`) names a real heading."""
    checked: list[str] = []
    for path in (*PROTOCOL_DOCUMENTS, CASE_README):
        prose: str = re.sub(r"^```.*?^```$", "", path.read_text("utf-8"), flags=re.DOTALL | re.MULTILINE)
        for target in re.findall(r"\]\(([^)\s]+)\)", prose):
            if re.match(r"[a-z]+:", target) or "#" not in target:
                continue
            file_part, anchor = target.split("#", 1)
            destination: Path = (path.parent / file_part).resolve() if file_part else path
            if destination.suffix != ".md":
                continue
            assert destination.exists(), (_where(path), target)
            assert anchor in _slugs(destination.read_text("utf-8")), (_where(path), target)
            checked.append(target)
    assert "../../hardware/cn105-wiring.md#where-the-agent-still-differs-from-swicagos-library" in checked
    assert "./rpi-zero-setup-guide.md#5-commissioning-at-the-indoor-unit" in checked
    assert len(checked) >= 25, len(checked)


def _stated_total(readme: str, total: int, subject: str) -> bool:
    """Say whether the data's README gives a total for a subject: on one line, the subject and the number.

    Args:
        readme: The README's text.
        total: The number, written in figures (with or without a thousands separator) or, when small, in words.
        subject: One of `RECORDED_SUBJECTS`.

    Returns:
        True when some line holds both.

    """
    patterns: list[str] = [rf"(?<![\w.]){total}(?!\w)"]
    if total >= 1000:
        patterns.append(rf"(?<![\w.]){total // 1000}[, ]{total % 1000:03d}(?!\w)")
    if total in NUMBER_WORDS:
        patterns.append(rf"\b{NUMBER_WORDS[total]}\b")
    for line in readme.lower().splitlines():
        if re.search(RECORDED_SUBJECTS[subject], line) and any(re.search(pattern, line) for pattern in patterns):
            return True
    return False


def test_the_recorded_data_holds_the_totals_the_documents_give() -> None:
    """The README of `tests/data/swicago/` gives each total the record keeps and the connect cases it leaves out.

    A missing README fails here: the notices and the documents rely on what it states about the data.

    """
    readme_path: Path = SWICAGO_DATA / "README.md"
    assert readme_path.exists(), (
        "tests/data/swicago/README.md is missing. It must state that the folder holds data recorded from "
        "SwiCago/HeatPump's library, not code; the library's commit and its licence statements; how the frames and "
        "values were recorded, and that the harness that ran the library is not part of this repository; what each "
        "file holds and what was left out; and the totals the documents give"
    )
    readme: str = readme_path.read_text("utf-8")
    expected: tuple[tuple[int, str], ...] = (*SPEC_KEPT_TOTALS, (SPEC_CONNECT_LEFT_OUT, "connect cases"))
    missing: list[str] = [
        f"{total} {subject}" for total, subject in expected if not _stated_total(readme, total, subject)
    ]
    assert missing == [], (
        "the documents (cn105-wiring.md, docs/references/code/README.md) give these totals of the recorded data, but "
        f"tests/data/swicago/README.md does not: {missing}"
    )
    # Each file also has comment lines, so the table's counts are of its data lines, not of what `wc -l` gives.
    assert "| File | Data lines | Bytes | What each line holds |" in readme.splitlines()
    assert SWICAGO_TEST.exists()


# What the documents say about their sources, true of the pages as they stand: checked on 2026-12-04 against the live
# pages and the datasheet DigiKey links, and the forum thread against its feed that day and against a copy of the
# thread's page on 2026-12-10. MiniSplitPi's sentence on the 12 V pin in full, each build's own reason for leaving the
# 5 V pin alone, the LED's figures each with the source that gives it, what the forum posts say (one member's plan in
# post #9 and its correction in post #10, with no reason given and no outcome), and the contacts' two DigiKey numbers.
SOURCE_STATEMENTS: tuple[tuple[Path, str], ...] = (
    (
        WIRING,
        '"Although the 5V could possibly be used to power the Pi, in an abundance of caution the 12V was used instead '
        'along with a buck converter to step down the voltage to the Pi required 5V."',
    ),
    (
        WIRING,
        "Both builds that ran a Raspberry Pi from CN105 took its power from the 12 V pin, not the 5 V pin. MiniSplitPi "
        'did so "in an abundance of caution". Hadley Rich, on his two Pi 2 controllers, did so because, in his words, '
        '"I wasn\'t sure how much I could draw from that". One community project warns that some units supply only '
        "limited current on the 5 V pin.",
    ),
    (
        WIRING,
        "The 2 mm and the guide's iron setting are ordinary practice, not figures from the datasheet. The datasheet "
        "gives only a rating for dipping the leads in solder: 260 °C for 5 s, with the solder no closer than 1.6 mm to "
        "the body.",
    ),
    (
        WIRING,
        "The datasheet's drawing gives at most 8.89 mm from the underside of the rim to the tip, so the tip is at most "
        "10.89 mm above the board, 12.11 mm under the lid. DigiKey's page gives the same height (\"Height (Max) "
        '8.89mm") and does not say where it is measured from. The rim, the lead spacing, the height, the flat and the '
        "quotation come from the datasheet, which is a Fairchild Semiconductor document, not an Everlight one.",
    ),
    (WIRING, "This is how the agent talks to the unit, in the order a conversation runs."),
    (WIRING, "Every difference the comparison found that remains: what SwiCago's library does,"),
    (WIRING, "Room temperatures below 0 °C, in the 0.5 °C byte, read alike."),
    # MiniSplitPi's author by the name the notices and the author's own licence give; CasualHacker's post by the date
    # its live page shows, with the archived copy's.
    (
        README,
        "[MiniSplitPi](https://www.zakon.org/robert/projects/MiniSplitPi/) by Robert H'obbes' Zakon ([archived copy]",
    ),
    (
        DOCS_README,
        "- **CasualHacker**, a post by Tim Newsome dated 24 October 2017 (the archived copy shows 23 October): the PA "
        "housing,",
    ),
    (
        DOCS_README,
        'The datasheet DigiKey links for the MV5754A is a Fairchild Semiconductor document ("© 2000 Fairchild '
        'Semiconductor Corporation"), not an Everlight one.',
    ),
    (
        DOCS_README,
        "Its drawing gives the 5.84 mm rim, the 2.54 mm lead spacing and the height: at most 8.89 mm from the "
        "underside of the rim to the tip. Its table gives the 24° viewing angle. It says that the flat of the rim "
        'marks the cathode. DigiKey\'s page gives the same height and angle ("Height (Max) 8.89mm", "Viewing Angle '
        '24°") and does not say where the height is measured from.',
    ),
    (
        DOCS_README,
        "- **Let's Control It**, the forum thread \"P093 - Mitsubishi Heat Pump plugin\": one member's report. In post "
        "#9 (1 May 2020) TungstenE2 plans to take the cables of a JST-PH lead set and put them into PA housings "
        '(`PAP-05V-S`); post #10 (4 May 2020) corrects that, "as the cable did not fit the connector", and links '
        "loose SPHD contacts instead. The thread gives no reason and does not say how the contacts turned out. [The "
        "thread]",
    ),
    (
        WIRING,
        '- **Let\'s Control It, P093**: in the forum thread "P093 - Mitsubishi Heat Pump plugin", TungstenE2 plans in '
        "post #9 (1 May 2020) to take the cables of a preterminated JST-PH lead set and put them into PA housings "
        '(`PAP-05V-S`), and corrects that in post #10 (4 May 2020), "as the cable did not fit the connector", linking '
        "loose SPHD contacts instead. It is one member's report: the thread gives no reason and does not say how the "
        "contacts turned out. This build takes it as a warning, and crimps PA contacts or uses factory-crimped PA "
        "leads. [The thread]",
    ),
    (DOCS_README, "The Internet Archive has no copy of this thread (checked on 2026-12-10)."),
    (
        DOCS_README,
        "This build draws on three community pages (two write-ups and a forum thread), and the documents take part "
        "data from the product pages and makers' documents of six parts.",
    ),
    (DOCS_README, "### The three community pages - **MiniSplitPi**"),
    (WIRING, "The Internet Archive has no copy of this thread (checked on 2026-12-10)."),
    (DOCS_README, 'The schematic is at the end of its "Hardware" section.'),
    (WIRING, 'The schematic is at the end of its "Hardware" section.'),
    (CASE_README, 'in the photograph at the top of its write-up and underneath it in the one captioned "Below-mounted'),
    (DOCS_README, 'and the one captioned "Below-mounted MiniSplitPi" show the case fixed to the outside'),
    (WIRING, 'and the one captioned "Below-mounted MiniSplitPi" show the case fixed to the outside'),
    (WIRING, "The cable's jacket is gray in Tensility's drawing."),
    (DOCS_README, "DigiKey's page sells them today as a strip of 100 (`455-1313-100-ND`)."),
    (DOCS_README, "it shows the cut-tape number that was ordered, `455-1313-1-ND`."),
)
# Statements the sources do not bear out, or that pointed at printed pages: no document may keep them (whitespace
# folded, compared in lower case). The cut quotation ends inside its quotation marks at "a buck converter.". The forum
# posts do not report that JST-PH leads did not fit: post #9 states a plan and post #10 says "the cable did not fit the
# connector", naming neither series. No behaviour is dated by a version a first public release does not have, the
# author's name is not cut short, and the post's date is not the archived copy's alone.
RETIRED_SOURCE_STATEMENTS: tuple[str, ...] = (
    "because nobody knew how much it could supply",
    "explain why ph contacts",
    "not everlight's figure",
    'along with a buck converter."',
    "this is version 0.1.6,",
    "remains in version 0.1.6",
    "since version 0.1.6",
    "version 0.1.6 closed",
    "with a gray four-core tensility",
    "report that jst-ph leads did not fit",
    "report that preterminated jst-ph leads did not fit",
    "where jst-ph leads did not fit",
    "by robert zakon",
    "tim newsome of 23 october 2017",
)


@pytest.mark.parametrize(("path", "statement"), SOURCE_STATEMENTS, ids=[_where(path) for path, _ in SOURCE_STATEMENTS])
def test_documents_say_what_their_sources_say(path: Path, statement: str) -> None:
    """Each statement about a source stands in its document, whitespace folded.

    Args:
        path: The document.
        statement: The text it must hold.

    """
    assert statement in _folded(path)


@pytest.mark.parametrize(
    "path",
    (
        *DOCUMENTS,
        CASE_README,
        REPO_ROOT / "THIRD-PARTY-NOTICES.md",
        REPO_ROOT / "docs" / "references" / "code" / "README.md",
    ),
    ids=_where,
)
def test_no_document_keeps_a_statement_its_source_does_not_bear_out(path: Path) -> None:
    """No reason a source did not give, no cut quotation, no publisher the datasheet does not name.

    Args:
        path: The document.

    """
    text: str = _folded(path).lower()
    assert [phrase for phrase in RETIRED_SOURCE_STATEMENTS if phrase in text] == []


# The forum member the documents name: the thread's page shows a user name and nothing about the person, so no text
# gives the member a gendered pronoun. Markdown is read by paragraph and list item, any other text line by line.
FORUM_MEMBER: str = "TungstenE2"
GENDERED_PRONOUN: re.Pattern[str] = re.compile(r"\b(?:he|him|his|himself|she|her|hers|herself)\b", re.IGNORECASE)
MARKDOWN_PARTS: re.Pattern[str] = re.compile(r"\n\s*\n|\n(?=\s*(?:[-*]|\d+\.) )")


def forum_member_pronouns(text: str, markdown: bool) -> list[str]:
    """Find the gendered pronouns in each paragraph, list item or line of a text that names the forum member.

    Args:
        text: The text.
        markdown: Whether the text is Markdown, read by paragraph and list item; otherwise it is read line by line.

    Returns:
        The pronouns found, in order.

    """
    parts: list[str] = MARKDOWN_PARTS.split(text) if markdown else text.splitlines()
    return [found for part in parts if FORUM_MEMBER in part for found in GENDERED_PRONOUN.findall(part)]


@pytest.mark.parametrize(
    ("text", "markdown", "found"),
    [
        ("In post #9 TungstenE2 plans to take the cables of a lead set and put them into PA housings.", True, []),
        ("- TungstenE2 corrects that in post #10, where his cable did not fit.", True, ["his"]),
        (
            "- TungstenE2 plans it in post #9,\n  and He corrects it in post #10.\n- Hadley Rich, in his words",
            True,
            ["He"],
        ),
        ("TungstenE2 says the cable did not fit her housing.\nShe then links contacts.", False, ["her"]),
        ("Hadley Rich, in his words.\n\nTungstenE2 plans it.", True, []),
        ("The thread: TungstenE2 and HERSELF.", False, ["HERSELF"]),
        ("TungstenE2 plans the change; the other housing holds them.", False, []),
    ],
)
def test_the_pronoun_search_reads_the_parts_that_name_the_forum_member(
    text: str, markdown: bool, found: list[str]
) -> None:
    """A pronoun counts in a paragraph, list item or line that names the member, and nowhere else.

    Args:
        text: A probe text.
        markdown: Whether it is read as Markdown.
        found: The pronouns the search must report.

    """
    assert forum_member_pronouns(text, markdown) == found


def test_no_text_gives_the_forum_member_a_pronoun() -> None:
    """The documents name TungstenE2 by the user name alone, wherever the forum posts are described.

    This file holds the probes above and is left out.

    """
    naming: list[str] = []
    found: list[str] = []
    for path, text in text_files():
        if FORUM_MEMBER not in text or path == Path(__file__).resolve():
            continue
        naming.append(path.relative_to(REPO_ROOT).as_posix())
        found += [f"{_where(path)}: {pronoun}" for pronoun in forum_member_pronouns(text, path.suffix == ".md")]
    assert {"docs/README.md", "docs/hardware/cn105-wiring.md"} <= set(naming)
    assert found == []


# The README is the project's front page: its title says what the project is, and the package says the same.
SPEC_README_TITLE: str = "# ac-control: a CN105 controller for Mitsubishi Electric indoor units"
SPEC_PACKAGE_DESCRIPTION: str = (
    "A CN105 controller for Mitsubishi Electric indoor units: Raspberry Pi Zero 2 W nodes and a single-worker "
    "Django + SQLite WebUI."
)
# The order of the README's sections, from its title: trying the software comes right after the state of things, and
# contributing right before the licence.
SPEC_README_SECTIONS: tuple[str, ...] = (
    "## The state of things",
    "## Try the software without hardware",
    "## Building a controller",
    "## The software",
    "## Repository layout",
    "## Building the documents and the case",
    "## Using `ac-control` from your private `ac-control-home` repository",
    "## Common `Makefile` commands (`ac-control`)",
    "## Contributing",
    "## Licence",
)
# Every command of "Try the software without hardware", in order: each was run in a fresh clone of the branch, but
# the clone's address, which needs the public repository.
SPEC_TRY_COMMANDS: str = (
    "```bash\ngit clone https://github.com/mxlei01/ac-control.git\ncd ac-control\nuv sync\nmake dev\n```"
)
SPEC_TRY_STEPS: tuple[str, ...] = (
    "Open <http://127.0.0.1:8000> and press **Refresh Status**: both cards show **Simulated: not a real AC**,",
    "In a second terminal, in the same folder, `make smoke` checks the dashboard, its JavaScript and the overview API.",
    "Stop the server with Ctrl+C. `make all` formats and lints the code, checks its types and runs the tests.",
)
SPEC_CONTRIBUTING: tuple[str, ...] = (
    "- Open an issue first. Every commit subject and pull-request title starts with `Issue #N: ` and that issue's "
    "number; [`commit-convention.yml`](.github/workflows/commit-convention.yml) fails the check otherwise.",
    "- Run `make all && make bandit` before you push. CI runs the same checks, builds the package, installs the "
    "starter home service on Ubuntu and runs the Pi agent's tests on Python 3.11 and 3.13.",
    "- The two PDFs and the case files are generated. Change `generate_guide_pdf.py`, `bill-of-materials.csv` or the "
    "scripts in `enclosure/`, rebuild with the `make` targets listed above and commit the output with the change; the "
    "tests compare each committed PDF with a fresh build.",
    "- Tests type the values they expect as literals; never work an expected value out with the code under test.",
    "- Notes for coding agents (`AGENTS.md`, `CLAUDE.md`) are ignored on purpose; keep them out of commits.",
)
# Entries the README's repository layout must name, with the folder they are in: those it once left out.
SPEC_LAYOUT_ENTRIES: tuple[str, ...] = (
    ".gitattributes",
    ".gitignore",
    "uv.lock",
    ".github/ISSUE_TEMPLATE/",
    ".github/workflows/ci.yml",
    "tests/test_guide_model.py",
    "tests/test_guide_drawings.py",
    "tests/test_guide_lid.py",
    "tests/test_guide_document.py",
    "tests/pdf_support.py",
    "tests/mitsi_support.py",
    "enclosure/generate_shell.py",
)
SPEC_SHELL_LINE: str = "generate_shell.py          # the Blender mesh helpers the case scripts import"
# A line of the layout's tree: the guides that show its depth, then the entry, then two spaces and `#` before a note.
LAYOUT_LINE: re.Pattern[str] = re.compile(r"^((?:│   |    )*)[├└]── (.+?)(?:\s{2,}#.*)?$")


def readme_layout() -> list[str]:
    """Read the README's repository layout into the paths it names, from the repository's top folder.

    An entry may name a path through folders (`src/ac_control/`), list several names with commas, or hold a `*`.

    Returns:
        Each path as the tree names it, a folder with its trailing slash.

    """
    block: str = readme_section("## Repository layout").split("```text\n", 1)[1].split("\n```", 1)[0]
    lines: list[str] = block.splitlines()
    assert lines[0] == "ac-control/"
    folders: list[str] = []
    paths: list[str] = []
    for line in lines[1:]:
        found: re.Match[str] | None = LAYOUT_LINE.match(line)
        assert found is not None, line
        depth: int = len(found.group(1)) // 4
        del folders[depth:]
        for name in found.group(2).split(", "):
            path: str = "".join(folders) + name
            paths.append(path)
        if found.group(2).endswith("/"):
            folders.append(found.group(2))
    return paths


@pytest.mark.parametrize(
    ("block", "paths"),
    [
        (
            "ac-control/\n├── a/b/\n│   ├── c.py, d_*.py   # note\n│   └── e/\n│       └── f.md\n└── g.txt  # # x",
            ["a/b/", "a/b/c.py", "a/b/d_*.py", "a/b/e/", "a/b/e/f.md", "g.txt"],
        ),
    ],
)
def test_the_layout_reader_follows_the_trees_depth_and_its_lists(
    block: str, paths: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Folders nest by depth, commas list several names, and a note after two spaces and `#` is dropped.

    Args:
        block: A probe tree.
        paths: The paths it names.
        monkeypatch: Swaps the README's section for the probe.

    """
    monkeypatch.setattr(
        sys.modules[__name__], "readme_section", lambda heading: f"{heading}\n\n```text\n{block}\n```\n"
    )
    assert readme_layout() == paths


def test_the_readme_and_the_package_say_what_the_project_is() -> None:
    """The README's first line is its title, and the package metadata's description says the same thing."""
    assert README.read_text("utf-8").splitlines()[0] == SPEC_README_TITLE
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        assert tomllib.load(handle)["project"]["description"] == SPEC_PACKAGE_DESCRIPTION


def test_the_readmes_sections_come_in_their_order() -> None:
    """Trying the software follows the state of things; contributing comes right before the licence."""
    headings: list[str] = [line for line in README.read_text("utf-8").splitlines() if line.startswith("## ")]
    assert tuple(headings) == SPEC_README_SECTIONS


def test_the_readme_says_how_to_try_the_software_without_hardware() -> None:
    """The section gives the commands that were run in a fresh clone, then what to open, check and run next."""
    section: str = readme_section("## Try the software without hardware")
    assert SPEC_TRY_COMMANDS in section
    folded: str = " ".join(section.split())
    assert [step for step in SPEC_TRY_STEPS if step not in folded] == []
    assert "`make smoke`" in section and "smoke:" in (REPO_ROOT / "Makefile").read_text("utf-8")


def test_the_readme_says_how_to_contribute() -> None:
    """The section's five points, word for word, and nothing else in it but its heading."""
    section: str = readme_section("## Contributing")
    lines: list[str] = [line for line in section.splitlines() if line and line != "---"]
    assert lines == ["## Contributing", *SPEC_CONTRIBUTING]


def test_the_readmes_layout_names_only_what_is_there_and_what_it_once_left_out() -> None:
    """Every path of the layout is in the repository, and the entries it once left out are in it.

    The repository's files are the walker's (`repository_files`), not whatever lies on disk: an environment, build
    output or agent notes that a working folder has do not count. A folder counts when a file lies in it, and a `*`
    must match at least one file.

    """
    tracked: set[str] = {path.relative_to(REPO_ROOT).as_posix() for path in repository_files()}
    paths: list[str] = readme_layout()
    missing: list[str] = [
        path
        for path in paths
        if path not in tracked
        and not (path.endswith("/") and any(name.startswith(path) for name in tracked))
        and not any(fnmatchcase(name, path) for name in tracked)
    ]
    assert missing == []
    assert [entry for entry in SPEC_LAYOUT_ENTRIES if entry not in paths] == []
    assert SPEC_SHELL_LINE in readme_section("## Repository layout")
