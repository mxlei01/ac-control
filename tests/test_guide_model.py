"""Check the facts the guide's data model adds for powered readings, the Pi's pins and its cross-references.

The specification's values (the empty holes a probe rests in, the parts that cover holes, the three pin checks, the
steps of installing) are typed here as literals and never imported from the generator. Where a page works a number out
of the model (a step, a box or a check key), the test changes the model and requires the page to follow.

"""

from __future__ import annotations

import itertools
import math
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.guide_support import CanvasRecorder, load_generator, record_page

# Specification section 4, "Probing a powered board": the empty holes of each strip a powered reading uses.
SPEC_SEATS: dict[str, tuple[str, ...]] = {
    "BUCK.Vin": ("A12", "B12"),
    "BUCK.5V": ("B11", "C11"),
    "LLC.GND_LV": ("A6", "C6"),
    "LLC.HV": ("G5", "H5", "I5"),
    "LLC.LV": ("B5", "C5"),
}
# Specification section 2's map: the holes marked x, covered by a part (left empty).
SPEC_COVERED: frozenset[str] = frozenset(
    {f"E{row}" for row in range(3, 9)}
    | {f"{column}{row}" for column in "DFGHI" for row in range(10, 14)}
    | {f"J{row}" for row in range(10, 15)}
    | {"G15", "G16", "I15", "I16"}
)
# The link lies flat along column B from B6 to B10; the map leaves the holes under it unmarked.
LINK_COVERS: frozenset[str] = frozenset({"B7", "B8", "B9"})
# Specification section 8, step 5: (strip hole, the wire's pin, the free pin of the same kind, what both carry).
SPEC_PIN_CHECKS: tuple[tuple[str, int, int, str], ...] = (
    ("A11", 4, 2, "5 V"),
    ("A5", 1, 17, "3.3 V"),
    ("A10", 6, 14, "ground"),
)
SPEC_INSTALL_STEPS: tuple[str, ...] = (
    "breaker-off",
    "open",
    "plug-in",
    "first-power",
    "wires-on",
    "power-on",
    "commission",
    # Round 3 (specification 2.1): the lid goes on after the readings with the Pi running, before the case is fixed.
    "close-lid",
    # Fixing the case is its own step, with the Pi shut down and the breaker off (safety rule 3).
    "mount",
    "first-day",
)


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    """Load the guide generator once for this module.

    Returns:
        The loaded generator.

    """
    return load_generator()


def test_powered_readings_rest_the_tips_in_the_specifications_empty_holes(generator: ModuleType) -> None:
    """Each strip a powered reading uses offers exactly the empty holes of specification section 4.

    The model works the holes out from the layout: on the strip, neither used nor under a part. Under a part means
    under a module (or within 0.8 mm of its outline), under R1's body or the link, or under the LED's rim.

    Args:
        generator: Loaded guide generator.

    """
    for terminal, holes in SPEC_SEATS.items():
        assert generator.seat_holes(terminal) == holes, terminal
    assert generator.covered_holes() == SPEC_COVERED | LINK_COVERS
    used: set[str] = set(generator.terminal_holes().values())
    assert not used & generator.covered_holes()
    assert generator.either(("A12", "B12")) == "A12 or B12"
    assert generator.either(("G5", "H5", "I5")) == "G5, H5 or I5"


def test_the_three_pin_checks_are_the_specifications(generator: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """The 5 V, 3.3 V and ground wires are each checked against a free pin of their own kind on the Pi.

    Args:
        generator: Loaded guide generator.
        monkeypatch: Restores the Pi's pin table.

    """
    checks: tuple[Any, ...] = generator.pi_pin_checks()
    assert tuple((check.hole, check.pin, check.twin, check.supply) for check in checks) == SPEC_PIN_CHECKS
    # Raspberry Pi's pinout: the two 5 V pins, the two 3.3 V pins and the eight ground pins.
    assert generator.PI_POWER_PINS == {"5 V": (2, 4), "3.3 V": (1, 17), "ground": (6, 9, 14, 20, 25, 30, 34, 39)}
    # A power wire on a pin of another kind is refused rather than checked against a wrong twin.
    monkeypatch.setitem(generator.PI_POWER_PINS, "5 V", (2,))
    with pytest.raises(ValueError, match="not a 5 V pin"):
        generator.pi_pin_checks()


def test_step_colours_are_far_enough_apart_to_tell_the_joints_apart(generator: ModuleType) -> None:
    """Every two of the seven steps' colours differ by at least 60 in RGB, so no two steps' joints look alike.

    Args:
        generator: Loaded guide generator.

    """
    colours: tuple[str, ...] = generator.STEP_COLOURS
    assert len(colours) == 7

    def rgb(colour: str) -> tuple[int, int, int]:
        """Split `#rrggbb`.

        Args:
            colour: The colour.

        Returns:
            Red, green and blue.

        """
        return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)

    for first, second in itertools.combinations(range(7), 2):
        distance: float = math.dist(rgb(colours[first]), rgb(colours[second]))
        assert distance >= 60, (first + 1, second + 1, colours[first], colours[second], round(distance, 1))


