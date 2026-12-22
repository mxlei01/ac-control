"""Check what a builder sees between assembly and connecting the indoor unit."""

from pathlib import Path

import pytest

from tests.guide_support import CanvasRecorder, load_generator, record_page


def page_text(number: int, tmp_path: Path) -> str:
    """Read the drawn instructions without depending on line breaks."""
    return " ".join(record_page(load_generator(), number, tmp_path).text().split())


def test_fuse_symbol_joins_the_two_red_segments(tmp_path: Path) -> None:
    """Check the symbol itself in addition to the independently traced netlist."""
    page: CanvasRecorder = record_page(load_generator(), 2, tmp_path)
    assert any(rect.box == (144, 626, 176, 634) and rect.stroke == "#0f172a" for rect in page.rects)
    assert ((144, 630), (176, 630)) in page.lines
    (label,) = page.find("F1  Fuse")
    assert label.box[0] < 160 < label.box[2] and label.box[1] > 634


def test_mounted_controller_keeps_return_and_isolates_all_four_rails(tmp_path: Path) -> None:
    """The mounting recheck must work without turning back to the unmounted board."""
    meter: str = page_text(13, tmp_path)
    assert meter.index("Check on DC volts that the rails are discharged") < meter.index("K1 Continuity")
    mounted: str = page_text(14, tmp_path)
    assert "Black tip on A10 Continuity Plug 2, C10, E10, D6, F6 Each beeps C12, J5, A11, A5 No steady beep" in mounted
    assert "1-C12, 2-C10, 3-J5, 4-H4, 5-J3 Each beeps All 10 plug pairs, lower pin first No steady beep" in mounted
    assert "C12-A11, C12-E13 No beep A5-J5, A3-A4, A4-A5 No beep" in mounted
    assert "[ ] Mounted checks passed" in mounted
    assert "[ ] K1-K12 [ ] Return [ ] Rails [ ] Earth" in page_text(22, tmp_path)


def test_supply_and_recorder_earth_checks_precede_power(tmp_path: Path) -> None:
    """Both the bench supply and the scope can introduce a path to earth."""
    supply: str = page_text(15, tmp_path)
    assert "Leave protective earth intact on all equipment" in supply
    assert supply.index("negative output to its earth terminal") < supply.index("Enable the output")
    assert "An open reading alone cannot prove isolation" in supply
    load: str = page_text(16, tmp_path)
    assert load.index("A scope ground clip can earth the circuit") < load.index("Enable the supply")
    assert "Never lift protective earth" in load


def test_bench_supply_reaches_only_the_unloaded_buck(tmp_path: Path) -> None:
    """Trace the test header by cavity and pad, including the three insulated tails."""
    text: str = page_text(15, tmp_path)
    assert "Leave the Pi, USB and indoor unit disconnected" in text
    assert "isolated current-limited bench supply" in text
    assert "1 red C12 +12 V 2 black C10 Return 3 yellow J5 Isolate 4 white H4 Isolate 5 blue J3 Isolate" in text
    assert "Set 12.0 V DC and a low current limit" in text
    assert "4.9 to 5.25 V" in text
    assert "Never raise the limit to force a start" in text


@pytest.mark.parametrize("number", [16, 18])
def test_pi_power_and_measurement_points_before_and_after_fusing(number: int, tmp_path: Path) -> None:
    """Both bench runs must verify the Pi power pair, capture the pulses and remove the jumpers."""
    text: str = page_text(number, tmp_path)
    assert "Fit only black ground on pin 6, then orange 5 V on pin 4. Keep the other five wire ends taped off" in text
    assert "Check continuity from A10 to pin 14 and A11 to pin 2" in text
    assert "black on pin 14 and red on pin 2" in text
    assert "Steady (mA) Peak (mA) Pulse width (ms) Pi minimum (V)" in text
    assert "Cold start" in text and "Idle and Wi-Fi transfer" in text
    assert "4.8 to 5.25 V" in text
    assert text.index("sudo poweroff") < text.index("Pull off pin 4's housing, then pin 6's. Tape both ends")
    if number == 16:
        assert "A clipped peak or a deliberately slowed rise cannot establish the inrush at CN105" in text


def test_fuse_requires_source_data_and_a_verified_part(tmp_path: Path) -> None:
    """The fuse stays unspecified until load, fault and upstream limits are known."""
    text: str = page_text(17, tmp_path)
    assert "F1 rating unverified" in text
    assert "No fuse has been selected. Never short CN105" in text
    assert "minimum and maximum fault current" in text
    assert "DC interrupt rating" in text
    assert "total clearing time and energy" in text
    assert "A current-limited source may never open a fuse" in text
    assert "Cut only the red core near the plug" in text
    assert "The short lead before it, the yellow 5 V wire and both signal wires are unprotected" in text
    assert "as close to pin 1 as practical" in text
    assert "on the red 26 AWG side of the splice" in text
    fits: str = (
        "Check the empty holder and its two joints against the space you wrote down on page 10. Stop before you cut"
    )
    assert text.index(fits) < text.index("Cut the marked core only")
    assert "Keep the fuse out for the open-circuit check" in text


def test_fused_retest_precedes_installation(tmp_path: Path) -> None:
    """A bypass fails before the continuity test with a known good fuse can pass."""
    text: str = page_text(18, tmp_path)
    steps: tuple[str, ...] = (
        "With the holder empty, check pin 1 to C12 on continuity. It must stay open",
        "Check C12 directly to A10 for a hidden short. There must be no sustained beep",
        "Pin 2 to C10 must beep with or without the fuse",
        "Fit the good fuse and close the holder. Pin 1 to C12 must now beep",
        "K1. Continuity",
        "K2. Continuity",
        "Test the fused lead with the Pi still disconnected",
        "Check the Pi power pins before the loaded run",
        "Repeat the measurements through the fuse",
        "Repeat both plug tests above through the unpowered header",
    )
    positions: list[int] = [text.index(step) for step in steps]
    assert positions == sorted(positions)
    assert "The supply, test header and probes are removed" in text
    assert "Stop unless F1 is verified, fitted and tested, with the bench supply removed" in page_text(19, tmp_path)
    assert "Step 16 (page 18) Bench traces saved, F1 verified, open/closed checks and fused retest passed" in page_text(
        22, tmp_path
    )