def test_module_facts_and_the_board_size_follow_the_models_fields(generator: ModuleType) -> None:
    """The outline, pad pitch and row distance page 3 prints come from each module's fields and pads.

    Args:
        generator: Loaded guide generator.

    """
    buck: Any = generator.BUCK_CONVERTER
    level: Any = generator.LEVEL_CONVERTER
    assert "10.16 x 17.145 mm; four pads in a row at one short edge, 2.54 mm apart." in generator.module_facts(buck)
    assert "About 15.2 x 12.7 mm; the layout also clears the product page's 16.05 x 13.33 mm." in (
        generator.module_facts(level)
    )
    wider: Any = buck._replace(length=11.0, pads=tuple(pad._replace(x=pad.x * 1.1) for pad in buck.pads))
    assert "11 x 17.145 mm; four pads in a row at one short edge, 2.794 mm apart." in generator.module_facts(wider)
    apart: Any = level._replace(pads=tuple(pad._replace(y=pad.y * 2) if pad.y > 5 else pad for pad in level.pads))
    assert "Rows of six pads 21.59 mm apart; the two GND pads are joined on the board." in generator.module_facts(apart)
    (board,) = [part for part in generator.PARTS if part.name == "Interface board"]
    assert board.product == "ElectroCookie mini solderable breadboard, 50.8 x 38.1 mm"


def test_install_steps_are_the_specifications_and_pages_have_no_backward_jumps(
    generator: ModuleType, tmp_path: Path
) -> None:
    """Every stage on page 1 lists its pages in strictly ascending order, and INSTALL_STEPS holds the ten stages.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.

    """
    assert generator.INSTALL_STEPS == SPEC_INSTALL_STEPS
    assert generator.install_step("open") == 2 and generator.install_step("wires-on") == 5
    numbers: list[int] = [generator.page_number(key) for _, keys in generator._page1_order() for key in keys]
    assert numbers == list(range(2, 22))
    page_10: str = " ".join(record_page(generator, 10, tmp_path).text().split())
    # The pinout a service manual is checked against is printed on the page that checks it, with page 2 named.
    assert "If the manual gives its pins, they must read 1 +12 V, 2 GND, 3 +5 V, 4 TX, 5 RX (card 3 on page 2)" in (
        page_10
    )


def test_page_11_checks_each_crimp_as_its_inspection_step_says(generator: ModuleType) -> None:
    """The step that crimps the five contacts points back to the step that inspects a crimp and does the pull test.

    Args:
        generator: Loaded guide generator.

    """
    plug: tuple[str, ...] = generator._page11_plug_steps()
    (crimp,) = [step for step in plug if "crimp a contact on each" in step]
    found: re.Match[str] | None = re.search(r"Check each as in step (\d+), without the pull test", crimp)
    assert found is not None
    inspected: str = plug[int(found.group(1)) - 1]
    assert inspected.startswith("Look at it under a magnifier (drawing B)") and "hang a weight of" in inspected


def test_check_keys_follow_the_meter_checks_table(
    generator: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pages 3 and 8 name meter checks dynamically from METER_CHECKS rather than hardcoding K-numbers.

    Args:
        generator: Loaded guide generator.
        tmp_path: Per-test temporary directory.
        monkeypatch: Restores the tables.

    """
    page_19: CanvasRecorder = record_page(generator, 19, tmp_path)
    text_19: str = " ".join(page_19.text().split())
    assert "3. Empty holes to rest probes in" in text_19 and "For each of the four readings in Card 2" in text_19
    checks: tuple[Any, ...] = generator.METER_CHECKS
    renamed: tuple[Any, ...] = tuple(check._replace(key=f"X{index}") for index, check in enumerate(checks, 1))
    monkeypatch.setattr(generator, "METER_CHECKS", renamed)
    parts: str = " ".join(record_page(generator, 3, tmp_path).text().split())
    assert "(check X10, page 13)" in parts
    soldering: str = " ".join(record_page(generator, 8, tmp_path).text().split())
    assert "X3 and X4 (page 13) check them." in soldering
