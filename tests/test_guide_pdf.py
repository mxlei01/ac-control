"""Check the build guide against the build specification, the case generator and itself.

The specification's tables (CN105 pins, netlist, hole table, soldering order, meter checks, case facts) are typed
out again here as literals, never imported from the generator, and the board's netlist is verified by a union-find
over the copper strips that is independent of the generator's own code. The build specification is the design brief
this guide was first written from, with its review rounds; it is not published, and the SPEC_* literals in the tests
are its record.

"""

from __future__ import annotations

import base64
import io
import math
import re
import zlib
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from reportlab.pdfbase import pdfdoc
from reportlab.pdfgen import canvas

from tests.guide_support import (
    COMMITTED_PDF,
    GENERATOR,
    PT_PER_MM,
    REPO_ROOT,
    Box,
    CanvasRecorder,
    DrawnString,
    Point,
    build_case,
    contains,
    load_generator,
    new_canvas,
    overlapping_strings,
    pdf_page_count,
    record_document,
    record_page,
    retired_phrases,
)
from tests.pdf_support import decoded_pdf, same_pdf

PITCH: float = 2.54
COLUMN_Y: dict[str, float] = dict(
    zip("ABCDEFGHIJ", (-13.97, -11.43, -8.89, -6.35, -3.81, 3.81, 6.35, 8.89, 11.43, 13.97), strict=True)
)
BOARD_HALF: Point = (25.4, 19.05)
BOARD_SCREWS: tuple[Point, ...] = ((-20.32, 0.0), (20.32, 0.0))
# An M2.5 pan head is 4.5 to 5 mm across, plus room for the driver.
SCREW_KEEP_OUT: float = 3.0
# A hole whose centre is this close to a module's outline cannot be soldered once the module is on.
BODY_MARGIN: float = 0.8

# Test the buck and the Pi on the bench before fitting F1. Retest the cable before connecting to CN105.
SPEC_PAGE_KEYS: tuple[str, ...] = (
    "overview",
    "circuit",
    "parts",
    "pi-setup",
    "board",
    "case-print",
    "wire-prep",
    "soldering",
    "solder-wires",
    "cable-measure",
    "cable",
    "solder-cores",
    "meter-checks",
    "assembly",
    "bench-supply",
    "bench-load",
    "fuse",
    "fuse-check",
    "install",
    "wires-on",
    "commissioning",
    "troubleshooting",
)
# Specification section 1.1.
SPEC_CN105: tuple[tuple[int, str, str, str], ...] = (
    (1, "+12 V", "red", "VIN"),
    (2, "GND", "black", "GND"),
    (3, "+5 V", "yellow", "5V_HV"),
    (4, "TX", "white", "UNIT_TX"),
    (5, "RX", "blue", "UNIT_RX"),
)
# Specification section 1.2. The level converter's two GND pads are joined on the module.
SPEC_NETS: dict[str, frozenset[str]] = {
    "12V_IN": frozenset({"CN105.1", "F1.in"}),
    "VIN": frozenset({"F1.out", "BUCK.Vin"}),
    "5V_PI": frozenset({"BUCK.5V", "PI.4"}),
    "GND": frozenset({"CN105.2", "BUCK.GND", "LLC.GND_LV", "LLC.GND_HV", "PI.6"}),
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
SPEC_ALONE: frozenset[str] = frozenset({"BUCK.En", "LLC.HV3", "LLC.HV4", "LLC.LV3", "LLC.LV4"})
# Specification section 2, the hole table.
SPEC_HOLES: dict[str, str] = {
    "LLC.LV1": "D3",
    "LLC.LV2": "D4",
    "LLC.LV": "D5",
    "LLC.GND_LV": "D6",
    "LLC.LV3": "D7",
    "LLC.LV4": "D8",
    "LLC.HV1": "F3",
    "LLC.HV2": "F4",
    "LLC.HV": "F5",
    "LLC.GND_HV": "F6",
    "LLC.HV3": "F7",
    "LLC.HV4": "F8",
    "BUCK.GND": "E10",
    "BUCK.5V": "E11",
    "BUCK.Vin": "E12",
    "BUCK.En": "E13",
    "R1.a": "J9",
    "R1.b": "J15",
    "LED.A": "H15",
    "LED.K": "H16",
    "LINK.a": "B6",
    "LINK.b": "B10",
    "PI.8": "A3",
    "PI.10": "A4",
    "PI.1": "A5",
    "PI.6": "A10",
    "PI.4": "A11",
    "PI.11": "I9",
    "PI.9": "J16",
    "F1.out": "C12",
    "CN105.2": "C10",
    "CN105.3": "J5",
    "CN105.4": "H4",
    "CN105.5": "J3",
}
# Pad positions in each module's own top view, from the makers' Eagle board files, and the module outlines.
SPEC_LLC_PADS: dict[str, Point] = {
    "LV1": (1.27, 1.27),
    "LV2": (3.81, 1.27),
    "LV": (6.35, 1.27),
    "GND_LV": (8.89, 1.27),
    "LV3": (11.43, 1.27),
    "LV4": (13.97, 1.27),
    "HV1": (1.27, 11.43),
    "HV2": (3.81, 11.43),
    "HV": (6.35, 11.43),
    "GND_HV": (8.89, 11.43),
    "HV3": (11.43, 11.43),
    "HV4": (13.97, 11.43),
}
SPEC_BUCK_PADS: dict[str, Point] = {"GND": (1.27, 2.54), "5V": (3.81, 2.54), "Vin": (6.35, 2.54), "En": (8.89, 2.54)}
SPEC_OUTLINES: dict[str, Point] = {"LLC": (15.24, 12.70), "BUCK": (10.16, 17.145)}
# Specification section 3: every hole soldered underneath, in order.
SPEC_SOLDER_ORDER: tuple[str, ...] = (
    "B6",
    "B10",
    "J9",
    "J15",
    "E10",
    "E11",
    "E12",
    "E13",
    "D3",
    "D4",
    "D5",
    "D6",
    "D7",
    "D8",
    "F3",
    "F4",
    "F5",
    "F6",
    "F7",
    "F8",
    "H15",
    "H16",
    "A3",
    "A4",
    "A5",
    "A10",
    "A11",
    "I9",
    "J16",
    "C10",
    "C12",
    "J5",
    "H4",
    "J3",
)
# Pi pin -> (hole, colour, length including housing) and CN105 pin -> (hole, free core length).
# Both measurements include the stripped end through the board.
CONFIRMED_WIRES: dict[int, tuple[str, str, float]] = {
    1: ("A5", "purple", 75.0),
    4: ("A11", "orange", 85.0),
    6: ("A10", "black", 85.0),
    8: ("A3", "blue", 65.0),
    9: ("J16", "brown", 125.0),
    10: ("A4", "green", 65.0),
    11: ("I9", "grey", 100.0),
}
CONFIRMED_CORES: dict[int, tuple[str, float]] = {
    1: ("C12", 55.0),
    2: ("C10", 55.0),
    3: ("J5", 105.0),
    4: ("H4", 105.0),
    5: ("J3", 105.0),
}
CONFIRMED_JACKET_STRIP: float = 110.0


def hole_xy(hole: str) -> Point:
    """Place a hole from ElectroCookie's grid, independently of the generator.

    Args:
        hole: Hole name such as `C12`.

    Returns:
        Board mm from the centre: row 1 at -X, column A at -Y.

    """
    return (int(hole[1:]) - 9) * PITCH, COLUMN_Y[hole[0]]


def strip(hole: str) -> tuple[int, str]:
    """Name a hole's copper strip.

    Args:
        hole: Hole name.

    Returns:
        `(row, "L")` for columns A-E, `(row, "R")` for F-J.

    """
    return int(hole[1:]), "L" if hole[0] in "ABCDE" else "R"


def place_module(pads: dict[str, Point], anchor: str, hole: str) -> tuple[dict[str, Point], Box]:
    """Place a module flat on the board, labels up and unturned, with one pad on a hole.

    Args:
        pads: Pad positions in the module's own view.
        anchor: The pad that goes on `hole`.
        hole: That hole.

    Returns:
        Every pad's board position, and the module's outline origin offset for the caller to complete.

    """
    hx, hy = hole_xy(hole)
    ax, ay = pads[anchor]
    placed: dict[str, Point] = {key: (hx + x - ax, hy + y - ay) for key, (x, y) in pads.items()}
    return placed, (hx - ax, hy - ay, 0.0, 0.0)


def check_board(terminals: dict[str, str]) -> list[str]:
    """Check a board layout: the netlist by union-find over strips and the link, and where every part sits.

    Args:
        terminals: Terminal name to hole, in the names of `SPEC_HOLES`.

    Returns:
        One message per problem; empty when the layout is right.

    """
    errors: list[str] = []
    holes: list[str] = list(terminals.values())
    for hole in sorted({hole for hole in holes if holes.count(hole) > 1}):
        errors.append(f"hole {hole} is used twice")
    for terminal, hole in terminals.items():
        if int(hole[1:]) in (1, 2, 17):
            errors.append(f"{terminal} is in row {hole[1:]}, which carries nothing")
    parent: dict[tuple[int, str], tuple[int, str]] = {}

    def find(item: tuple[int, str]) -> tuple[int, str]:
        """Find a strip's group.

        Args:
            item: The strip.

        Returns:
            Its group's root.

        """
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    if "LINK.a" in terminals and "LINK.b" in terminals:
        parent[find(strip(terminals["LINK.a"]))] = find(strip(terminals["LINK.b"]))
    # The level converter's two GND pads are joined on the module itself.
    parent[find(strip(terminals["LLC.GND_LV"]))] = find(strip(terminals["LLC.GND_HV"]))
    groups: dict[str, set[tuple[int, str]]] = {
        net: {find(strip(terminals[member])) for member in members}
        for net, members in SPEC_NETS.items()
        if net != "12V_IN"  # Only the output of the inline fuse reaches the board.
    }
    for net, roots in groups.items():
        if len(roots) > 1:
            errors.append(f"net {net} is not joined")
    nets: list[str] = list(groups)
    for index, net in enumerate(nets):
        for other in nets[index + 1 :]:
            if groups[net] & groups[other]:
                errors.append(f"nets {net} and {other} are shorted")
    for terminal in SPEC_ALONE:
        root: tuple[int, str] = find(strip(terminals[terminal]))
        sharing: list[str] = [
            other for other, hole in terminals.items() if other != terminal and find(strip(hole)) == root
        ]
        if sharing:
            errors.append(f"{terminal} must stay alone but shares copper with {', '.join(sorted(sharing))}")
    twelve: tuple[int, str] = strip(terminals["F1.out"])
    on_twelve: set[str] = {terminal for terminal, hole in terminals.items() if strip(hole) == twelve}
    if on_twelve != {"F1.out", "BUCK.Vin"}:
        errors.append(f"the +12 V strip holds {sorted(on_twelve)}, not just the red core and the buck's Vin")
    for part in ("R1", "LED"):
        ends: list[str] = [hole for terminal, hole in terminals.items() if terminal.startswith(f"{part}.")]
        if strip(ends[0]) == strip(ends[1]):
            errors.append(f"{part} has both leads on one strip")
    errors += _check_bodies(terminals)
    return errors


def _check_bodies(terminals: dict[str, str]) -> list[str]:
    """Check that no part's hole lies under a module, R1, the LED or the link, and nothing is under a screw head.

    Args:
        terminals: Terminal name to hole.

    Returns:
        One message per problem.

    """
    errors: list[str] = []
    bodies: list[tuple[str, Box, set[str]]] = []
    for key, pads, anchor in (("LLC", SPEC_LLC_PADS, "LV1"), ("BUCK", SPEC_BUCK_PADS, "GND")):
        placed, (ox, oy, _, _) = place_module(pads, anchor, terminals[f"{key}.{anchor}"])
        own: set[str] = set()
        for pad, point in placed.items():
            hole: str = terminals[f"{key}.{pad}"]
            if math.dist(point, hole_xy(hole)) > 0.01:
                errors.append(f"{key} pad {pad} lands at {point}, not on {hole}")
            own.add(hole)
        length, width = SPEC_OUTLINES[key]
        bodies.append((key, (ox, oy, ox + length, oy + width), own))
    for key, (x0, y0, x1, y1), own in bodies:
        for terminal, hole in terminals.items():
            x, y = hole_xy(hole)
            inside: bool = x0 - BODY_MARGIN <= x <= x1 + BODY_MARGIN and y0 - BODY_MARGIN <= y <= y1 + BODY_MARGIN
            if inside and hole not in own:
                errors.append(f"{terminal} in {hole} lies under the {key} body")
        for sx, sy in BOARD_SCREWS:
            nearest: Point = (min(max(sx, x0), x1), min(max(sy, y0), y1))
            if math.dist(nearest, (sx, sy)) < SCREW_KEEP_OUT:
                errors.append(f"the {key} body is under a board screw")
    # R1 and the link lie flat along a line of holes; the LED's 5.84 mm rim covers its neighbours.
    for part, ends in (("R1", ("R1.a", "R1.b")), ("LINK", ("LINK.a", "LINK.b"))):
        (x1, y1), (x2, y2) = hole_xy(terminals[ends[0]]), hole_xy(terminals[ends[1]])
        for terminal, hole in terminals.items():
            x, y = hole_xy(hole)
            between_x: bool = abs(y - y1) < 0.01 and abs(y1 - y2) < 0.01 and min(x1, x2) < x < max(x1, x2)
            between_y: bool = abs(x - x1) < 0.01 and abs(x1 - x2) < 0.01 and min(y1, y2) < y < max(y1, y2)
            if between_x or between_y:
                errors.append(f"{terminal} in {hole} lies under {part}")
    anode, cathode = hole_xy(terminals["LED.A"]), hole_xy(terminals["LED.K"])
    centre: Point = ((anode[0] + cathode[0]) / 2, (anode[1] + cathode[1]) / 2)
    for terminal, hole in terminals.items():
        if not terminal.startswith("LED.") and math.dist(hole_xy(hole), centre) < 5.84 / 2 + 0.3:
            errors.append(f"{terminal} in {hole} lies under the LED")
    return errors


def layout_terminals(generator: ModuleType) -> dict[str, str]:
    """Read the generator's layout as terminal name to hole.

    Args:
        generator: Loaded guide generator.

    Returns:
        The map.

    """
    return dict(generator.terminal_holes(generator.BOARD_LAYOUT))


def test_guide_pdf_rebuild_is_byte_identical(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Build the guide twice and require identical bytes, so a rebuild never shows as a change.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Removes `SOURCE_DATE_EPOCH`, which would otherwise set the embedded date.

    """
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    generator: ModuleType = load_generator()
    first: bytes = generator.generate_pdf(tmp_path / "first" / "guide.pdf").read_bytes()
    second: bytes = generator.generate_pdf(tmp_path / "second" / "guide.pdf").read_bytes()
    assert first == second


def test_committed_guide_pdf_matches_generator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Require the committed PDF to hold the same document as a fresh build of the generator.

    The page streams are compared once decoded, so a zlib other than the one that wrote the committed file (zlib-ng,
    say) does not fail the test.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Removes `SOURCE_DATE_EPOCH`, which would otherwise set the embedded date.

    """
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    fresh: bytes = load_generator().generate_pdf(tmp_path / "guide.pdf").read_bytes()
    assert same_pdf(fresh, COMMITTED_PDF.read_bytes()), "Run `make pdf-guide` and commit the regenerated PDF."


def test_committed_guide_pdf_matches_a_build_through_another_zlib_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build through zlib level 1 has other bytes than the committed PDF, and holds the same document.

    With the zlib the tests usually run with, a fresh build equals the committed PDF byte for byte, and `same_pdf`
    never has to decode it. This build makes it decode the real file: all of its 185 objects.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Removes `SOURCE_DATE_EPOCH`, and swaps the zlib ReportLab's PDF writer uses for one that
            compresses at level 1.

    """
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    monkeypatch.setattr(
        pdfdoc, "zlib", SimpleNamespace(compress=lambda data: zlib.compress(data, 1), decompress=zlib.decompress)
    )
    committed: bytes = COMMITTED_PDF.read_bytes()
    fresh: bytes = load_generator().generate_pdf(tmp_path / "guide.pdf").read_bytes()
    assert fresh != committed
    assert same_pdf(fresh, committed) is True
    assert len(decoded_pdf(committed).objects) == 188


# A one-page PDF laid out as ReportLab writes one: its objects one after the other, the page's content through the
# ASCII85 and Flate filters (ASCII85 without its opening "<~", as ReportLab writes it), a cross-reference table, and a
# trailer with a fixed /ID. The page's text, its dictionaries and the /ID are literals.
PAGE_TEXT: bytes = (
    b"q\n1 0 0 1 0 0 cm\nBT /F1 15 Tf 18 TL ET\n"
    b"BT 1 0 0 1 32 750 Tm /F1 15 Tf (Step 8: Measure the run and mark cavity 1) Tj T* ET\n"
    b"BT 1 0 0 1 32 730 Tm /F1 7.6 Tf (The closed lid is why the case may go outside: once it is on,) Tj T* ET\n"
    b"BT 1 0 0 1 32 720 Tm /F1 7.6 Tf (no adult's finger can reach the powered board and nothing can drop onto it.) "
    b"Tj T* ET\n"
    b"BT 1 0 0 1 32 710 Tm /F1 7.6 Tf (Switch off the breaker that feeds it and wait five minutes.) Tj T* ET\n"
    b"BT 1 0 0 1 32 700 Tm /F1 7.6 Tf (Switch off the breaker that feeds it and wait five minutes.) Tj T* ET\n"
    b"Q\n"
)
PAGE_DICTIONARY: bytes = (
    b"<<\n/Contents 6 0 R /MediaBox [ 0 0 612 792 ] /Parent 5 0 R /Resources <<\n/Font 1 0 R\n>> /Type /Page\n>>"
)
INFO_DICTIONARY: bytes = b"<<\n/Author (anonymous) /Producer (ReportLab PDF Library - www.reportlab.com)\n>>"
PDF_ID: bytes = b"[<1c178198fbdfa51b25995d89d4102043><1c178198fbdfa51b25995d89d4102043>]"


def _one_page_pdf(
    level: int,
    text: bytes = PAGE_TEXT,
    page: bytes = PAGE_DICTIONARY,
    extra: tuple[bytes, ...] = (),
    before_endstream: bytes = b"",
) -> bytes:
    """Lay out the one-page PDF, its page's content compressed at one zlib level.

    Args:
        level: The zlib level, 1 (fastest) to 9 (smallest).
        text: The page's content stream, before the filters.
        page: The page's dictionary.
        extra: Objects added after the six of the page, each a dictionary.
        before_endstream: Bytes put between the stream's last stored byte and `endstream`, outside its `/Length`.

    Returns:
        The file's bytes, with its cross-reference table and offsets.

    """
    stream: bytes = base64.a85encode(zlib.compress(text, level), adobe=True).removeprefix(b"<~")
    objects: tuple[bytes, ...] = (
        b"<<\n/F1 2 0 R\n>>",
        b"<<\n/BaseFont /Helvetica /Encoding /WinAnsiEncoding /Name /F1 /Subtype /Type1 /Type /Font\n>>",
        page,
        b"<<\n/PageMode /UseNone /Pages 5 0 R /Type /Catalog\n>>",
        b"<<\n/Count 1 /Kids [ 3 0 R ] /Type /Pages\n>>",
        b"<<\n/Filter [ /ASCII85Decode /FlateDecode ] /Length %d\n>>\nstream\n%s%sendstream"
        % (len(stream), stream, before_endstream),
        *extra,
    )
    body: bytes = b"%PDF-1.4\n%\x93\x8c\x8b\x9e ReportLab Generated PDF document (opensource)\n"
    offsets: list[int] = []
    for number, item in enumerate(objects, 1):
        offsets.append(len(body))
        body += b"%d 0 obj\n%s\nendobj\n" % (number, item)
    table: bytes = b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    table += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    trailer: bytes = b"trailer\n<<\n/ID \n%s\n/Root 4 0 R\n/Size %d\n>>\nstartxref\n%d\n%%%%EOF\n" % (
        PDF_ID,
        len(objects) + 1,
        len(body),
    )
    return body + table + trailer


def test_same_pdf_is_true_for_one_document_compressed_at_zlib_levels_1_and_9() -> None:
    """The same page compressed at two levels: other bytes, other lengths and offsets, the same document."""
    fast, small = _one_page_pdf(1), _one_page_pdf(9)
    assert fast != small and len(fast) != len(small)
    assert same_pdf(fast, small) is True
    assert same_pdf(small, fast) is True
    assert same_pdf(small, small) is True


def test_same_pdf_is_false_when_one_character_of_a_pages_text_changes() -> None:
    """One letter of the page's text, compressed at the same level and at another one."""
    changed: bytes = PAGE_TEXT.replace(b"adult's finger", b"adult's fingers")
    assert changed != PAGE_TEXT
    assert same_pdf(_one_page_pdf(9), _one_page_pdf(9, changed)) is False
    assert same_pdf(_one_page_pdf(1), _one_page_pdf(9, PAGE_TEXT.replace(b"cavity 1", b"cavity 2"))) is False


def test_same_pdf_is_false_when_an_object_is_added_or_a_dictionary_changes() -> None:
    """An added object, and a page dictionary that differs outside any stream."""
    assert same_pdf(_one_page_pdf(9), _one_page_pdf(9, extra=(INFO_DICTIONARY,))) is False
    a4: bytes = PAGE_DICTIONARY.replace(b"612 792", b"595 842")
    assert a4 != PAGE_DICTIONARY
    assert same_pdf(_one_page_pdf(9), _one_page_pdf(9, page=a4)) is False


def test_same_pdf_is_false_when_the_header_or_the_trailers_id_differs() -> None:
    """The version line, and the trailer's /ID, each changed in place, so that no length or offset moves."""
    whole: bytes = _one_page_pdf(9)
    older: bytes = whole.replace(b"%PDF-1.4\n", b"%PDF-1.3\n")
    other_id: bytes = whole.replace(PDF_ID, b"[<2c178198fbdfa51b25995d89d4102043><2c178198fbdfa51b25995d89d4102043>]")
    assert len({whole, older, other_id}) == 3 and len(older) == len(other_id) == len(whole)
    assert same_pdf(whole, older) is False
    assert same_pdf(whole, other_id) is False


def test_same_pdf_refuses_a_file_it_cannot_read_whole() -> None:
    """A file that is not sound raises an error, on either side, instead of being called the same as a sound one.

    No object; anything but the cross-reference table after the objects; `%%EOF` gone; the file cut right after
    `startxref`; an object's offset in the table one byte off; a stream that does not end in `endstream`; `startxref`
    set to 0; a comment and a second `%%EOF` appended after the end; a whole update appended (an object, its table and
    a trailer with `/Prev`); and bytes put between a stream's last byte and `endstream`, with every offset right.

    """
    whole: bytes = _one_page_pdf(9)
    with pytest.raises(ValueError, match="no object"):
        same_pdf(b"%PDF-1.4\n%%EOF\n", whole)
    broken: bytes = whole.replace(b"endobj\n4 0 obj", b"endobj\n% a comment\n4 0 obj")
    assert broken != whole
    with pytest.raises(ValueError, match="follows the last object"):
        same_pdf(broken, whole)
    assert whole.endswith(b"%%EOF\n")
    cut_short: bytes = whole[:-6]
    cut_at_startxref: bytes = whole[: whole.rindex(b"startxref") + 9]
    assert cut_at_startxref.endswith(b"startxref")
    # Object 1 starts right after the two header lines, at byte 61.
    assert b"\n0000000061 00000 n \n" in whole
    offset_off: bytes = whole.replace(b"\n0000000061 00000 n \n", b"\n0000000062 00000 n \n")
    no_endstream: bytes = whole.replace(b"endstream", b"endstreaX", 1)
    assert whole.count(b"endstream") == 1 and no_endstream.count(b"endstream") == 0
    xref_at: re.Match[bytes] | None = re.search(rb"startxref\n(\d+)\n", whole)
    assert xref_at is not None and xref_at.group(1) != b"0"
    startxref_zero: bytes = whole.replace(xref_at.group(0), b"startxref\n0\n")
    # Something after the end: a comment and a second %%EOF.
    noted: bytes = whole + b"% note\n%%EOF\n"
    # A whole update appended: object 7, a table that gives its offset, and a trailer that points back at the first
    # table with /Prev. Its startxref gives the new table, not the one that follows the objects.
    first_table: int = int(xref_at.group(1))
    added: bytes = b"7 0 obj\n%s\nendobj\n" % INFO_DICTIONARY
    second_table: int = len(whole) + len(added)
    updated: bytes = (
        whole
        + added
        + b"xref\n0 1\n0000000000 65535 f \n7 1\n%010d 00000 n \n" % len(whole)
        + b"trailer\n<<\n/ID \n%s\n/Prev %d\n/Root 4 0 R\n/Size 8\n>>\nstartxref\n%d\n%%%%EOF\n"
        % (PDF_ID, first_table, second_table)
    )
    # Bytes between the stream's last byte and endstream, outside its /Length, and every offset laid out for them.
    junk: bytes = _one_page_pdf(9, before_endstream=b"JUNK\n")
    assert b"~>JUNK\nendstream" in junk and junk.count(b"JUNK") == 1
    for damaged, message in (
        (cut_short, "does not end in a trailer, startxref and %%EOF"),
        (cut_at_startxref, "does not end in a trailer, startxref and %%EOF"),
        (offset_off, "does not give each object's offset"),
        (no_endstream, "does not end in endstream"),
        (startxref_zero, "startxref gives 0, not the cross-reference table's offset"),
        (noted, "does not end in a trailer, startxref and %%EOF"),
        (updated, f"startxref gives {second_table}, not the cross-reference table's offset {first_table}"),
        (junk, "does not end in endstream"),
    ):
        assert damaged != whole
        with pytest.raises(ValueError, match=message):
            same_pdf(damaged, whole)
        with pytest.raises(ValueError, match=message):
            same_pdf(whole, damaged)


def test_same_pdf_is_true_for_a_page_reportlab_writes_through_zlib_at_levels_1_and_9(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ReportLab's own writer, with the zlib it compresses through set to level 1 and then to level 9.

    Args:
        monkeypatch: Swaps the zlib ReportLab's PDF writer uses for one that compresses at a set level.

    """

    def written(level: int) -> bytes:
        monkeypatch.setattr(
            pdfdoc,
            "zlib",
            SimpleNamespace(compress=lambda data: zlib.compress(data, level), decompress=zlib.decompress),
        )
        target: io.BytesIO = io.BytesIO()
        page: canvas.Canvas = canvas.Canvas(target, invariant=1, pageCompression=1)
        for number, line in enumerate(
            (
                "Step 8: Measure the run and mark cavity 1",
                "The closed lid is why the case may go outside.",
                "Switch off the breaker that feeds it and wait five minutes.",
                "Switch off the breaker that feeds it and wait five minutes.",
            )
        ):
            page.drawString(32, 750 - 20 * number, line)
        page.showPage()
        page.save()
        return target.getvalue()

    fast, small = written(1), written(9)
    assert fast != small
    assert same_pdf(fast, small) is True


def test_page_table_lists_the_twenty_two_pages_in_chronological_order() -> None:
    """One table holds every page's key, number, title and subtitle; cross-references come from it."""
    generator: ModuleType = load_generator()
    pages: tuple[Any, ...] = generator.GUIDE_PAGES
    assert tuple(page.key for page in pages) == SPEC_PAGE_KEYS
    assert [page.number for page in pages] == list(range(1, 23))
    assert len(generator.PAGES) == len(pages) == 22
    assert all(page.title and page.subtitle for page in pages)
    assert generator.page_number("cable") == 11 and generator.page_number("meter-checks") == 13
    assert generator.page_ref("soldering") == "page 8"
    with pytest.raises(KeyError):
        generator.page_number("bench")


def test_committed_pdf_has_the_twenty_two_pages_with_the_page_table_titles(tmp_path: Path) -> None:
    """The committed PDF has twenty-two pages, and each page prints its title, subtitle and number from the table.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    assert pdf_page_count(COMMITTED_PDF) == 22
    for page, recorder in zip(generator.GUIDE_PAGES, record_document(generator, tmp_path), strict=True):
        titles: list[DrawnString] = [
            item for item in recorder.strings if item.font == "Helvetica-Bold" and item.size == 15
        ]
        assert [item.text for item in titles] == [page.title]
        assert recorder.find(page.subtitle), page.key
        assert recorder.find(f"Page {page.number} of 22"), page.key


def test_no_page_is_a_stub(tmp_path: Path) -> None:
    """Every page is written: below its header it draws cards and real text, and the stub helper is gone.

    A stub drew one sentence under the header. Each written page draws about a hundred strings and five hundred
    words, so the floors here leave room for a page to be tightened without letting a stub through.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    assert not hasattr(generator, "_draw_stub")
    assert not hasattr(generator, "STUB_LINE")
    top: float = generator.CONTENT_TOP + 1.0
    bottom: float = generator.CONTENT_BOTTOM - 1.0
    for page, recorder in zip(generator.GUIDE_PAGES, record_document(generator, tmp_path), strict=True):
        body: list[DrawnString] = [item for item in recorder.strings if item.box[1] >= bottom and item.box[3] <= top]
        words: int = sum(len(item.text.split()) for item in body)
        cards: list[Any] = [rect for rect in recorder.rects if rect.box[1] >= bottom and rect.box[3] <= top]
        assert len(body) >= 60, (page.key, len(body))
        assert words >= 300, (page.key, words)
        assert len(cards) >= 2, (page.key, len(cards))
        assert "next step of the guide" not in recorder.text(), page.key


@pytest.mark.parametrize(
    ("literal", "definition"),
    [
        ("8081", "AGENT_PORT: int = 8081"),
        ("8000", "WEBUI_PORT: int = 8000"),
        ("2.4 GHz", 'WIFI_BAND: str = "2.4 GHz"'),
        ("rpi-bootstrap.sh", 'BOOTSTRAP_SCRIPT: str = "deploy/rpi-bootstrap.sh"'),
        ("2x20", None),
        ("pi@", None),
        ("0.3 mm", None),
        # Sizes the parts table and the module facts work out from MINI_BOARD and the modules' fields.
        ("50.8 x 38.1", None),
        ("10.16 x 17.145", None),
        ("15.2 x 12.7", None),
        ("10.16 mm apart", None),
        # Step, box and check numbers the pages work out from the steps, the cards and METER_CHECKS.
        ("as in step 3", None),
        ("steps 1 and 2 on", None),
        ("K1 and K2 check", None),
        ("(steps 6 and 7)", None),
        ("in box 2", None),
        ("in box 3", None),
        ("readings in card 2", None),
        ("to the unit (card 3)", None),
        ("(box 4)", None),
        ("see box 5", None),
        ('_draw_pill(c, x, y, "A3"', None),
        # Round 3: the LED's height, the gauge, the opening, the tip's gap and the H2C figures come from the model.
        ("LED_RIM_ABOVE_BOARD: float = 2.0", "LED_RIM_ABOVE_BOARD: float = 2.0"),
        ("Leave 2 mm", None),
        ("8 mm opening", None),
        ("2.1 mm", None),
        # Round 3, corrected: the tip's distance and the angle the LED is seen within are worked out, the beam's width
        # is the LED's field, and how the LED is seen is said in one place.
        ("12.1 mm", None),
        ("15 degrees", None),
        ("24 degrees", None),
        (
            "8.89, 24.0)",
            'LED_PART: LedPart = LedPart("Everlight MV5754A", "5 mm red diffused LED", 5.84, 2.54, (1.6, 1.9), 8.89, '
            "24.0)",
        ),
        ('"look straight into the opening"', 'LED_LOOK: str = "look straight into the opening"'),
        ("0.85 mm", None),
        ("64.99", 'SliceEstimate("Base and lid, one plate", 64.99, 21.27, "2 h 29 min"),'),
        ("vents over the Pi, opening over the LED", 'LID_WAY_ROUND: str = "vents over the Pi, opening over the LED"'),
    ],
)
def test_facts_several_pages_print_are_typed_once_in_the_model(literal: str, definition: str | None) -> None:
    """The ports, the Wi-Fi band, the setup script, the Pi header and the account are typed once, in the model.

    Pages 1, 4 and 11 print the ports, pages 1 and 4 the Wi-Fi band, pages 3 and 4 the header: each page builds its
    sentence from the model's constant, so a change reaches every page. A literal with no definition must not be
    typed anywhere (the account comes from PI_USER, the header from PI_HEADER, the board tolerance from
    BOARD_TOLERANCE, the board's and the modules' sizes from their fields, and the step, box and check numbers from
    the steps, the page's cards and the checks). Comments do not count.

    Args:
        literal: Text that may appear on only one code line of the generator.
        definition: That line, or None if no code line may hold the text.

    """
    source: list[str] = (REPO_ROOT / "docs" / "hardware" / "generate_guide_pdf.py").read_text().splitlines()
    code: list[str] = [line.strip() for line in source if not line.lstrip().startswith("#")]
    found: list[str] = [line for line in code if literal in line]
    assert found == ([definition] if definition else []), found


def test_cn105_pins_and_core_colours_match_the_specification() -> None:
    """CN105 pin, signal, cable-core colour and net are those of specification section 1.1."""
    generator: ModuleType = load_generator()
    pins: list[tuple[int, str, str, str]] = [(pin.pin, pin.signal, pin.core, pin.net) for pin in generator.CN105_PINS]
    assert tuple(pins) == SPEC_CN105
    assert sorted(pin.core for pin in generator.CN105_PINS) == ["black", "blue", "red", "white", "yellow"]


def test_netlist_matches_the_specification() -> None:
    """The netlist and the pads left alone are those of specification section 1.2."""
    generator: ModuleType = load_generator()
    assert {net.name: frozenset(net.terminals) for net in generator.NETLIST} == SPEC_NETS
    assert frozenset(generator.UNCONNECTED) == SPEC_ALONE
    assert generator.UART_SHORT == "2400 8E1"
    assert generator.UART_DEVICE == "/dev/serial0"


def test_layout_matches_the_specification_hole_table() -> None:
    """Every terminal sits in the hole the specification's table gives it."""
    assert layout_terminals(load_generator()) == SPEC_HOLES


def test_layout_netlist_checks_out_by_union_find() -> None:
    """Over the strips, the link and the parts, every net is joined, none is shorted and nothing is misplaced."""
    assert check_board(layout_terminals(load_generator())) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"LINK.b": "B9"}, "net GND is not joined"),
        ({"F1.out": "C11"}, "nets VIN and 5V_PI are shorted"),
        ({"CN105.4": "J3", "CN105.5": "H4"}, "net UNIT_TX is not joined"),
        ({"PI.6": "A9"}, "net GND is not joined"),
        ({"PI.11": "A12"}, "the +12 V strip holds"),
        ({"LED.K": "J15"}, "hole J15 is used twice"),
        ({"PI.9": "G11"}, "lies under the BUCK body"),
        ({"CN105.3": "J12"}, "lies under R1"),
        ({"PI.10": "B8"}, "lies under LINK"),
        ({"PI.9": "I16"}, "lies under the LED"),
        ({"LLC.LV4": "D9"}, "LLC pad LV4 lands at"),
        ({"PI.1": "A2"}, "is in row 2, which carries nothing"),
        ({"LED.K": "I15", "PI.9": "J17"}, "LED has both leads on one strip"),
        ({"BUCK.En": "E14"}, "BUCK pad En lands at"),
        ({"CN105.2": "C13"}, "BUCK.En must stay alone"),
    ],
)
def test_union_find_check_catches_broken_layouts(change: dict[str, str], expected: str) -> None:
    """The netlist check itself finds each kind of fault, so a passing layout means something.

    Args:
        change: Terminals moved to other holes.
        expected: Part of the message the fault must produce.

    """
    terminals: dict[str, str] = {**SPEC_HOLES, **change}
    errors: list[str] = check_board(terminals)
    assert any(expected in error for error in errors), errors


def test_modules_match_their_makers_pads_and_land_on_their_holes_unmirrored() -> None:
    """The model's pads are the Eagle files', and each module lies flat and labels up on its holes."""
    generator: ModuleType = load_generator()
    for module, pads in ((generator.LEVEL_CONVERTER, SPEC_LLC_PADS), (generator.BUCK_CONVERTER, SPEC_BUCK_PADS)):
        assert {pad.key: (round(pad.x, 6), round(pad.y, 6)) for pad in module.pads} == pads
        assert (module.length, module.width) == pytest.approx(SPEC_OUTLINES[module.key])
    assert [pad.label for pad in generator.LEVEL_CONVERTER.pads] == [
        "LV1",
        "LV2",
        "LV",
        "GND",
        "LV3",
        "LV4",
        "HV1",
        "HV2",
        "HV",
        "GND",
        "HV3",
        "HV4",
    ]
    assert [pad.label for pad in generator.BUCK_CONVERTER.pads] == ["GND", "5V", "Vin", "En"]
    for placement, anchor in ((generator.BOARD_LAYOUT.level_converter, "LV1"), (generator.BOARD_LAYOUT.buck, "GND")):
        frame: Any = generator.module_frame(placement)
        assert frame.turns == 0
        pads: dict[str, Point] = SPEC_LLC_PADS if placement.module.key == "LLC" else SPEC_BUCK_PADS
        _, (ox, oy, _, _) = place_module(pads, anchor, dict(placement.holes)[anchor])
        length, width = SPEC_OUTLINES[placement.module.key]
        assert generator.module_outline(placement) == pytest.approx((ox, oy, ox + length, oy + width))
    shifted: Any = generator.BOARD_LAYOUT.buck._replace(
        holes=(("GND", "E10"), ("5V", "E11"), ("Vin", "E12"), ("En", "E14"))
    )
    with pytest.raises(ValueError, match="do not land"):
        generator.module_frame(shifted)


def _segment_distance(point: Point, start: Point, end: Point) -> float:
    """Measure the distance from a point to a line segment.

    Args:
        point: The point.
        start: One end of the segment.
        end: The other end.

    Returns:
        The distance.

    """
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_sq: float = dx * dx + dy * dy
    t: float = (
        0.0
        if length_sq == 0
        else max(0.0, min(1.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length_sq))
    )
    return math.dist(point, (start[0] + t * dx, start[1] + t * dy))


def _header_pin(pin: int) -> Point:
    """Locate a Pi header pin in case mm, independently of the generator.

    The Pi is centred at Y = -21.5 with its header along the edge that faces the board, centred 3.5 mm in from that
    edge; pin 1 is at the -X end and odd pins are in the row nearer the Pi's centre.

    Args:
        pin: Physical pin number.

    Returns:
        X and Y in case mm.

    """
    header_y: float = -21.5 + 30.0 / 2 - 3.5
    return ((pin + 1) // 2 - 10.5) * PITCH, header_y + (PITCH / 2 if pin % 2 == 0 else -PITCH / 2)


def test_wire_and_core_lengths_cover_their_routes_through_the_case() -> None:
    """Leave at least 15 mm of jumper slack and 10 mm of core slack after allowing for the terminations."""
    generator: ModuleType = load_generator()
    layout: Any = generator.BOARD_LAYOUT
    assert {wire.pin: (wire.hole, wire.colour, wire.cut_length) for wire in layout.pi_wires} == CONFIRMED_WIRES
    assert {core.pin: (core.hole, core.free_length) for core in layout.cores} == CONFIRMED_CORES
    assert (
        generator.CABLE.jacket_strip == CONFIRMED_JACKET_STRIP >= max(length for _, length in CONFIRMED_CORES.values())
    )
    # Heights from the case: the Pi's posts end 7.8 mm above the bed, its board is 1.6 mm, the header base 2.5 mm
    # and a DuPont housing about 14 mm; the wire bends over it with a 3 mm radius. The board's top is 12.6 mm up
    # and the jacket lies on the 3.2 mm floor with its 4.8 mm diameter.
    wire_rise: float = (7.8 + 1.6 + 2.5 + 14.0) - 12.6 + 2 * 3.0
    core_rise: float = 12.6 - (3.2 + 4.8 / 2)
    jacket_end: Point = (30.7 - 3.6 / 2 - 1.0, 4.0 - 17.0)
    for wire in layout.pi_wires:
        route: tuple[Point, ...] = generator.pi_wire_route(wire)
        hole: Point = hole_xy(wire.hole)
        assert route[0] == pytest.approx((hole[0], hole[1] + 17.0))
        assert route[-1] == pytest.approx(_header_pin(wire.pin))
        # The route leaves the board over its column-A edge, 19.05 mm below the board's centre line.
        assert route[-2][1] == pytest.approx(17.0 - 19.05 - 1.0)
        run: float = sum(math.dist(a, b) for a, b in zip(route, route[1:], strict=False)) + wire_rise
        assert wire.cut_length - 14.0 - 3.0 >= run + 15.0, (wire.pin, run)
    for core in layout.cores:
        route = generator.core_route(core)
        assert route[0] == pytest.approx(hole_xy(core.hole))
        assert route[-1][0] == pytest.approx(jacket_end[0])
        assert abs(route[-1][1] - jacket_end[1]) <= 4.8 / 2
        run = sum(math.dist(a, b) for a, b in zip(route, route[1:], strict=False)) + core_rise
        assert core.free_length - 3.0 >= run + 10.0, (core.pin, run)
    generator.check_lengths(layout)


def test_wire_check_rejects_cuts_that_spend_the_slack_on_terminations() -> None:
    """A small shortfall on either lead must block the guide even if the other leads fit."""
    generator: ModuleType = load_generator()
    layout: Any = generator.BOARD_LAYOUT
    # Orange needs 52.65 mm of route, 14 mm of housing, 3 mm through the board and 15 mm slack.
    wires: tuple[Any, ...] = tuple(
        wire._replace(cut_length=84.0) if wire.pin == 4 else wire for wire in layout.pi_wires
    )
    with pytest.raises(ValueError, match="Pi pin 4 wire"):
        generator.check_lengths(layout._replace(pi_wires=wires))
    # Black needs 37.67 mm of route, 3 mm through the board and 10 mm slack.
    cores: tuple[Any, ...] = tuple(core._replace(free_length=50.0) if core.pin == 2 else core for core in layout.cores)
    with pytest.raises(ValueError, match="core black"):
        generator.check_lengths(layout._replace(cores=cores))


def test_routes_on_the_board_keep_clear_of_other_holes_modules_and_the_12_v_strip() -> None:
    """Wires and cores never pass over another used hole or under a module; the signal cores avoid row 12 A-E."""
    generator: ModuleType = load_generator()
    layout: Any = generator.BOARD_LAYOUT
    used: dict[str, Point] = {hole: hole_xy(hole) for hole in SPEC_HOLES.values()}
    modules: list[Box] = [generator.module_outline(placement) for placement in (layout.level_converter, layout.buck)]
    routes: list[tuple[str, str, tuple[Point, ...]]] = [
        (f"Pi pin {wire.pin}", wire.hole, generator.pi_wire_board_route(wire)) for wire in layout.pi_wires
    ]
    routes += [(f"CN105 pin {core.pin}", core.hole, generator.core_route(core)) for core in layout.cores]
    for name, own, route in routes:
        for start, end in zip(route, route[1:], strict=False):
            for hole, point in used.items():
                if hole != own:
                    assert _segment_distance(point, start, end) > 1.0, (name, hole)
            for x0, y0, x1, y1 in modules:
                for step in range(21):
                    x, y = start[0] + (end[0] - start[0]) * step / 20, start[1] + (end[1] - start[1]) * step / 20
                    assert not (x0 - 0.5 < x < x1 + 0.5 and y0 - 0.5 < y < y1 + 0.5), (name, (x, y))
    # Specification section 2.2: yellow, white and blue never cross the +12 V strip or rows 16-17 on the board.
    twelve_x: float = hole_xy("C12")[0]
    for core in layout.cores:
        if core.pin not in (3, 4, 5):
            continue
        route = generator.core_route(core)
        for start, end in zip(route, route[1:], strict=False):
            for step in range(41):
                x, y = start[0] + (end[0] - start[0]) * step / 40, start[1] + (end[1] - start[1]) * step / 40
                on_board: bool = abs(x) <= BOARD_HALF[0] and abs(y) <= BOARD_HALF[1]
                assert not (on_board and abs(x - twelve_x) < PITCH / 2 and y < 0), (core.pin, (x, y))
                assert not (on_board and x > hole_xy("A15")[0] + PITCH / 2), (core.pin, (x, y))


def test_case_numbers_the_guide_draws_equal_the_case_generator(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every field of CASE and the board's mounting values equal what `enclosure/generate_case.py` builds.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = build_case(monkeypatch)
    generator: ModuleType = load_generator()
    case: Any = generator.CASE
    board: Any = generator.MINI_BOARD
    message: str = "Update CASE or MINI_BOARD in docs/hardware/generate_guide_pdf.py and run `make pdf-guide`."
    (base,) = cad.named(cad.blanks, "01 | Base")
    assert base[1:] == pytest.approx((case.length, case.width, case.corner, 0.0, case.tray_height)), message
    (cavity,) = cad.named(cad.blanks, "Cavity")
    assert cavity[1:5] == pytest.approx(
        (case.length - 2 * case.wall, case.width - 2 * case.wall, case.inner_corner, case.floor)
    ), message
    (lid,) = cad.named(cad.blanks, "02 | Lid")
    assert lid[1:] == pytest.approx(
        (case.length, case.width, case.corner, case.tray_height, case.tray_height + case.lid)
    )
    lid_screws: set[Point] = {
        (round(sx * case.lid_screw_x, 6), round(sy * case.lid_screw_y, 6)) for sx in (-1, 1) for sy in (-1, 1)
    }
    pi_posts: set[Point] = {
        (round(sx * case.pi_post_x, 6), round(case.pi_y + sy * case.pi_post_dy, 6)) for sx in (-1, 1) for sy in (-1, 1)
    }
    board_posts: set[Point] = {(round(sx * board.center_hole_span / 2, 6), case.board_y) for sx in (-1, 1)}
    rests: set[Point] = {
        (round(sx * board.corner_hole_span_x / 2, 6), round(case.board_y + sy * board.corner_hole_span_y / 2, 6))
        for sx in (-1, 1)
        for sy in (-1, 1)
    }

    def tops(name: str) -> dict[Point, tuple[float, float]]:
        """Collect the recorded cylinders of one name by position.

        Args:
            name: Object name.

        Returns:
            `(x, y)` to `(radius, top)`.

        """
        return {
            (round(loc[0], 6), round(loc[1], 6)): (radius, round(loc[2] + depth / 2, 6))
            for _, radius, depth, loc in cad.named(cad.cylinders, name)
        }

    bosses: dict[Point, tuple[float, float]] = tops("Boss")
    assert set(bosses) == lid_screws | pi_posts | board_posts, message
    for point in lid_screws:
        assert bosses[point] == pytest.approx((case.lid_boss_diameter / 2, case.tray_height)), message
    for point in pi_posts:
        assert bosses[point] == pytest.approx((case.pi_post_diameter / 2, case.pi_post_top)), message
    for point in board_posts:
        assert bosses[point] == pytest.approx((board.post_diameter / 2, case.board_post_top)), message
    pads: dict[Point, tuple[float, float]] = tops("Board pad")
    assert set(pads) == rests and {value for value in pads.values()} == {(board.post_diameter / 2, case.board_post_top)}
    pilots: list[Any] = cad.named(cad.cylinders, "Pilot")
    assert len(pilots) == generator.TAPPED_HOLES == 10
    assert {radius for _, radius, _, _ in pilots} == {case.pilot_diameter / 2}, message
    clearances: dict[Point, tuple[float, float]] = tops("Screw clearance")
    assert set(clearances) == lid_screws
    assert {radius for radius, _ in clearances.values()} == {case.screw_clearance_radius}
    slots: list[Any] = cad.named(cad.boxes, "Tie slot")
    assert {(round(loc[0], 6), round(loc[1], 6)) for _, _, loc in slots} == {
        (case.tie_x, round(case.tie_y + sy * case.tie_span / 2, 6)) for sy in (-1, 1)
    }, message
    assert {size[:2] for _, size, _ in slots} == {case.tie_slot}, message
    (groove,) = cad.named(cad.grooves, "Tie groove")
    assert groove[1:] == pytest.approx((case.tie_x, case.tie_y, case.tie_span + case.tie_slot[1])), message
    assert (script.TIE_GROOVE_SIDE, script.TIE_GROOVE_TOP) == (case.tie_groove_side, case.tie_groove_top), message
    assert script.TIE_GROOVE_DEPTH == pytest.approx(case.tie_groove_depth), message
    (cable_slot,) = cad.named(cad.slots, "Cable slot")
    assert cable_slot[1:4] == pytest.approx((case.cable_slot_y, case.cable_slot_width, case.cable_slot_bottom)), message
    # The closed lid: no window, one round opening straight above the LED, cut through the whole plate.
    assert [name for name, *_ in cad.boxes if "window" in name.lower()] == [], message
    (opening,) = cad.named(cad.cylinders, "LED opening")
    assert opening[1] == pytest.approx(case.led_opening / 2), message
    assert opening[3][:2] == pytest.approx(generator.led_opening_centre()), message
    assert opening[2] > case.lid and opening[3][2] == pytest.approx(case.tray_height + case.lid / 2)
    assert script.led_opening() == pytest.approx(generator.led_opening_centre())
    assert script.LED_HOLES == (generator.BOARD_LAYOUT.led_anode, generator.BOARD_LAYOUT.led_cathode)
    vents: list[Any] = cad.named(cad.boxes, "Pi vent")
    assert sorted(loc[0] for _, _, loc in vents) == list(case.vent_xs)
    assert {size[:2] for _, size, _ in vents} == {(case.vent_width, case.vent_length)}
    assert {round(loc[1], 6) for _, _, loc in vents} == {case.pi_y}
    for cad_name, value in (
        ("MINI_LENGTH", board.length),
        ("MINI_WIDTH", board.width),
        ("MINI_THICKNESS", board.thickness),
        ("MINI_CENTER_HOLE_SPAN", board.center_hole_span),
        ("MINI_CENTER_HOLE_DIAMETER", board.center_hole_diameter),
        ("MINI_CORNER_HOLE_SPAN_X", board.corner_hole_span_x),
        ("MINI_CORNER_HOLE_SPAN_Y", board.corner_hole_span_y),
        ("MINI_CORNER_HOLE_DIAMETER", board.corner_hole_diameter),
        ("MINI_POST_DIAMETER", board.post_diameter),
        ("MINI_POST_TOP", case.board_post_top),
        ("BOARD_Y", case.board_y),
        ("PI_Y", case.pi_y),
        ("TIE_X", case.tie_x),
        ("TIE_Y", case.tie_y),
        ("LED_OPENING_DIAMETER", case.led_opening),
        ("LED_RIM_ABOVE_BOARD", generator.LED_RIM_ABOVE_BOARD),
        ("LED_RIM_DIAMETER", generator.LED_PART.rim_diameter),
        ("LED_HEIGHT", generator.LED_PART.height),
    ):
        assert getattr(script, cad_name) == pytest.approx(value), (cad_name, message)
    assert script.FLOOR + script.POST == pytest.approx(case.pi_post_top)
    assert generator.board_top() == pytest.approx(12.6)


def test_guide_text_has_no_retired_words_and_no_long_lead_anode_claim(tmp_path: Path) -> None:
    """No page prints the retired vocabulary, and nothing says the LED's long lead is its anode.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    for number, recorder in enumerate(record_document(generator, tmp_path), 1):
        assert retired_phrases(recorder.text()) == [], number
        for item in recorder.strings:
            assert retired_phrases(item.text) == [], (number, item.text)
    assert retired_phrases(generator.LED_POLARITY) == []
    for text in (
        *generator.SAFETY_RULES,
        *(claim.text for claim in generator.PROOF),
        *(step.text for step in generator.SOLDER_STEPS),
        *(f"{symptom} {check}" for symptom, check in generator.TROUBLESHOOTING),
        generator.TROUBLESHOOTING_FIX,
        generator.LID_LAST,
        generator.LID_REOPEN,
        *generator.tools(),
    ):
        assert retired_phrases(text) == [], text


# Wording a public guide does not keep: whose decision a step follows or whose condition it meets, a lid that "makes"
# a place safe or a board that "cannot be touched" (the lid keeps an adult's fingers off the powered board, no more),
# a folder with no public address that the reader is sent back to page 1 for, a lid that nothing reaches through and
# a finger that nothing can reach with (a probe, a pin or a small child's finger passes the 8 mm opening), and a fine
# probe in the plug's contacts (JST allows only the mating header there).
RETIRED_FOR_PUBLICATION: tuple[str, ...] = (
    "owner",
    "makes the outside safe",
    "makes this place safe",
    "cannot be touched",
    "no public address",
    "this guide comes from",
    "nothing reaches the board",
    "no finger can reach",
    "fine probe",
)


def test_no_page_and_no_comment_of_the_generator_keeps_the_wording_retired_for_publication(tmp_path: Path) -> None:
    """No page names an owner or keeps any other phrase of `RETIRED_FOR_PUBLICATION`.

    The others are a place made safe, a board that cannot be touched, a missing public address, a folder the reader is
    sent back to page 1 for, nothing reaching the board, no finger reaching it, and a fine probe. The generator's
    comments and docstrings name no owner either; its code names the module a pad belongs to `owner`, so only the
    three forms a sentence uses (the owner, owner's, an owner) are looked for there.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    for number, recorder in enumerate(record_document(generator, tmp_path), 1):
        text: str = " ".join(recorder.text().split()).lower()
        assert [phrase for phrase in RETIRED_FOR_PUBLICATION if phrase in text] == [], number
    source: str = " ".join(GENERATOR.read_text("utf-8").split()).lower()
    assert [phrase for phrase in ("the owner", "owner's", "an owner") if phrase in source] == []


@pytest.mark.parametrize(
    "sentence",
    [
        "LED long lead (+) in E6",
        "The long leg is the anode.",
        "Put the longer lead (the anode) in H15.",
        "anode = long lead",
        "LED anode (long leg) in H15",
        "+ (long lead)",
        "Build the circuit on the BB170 first.",
        "Keep CN105 on hold until verified.",
        "CN105 stays unplugged.",
        "The window-lid build uses the bench case.",
        "Status: Hold",
        # Round 3: the lid is closed; nothing speaks of its window or of probing through it.
        "Probe through the lid's window with the case still resting flat.",
        "Its 51 x 39 mm window lies over the board's place.",
        "Nothing can drop into the window.",
        "Measure once more through the lid, black probe first.",
        # Round 3, corrected: the LED sits low again; the tall LED's method and figures are withdrawn everywhere.
        "It stands tall, to show in the lid's opening: slide a strip of card 12 mm wide between the legs",
        "so that the underside of its rim is 12 mm above the board.",
        "Hold it there with a strip of masking tape over its dome.",
        "Check that the LED stands straight up, its rim 11.5 to 12.5 mm above the board.",
        "Do not cut the legs before they are soldered.",
        "Keep the LED's legs straight.",
        "Each leg is bare for 12 mm, the H15 leg 3.8 mm from the buck.",
        "Hold the board by its edges, never by the LED on its 12 mm legs.",
        "both LED legs stand straight up, neither leaning towards the buck",
        "Consumables: masking tape, paint, a strip of card, a cleaning wipe and paper printouts",
        "any stiff card for the strip",
        "Keep the legs uncut until both are soldered: below the rim each needs more than 13.6 mm.",
        "LED at most 20.9 mm (its rim 12 mm up)",
        "its tip is about 2.1 mm under the lid",
        "so the tip is at most 20.89 mm above the board, 2.11 mm under the lid.",
        "the opening's far edge is 41.6° off the lid's normal",
        "so it can be seen from up to about 40° to the side.",
        "so the LED can be seen from about 40° to the side.",
        "DigiKey gives the LED's own viewing angle as 24°, so how well it shows from the side is untested.",
    ],
)
def test_retired_and_polarity_patterns_catch_these(sentence: str) -> None:
    """Each pattern finds the phrase it is for.

    Args:
        sentence: A sentence that must be refused.

    """
    assert retired_phrases(sentence)


@pytest.mark.parametrize(
    "sentence",
    [
        "Do not go by lead length: on this LED the longer lead is the cathode.",
        "LED anode (the round side of the rim)",
        "Hold the probes by their insulation and touch only the board.",
        "Go by the flat, not the lead length.",
        "The lid is closed but for one 8 mm opening over the LED.",
        # Round 3, corrected: what the pages print about the low LED, and other uses of the same words.
        "Leave 2 mm under its rim.",
        "The LED from the side, 3 x actual size, seen from column A:",
        "the LED is seen if you look straight into the opening, within about 15 degrees of straight on",
        "its beam, 24 degrees wide, passes through the opening",
        "tip: about 12.1 mm under the lid",
        "Clean the spot on the unit's side and stick the case to the side of the indoor unit.",
        "Tuck the wires clear of the vents and of the rim, where the lid will sit.",
        "A strip of tape marks the tap's depth.",
        "Pull-test a practice crimp with a 2.1 kg weight; strip 2.0 to 2.1 mm.",
        "The legs of R1 may touch J10 to J14.",
    ],
)
def test_retired_and_polarity_patterns_leave_these_alone(sentence: str) -> None:
    """Sentences the guide may print pass the patterns.

    Args:
        sentence: A sentence that must pass.

    """
    assert retired_phrases(sentence) == []


def test_every_string_is_printable_large_enough_and_on_the_page(tmp_path: Path) -> None:
    """Every string uses glyphs Helvetica can print, stays inside the page margins, and is large enough to read.

    Text in any face but a bold one is body text and is 7.5 pt or larger; bold drawing labels are 6 pt or larger.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page_area: Box = (generator.MARGIN - 2, 8.0, generator.PAGE_W - generator.MARGIN + 2, generator.PAGE_H)
    for number, recorder in enumerate(record_document(generator, tmp_path), 1):
        for item in recorder.strings:
            item.text.encode("cp1252")
            assert contains(page_area, item.box), (number, item.text, item.box)
            # Every face but a bold one is body text: Helvetica, its oblique, Courier, Times. The size is the
            # printed one, after any scaling of the page.
            minimum: float = 6.0 if "Bold" in item.font else 7.5
            assert item.size >= minimum, (number, item.text, item.font, item.size)


def test_unprintable_text_is_refused() -> None:
    """A character outside Helvetica's set (an Ohm sign, a Unicode minus) stops the build instead of printing a box."""
    generator: ModuleType = load_generator()
    for text in ("1 kΩ", "−5 V", "pin 11 → R1"):
        with pytest.raises(ValueError, match="Helvetica cannot print"):
            generator._require_fit(text, "Helvetica", 7.5, 500)


def test_wrap_words_keeps_each_number_with_its_unit() -> None:
    """Wrapping never leaves a number at a line's end with its unit on the next line."""
    generator: ModuleType = load_generator()
    text: str = "Keep 0.3 mm here, 12 V there, 1 kOhm in R1, 2 kg on the wire and 100 % of the strands in the barrel."
    # Every width from very narrow to one line: at some of them a break would fall between a number and its unit.
    for width in range(40, 420):
        lines: tuple[str, ...] = generator._wrap_words(text, "Helvetica", 7.5, width)
        assert " ".join(lines) == text
        for line in lines[1:]:
            assert re.match(r"(mm|%|kOhm|V|kg)\b", line) is None, (width, lines)
    with pytest.raises(ValueError, match="too wide"):
        generator._wrap_words("Supercalifragilisticexpialidocious", "Helvetica", 7.5, 30)


def test_wrap_words_keeps_each_page_reference_on_one_line() -> None:
    """Wrapping never leaves `page` or `pages` at a line's end with its number on the next line."""
    generator: ModuleType = load_generator()
    text: str = "Cut them as page 7 says, check them (page 8) and see pages 9 to 11 before Page 10 and the rest."
    for width in range(60, 420):
        lines: tuple[str, ...] = generator._wrap_words(text, "Helvetica", 7.5, width)
        assert " ".join(lines) == text
        for line in lines[:-1]:
            assert re.search(r"\bpages?$", line, re.IGNORECASE) is None, (width, lines)


def test_every_page_reference_in_the_guide_is_on_one_line_and_a_link(tmp_path: Path) -> None:
    """On every page, each `page N` stays on one line and becomes a link to that page.

    A reference split across two lines reads as `page` and a bare number, and gets no link.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    for number, recorder in enumerate(record_document(generator, tmp_path), 1):
        texts: list[str] = [item.text for item in recorder.strings]
        for line, following in zip(texts, texts[1:], strict=False):
            # A table's "Page" heading over its first number is not a reference.
            if line != "Page":
                assert not (re.search(r"\bpages?$", line, re.IGNORECASE) and re.match(r"\d", following)), (
                    number,
                    line,
                    following,
                )
        references: int = sum(len(re.findall(r"\bpage \d+", line)) for line in texts)
        assert len(recorder.links) == references, (number, references, len(recorder.links))


def test_paragraph_refuses_small_text_and_text_that_runs_too_low(tmp_path: Path) -> None:
    """Body text below 7.5 pt or below its box stops the build; a page reference becomes a link.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    pdf: Any = new_canvas(tmp_path / "paragraph.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    with pytest.raises(ValueError, match="7.5 pt or larger"):
        generator._draw_paragraph(pdf, 40, 700, 300, "Too small.", size=7.0)
    with pytest.raises(ValueError, match="too low"):
        generator._draw_paragraph(pdf, 40, 100, 60, "Many words that wrap over several lines here.", bottom=95)
    end: float = generator._draw_paragraph(pdf, 40, 600, 400, f"See {generator.page_ref('meter-checks')} first.")
    assert end == pytest.approx(600 - round(generator.BODY_SIZE * 1.25, 2))
    assert [destination for destination, _ in recorder.links] == ["page-13"]


def test_table_helper_wraps_cells_draws_swatches_and_refuses_to_overflow(tmp_path: Path) -> None:
    """A long cell wraps and makes its row taller, the measured height is the drawn one, and overflow stops the build.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    pdf: Any = new_canvas(tmp_path / "table.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    columns: tuple[Any, ...] = (generator.Column("Hole", 40), generator.Column("What", 90))
    rows: tuple[tuple[Any, ...], ...] = (
        ("A3", generator.Swatch("#2563eb", "wire to Pi pin 8")),
        ("D3 to D8", "level converter LV1, LV2, LV, GND, LV3, LV4"),
    )
    height: float = generator._table_height(columns, rows)
    heading: float = generator._table_height(columns, ())
    one_line: float = generator._table_height(columns, (("A3", "short"),))
    # The second row wraps to two lines, so it is taller than the one-line first row.
    assert height - one_line > one_line - heading > 0
    bottom: float = generator._draw_table(pdf, 50, 700, columns, rows)
    assert bottom == pytest.approx(700 - height)
    assert any(rect.fill == "#2563eb" for rect in recorder.rects)
    assert {item.text for item in recorder.strings} >= {"Hole", "What", "A3", "D3 to D8"}
    with pytest.raises(ValueError, match="too low"):
        generator._draw_table(pdf, 50, 120, columns, rows, bottom=100)
    with pytest.raises(ValueError, match="cells for"):
        generator._table_height(columns, (("A3",),))


def test_solder_steps_and_joints_follow_the_specification_order() -> None:
    """Seven steps, 34 joints underneath in the specification's order, 16 pads on top, holes named from the layout."""
    generator: ModuleType = load_generator()
    steps: tuple[Any, ...] = generator.SOLDER_STEPS
    assert [step.title for step in steps] == [
        "Link",
        "R1",
        "Buck converter",
        "Level converter",
        "LED",
        "Pi wires",
        "Cable cores",
    ]
    assert tuple(joint.hole for joint in generator.solder_joints()) == SPEC_SOLDER_ORDER
    assert [joint.number for joint in generator.solder_joints()] == list(range(1, 35))
    assert generator.top_pad_count() == 16
    text: dict[str, str] = {step.title: step.text for step in steps}
    # Specification section 3, each step by the words that make it right, in the order they must come.
    spec_steps: dict[str, tuple[str, ...]] = {
        "Link": (
            # Cut from the cable as bought (the run is measured later, on page 8); the insulation spans B6 to B10.
            "Link B6 to B10, lying flat along column B: hook-up wire, or a core from 25 mm cut off the cable as "
            "bought, stripped to leave about 9 mm of insulation and tinned.",
        ),
        "R1": (
            "in J9 and J15, lying flat along column J",
            # The bare leads lie over the holes between; those strips carry nothing else.
            "Its bare leads may touch J10 to J14: no harm, as nothing else uses those strips.",
        ),
        "Buck converter": (
            "Snap a four-pin piece off the buck's header.",
            "long pins down into E10 to E13",
            # Tied to a part a reader can see: the converter chip is on the component side.
            "component side (the converter chip) up",
            "GND is at row 10 and En at row 13 and the body points to column J.",
            "Solder the four pads on top, turn the board over and solder the four pins.",
            # The +12 V pin sits between the Pi's 5 V and En, on top and underneath (specification section 4).
            "no solder may join the 5V, Vin and En pads on top, or E11, E12 and E13 underneath.",
        ),
        "Level converter": (
            "Two six-pin header pieces, long pins down, into D3 to D8 and F3 to F8.",
            "labels up, LV1 over D3 and HV1 over F3 (the LV row in column D, towards A).",
            "Solder the twelve pads on top, then the twelve pins.",
        ),
        "LED": (
            "the flat side of the rim towards row 17 (H16).",
            "Check it with the meter's diode test before soldering:",
            "red probe on the H15 lead, black on the H16 lead",
            "about 1.6 to 1.9 V",
            # Round 3, corrected after the safety review: the LED sits low again, 2 mm under its rim, as before.
            "Leave 2 mm under its rim.",
        ),
        "Pi wires": ("A3, A4, A5, A10, A11, I9 and J16.",),
        "Cable cores": (
            "each tinned first: black C10, red C12, yellow J5, white H4, blue J3.",
            # The strands that matter reach the next strips, rows 11 and 13; B12 and D12 are the red core's own strip.
            "After red, look under a magnifier for stray strands reaching rows 11 and 13: C11 and C13, and B11, D11, "
            "B13 and D13.",
        ),
    }
    for title, phrases in spec_steps.items():
        position: int = 0
        for phrase in phrases:
            found: int = text[title].find(phrase, position)
            assert found >= 0, (title, phrase, text[title])
            position = found + len(phrase)
    # The LED's step ends there: no card, no tape and no height band follow.
    assert text["LED"].endswith("about 1.6 to 1.9 V. Leave 2 mm under its rim."), text["LED"]


def test_meter_checks_are_the_specifications_k1_to_k12() -> None:
    """K1 to K12 in order (specification section 4), each naming its holes and plug contacts; six worked out.

    K4 is the check that keeps 12 V off the buck's En, and K9 runs from the plug to the wire ends, so that it does
    not depend on counting holes.

    """
    generator: ModuleType = load_generator()
    checks: dict[str, Any] = {check.key: check for check in generator.METER_CHECKS}
    assert list(checks) == [f"K{number}" for number in range(1, 13)]
    assert checks["K1"].check == "Continuity: plug contact 1 to C12, 2 to C10, 3 to J5, 4 to H4, 5 to J3"
    # Red on the lower number: 1-2 rises only with red on contact 1 (with red on 2 the buck's body diodes conduct).
    assert checks["K2"].check == "Continuity between every pair of plug contacts, red on the lower number"
    assert checks["K2"].expect == (
        "none beeps, though 1-2 may chirp for a moment as a capacitor charges (resistance mode: 3-4 and 3-5 about "
        "10 kOhm, 4-5 about 20 kOhm, 1-2 rising)"
    )
    assert "C12 (or the buck's Vin pin) to A11 (or the buck's 5V pin)" in checks["K3"].check
    # Red on +12 V: the other way round the buck's body diode conducts (K5's reading), which some meters may chirp at.
    assert checks["K3"].check.startswith("Continuity, +12 V to the Pi's 5 V, red on +12 V: ")
    assert checks["K3"].expect == "no beep"
    assert (
        checks["K4"].check
        == "Continuity, +12 V to the buck's En: C12 (or the buck's Vin pin) to E13 (the buck's En pin)"
    )
    assert checks["K4"].expect == "no beep (resistance mode: about 100 kOhm, the module's own pull-up)"
    assert checks["K6"].expect == "no beep (resistance mode, red on A11: A11-A10 climbs to roughly 100 kOhm or more)"
    assert checks["K4"].catches == (
        "a bridge between rows 12 and 13, or between the Vin and En pads on top of the buck: it puts 12 V straight "
        "onto En, which destroys the buck and can short the unit's 12 V supply"
    )
    assert "red probe on A11" in checks["K5"].check and "black on C12" in checks["K5"].check
    assert checks["K5"].catches.startswith("a buck fitted the wrong way round or upside down")
    # A buck one row towards row 17 reads like a correct board in K5; K11, at the buck's own GND joint, catches it.
    assert checks["K5"].catches.endswith("or one row towards row 1 (both open)")
    assert "one row off" not in checks["K5"].catches
    assert "A11 (5 V) to A10 (GND); A5 (3.3 V) to A10" in checks["K6"].check
    assert "A5 to J5 (or the level converter's HV pin)" in checks["K7"].check
    assert "A3 to A4, A4 to A5" in checks["K7"].check
    assert checks["K7"].expect == "no beep on any"
    assert checks["K7"].catches == "5 V on 3.3 V, TX shorted to RX or RX shorted to 3.3 V"
    assert "red on A3, black on plug contact 5; then red on A4, black on plug contact 4" in checks["K8"].check
    assert checks["K9"].check == (
        "Continuity from the plug to the wire ends, red probe on the plug: plug contact 1 (+12 V), then plug contact "
        "3 (the unit's 5 V), to the female end of each of the seven wires"
    )
    assert checks["K9"].expect == (
        "no beep on any (contact 1 to the black wire may chirp for a moment as a capacitor charges)"
    )
    assert checks["K9"].catches == (
        "12 V or the unit's 5 V wired straight to any wire that goes to the Pi, wherever the mistake is; this check "
        "does not depend on counting holes"
    )
    # R1, then the level converter's pull-up from LV1 to LV through both joints: on the module's own pins the reading
    # would bypass them. Red on LV1: the other way round the transistor may conduct and lower it.
    assert checks["K10"].check == (
        "Resistance J9 to J15; then red in hole B3, black in hole B5 (the holes, not the module's pins)"
    )
    assert checks["K10"].expect == "about 1 kOhm; then about 10 kOhm, the module's own pull-up"
    assert checks["K10"].catches == (
        "a wrong resistor; if B3 to B5 is open, an open LV or LV1 joint: the unit never answers"
    )
    # The buck's own top joint, not hole E10, which is on the ground strip wherever the buck sits.
    assert checks["K11"].check == (
        "Continuity: C10 to A10, to the buck's GND joint on top and to D6 and F6 (the level converter's GND pins)"
    )
    assert checks["K11"].catches == "an open ground, a missing link, or the buck one row off"
    assert checks["K12"].check.endswith("pin 1 A5, 4 A11, 6 A10, 8 A3, 9 J16, 10 A4, 11 I9")
    assert {key for key, check in checks.items() if check.worked_out} == {"K2", "K4", "K5", "K6", "K8", "K10"}
    assert all(check.expect and check.catches for check in checks.values())
    # The pages look the checks up by name, never by key.
    assert generator.meter_check("12v-to-en").key == "K4" and generator.meter_check("resistor").key == "K10"
    with pytest.raises(KeyError):
        generator.meter_check("K4")


def test_k11_probes_the_bucks_own_gnd_joint_so_that_a_buck_one_row_off_fails_it() -> None:
    """K11 names no hole of the buck's: its GND joint leaves the ground strip when the buck sits a row off either way.

    Hole E10 is on the ground strip of row 10 wherever the buck sits, so a check at that hole beeps with the buck one
    row towards row 17, which K5 does not catch either (its two readings are then those of a correct board).
    """
    generator: ModuleType = load_generator()
    k11: Any = generator.meter_check("ground")
    gnd_hole: str = generator.hole_of("BUCK.GND")
    assert gnd_hole not in generator._page9_holes(k11.check) and "buck's GND joint on top" in k11.check
    ground_strip: tuple[int, str] = generator.strip_of(generator.core_for_net("GND").hole)
    assert generator.strip_of(gnd_hole) == ground_strip
    column, row = generator.split_hole(gnd_hole)
    for shift in (-1, 1):
        assert generator.strip_of(f"{column}{row + shift}") != ground_strip, shift
    assert "one row towards row 1 (both open)" in generator.meter_check("buck-way-round").catches
    assert k11.catches.endswith("or the buck one row off")


def test_the_links_insulation_lies_between_its_two_holes() -> None:
    """The link keeps about 9 mm of insulation: less than its holes' 10.16 mm spacing, more than one pitch less."""
    generator: ModuleType = load_generator()
    first, second = (generator.hole_mm(hole) for hole in generator.BOARD_LAYOUT.link)
    span: float = math.dist(first, second)
    assert span == pytest.approx(10.16)
    assert span - generator.MINI_BOARD.pitch < generator.LINK_INSULATION < span - 1.0
    assert generator.LINK_INSULATION < generator.LINK_OFFCUT


def test_first_power_readings_and_commands_are_the_specifications() -> None:
    """The readings with power on (section 8, steps 4 and 7) and the commands match the specification.

    The safety rules and what is proven are checked whole, against the specification's text, in
    tests/test_guide_pages_a.py.

    """
    generator: ModuleType = load_generator()
    assert generator.PROBE_GROUND == "LLC.GND_LV"
    first: list[tuple[str, str, str]] = [
        (reading.strip, reading.terminal, reading.expect) for reading in generator.FIRST_POWER_READINGS
    ]
    assert first == [
        (
            "+12 V",
            "BUCK.Vin",
            "9 to 13 V, the service manual's band; 12 to 13 V is usual, and anything in the band passes",
        ),
        ("the Pi's 5 V", "BUCK.5V", "4.9 to 5.25 V (the buck gives about 5.07 V)"),
        ("the unit's 5 V", "LLC.HV", "4.5 to 5.5 V (a rough band: no document gives one)"),
        ("the Pi's 3.3 V", "LLC.LV", "under 0.5 V (no Pi connected yet)"),
    ]
    running: list[tuple[str, str, str]] = [
        (reading.strip, reading.terminal, reading.expect) for reading in generator.RUNNING_READINGS
    ]
    assert running == [("+12 V", "BUCK.Vin", "9 to 13 V"), ("the Pi's 5 V", "BUCK.5V", "4.8 to 5.25 V")]
    assert len(generator.SAFETY_RULES) == 6
    assert generator.command("led-test").text == "curl -fsS -X POST http://127.0.0.1:8081/api/led/test"
    assert generator.command("state").text == 'curl "http://<pi>:8081/api/state?refresh=1"'
    assert (
        generator.command("uptime").text == "uptime -s" and generator.command("uptime").where == "on the Pi, over SSH"
    )
    assert generator.command("health").text == "curl http://<pi>:8081/api/health"
    assert generator.command("cores").text == "nproc" and generator.command("cores").expect == "prints 1"
    assert generator.command("poweroff").text == "sudo poweroff"
    # From your computer sudo asks for the password, which needs a terminal: ssh -t.
    assert generator.command("shutdown").text == "ssh -t pi@<pi> 'sudo poweroff'"
    assert generator.command("shutdown").where == "on your computer"
    assert generator.LED_TEST_BLINKS == 3 and generator.ONE_CORE_SETTING == "maxcpus=1"
    server: str = (REPO_ROOT / "src" / "ac_control" / "rpi_agent" / "server.py").read_text("utf-8")
    assert '"/api/led/test"' in server and '"/api/health"' in server
    bootstrap: str = (REPO_ROOT / "deploy" / "rpi-bootstrap.sh").read_text("utf-8")
    assert f"[{generator.BOOTSTRAP_STEPS}/{generator.BOOTSTRAP_STEPS}]" in bootstrap
    assert generator.ALL_CORES_OPT_OUT in bootstrap and generator.ONE_CORE_SETTING in bootstrap


def test_board_underside_numbers_every_joint_at_its_mirrored_hole(tmp_path: Path) -> None:
    """The underside view puts joint n's number on its hole, turned over left to right, for all 34 joints.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    pdf: Any = new_canvas(tmp_path / "underside.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    view: Any = generator.BoardView(x=300.0, y=400.0, scale=2.2 * PT_PER_MM, underside=True)
    generator._draw_board_underside(pdf, view)
    for number, hole in enumerate(SPEC_SOLDER_ORDER, 1):
        x, y = hole_xy(hole)
        expected: Point = (view.x - x * view.scale, view.y + y * view.scale)
        (badge,) = [item for item in recorder.find(str(number)) if math.dist(item.anchor[:1], expected[:1]) < 0.01]
        assert badge.anchor[1] == pytest.approx(expected[1] - badge.size * 0.36)
    with pytest.raises(ValueError, match="underside"):
        generator._draw_board_underside(pdf, view._replace(underside=False))


def test_module_drawings_label_every_pad_on_its_pad(tmp_path: Path) -> None:
    """Each module drawn alone prints every pad's label in line with its pad, inside the module.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    for module, pads in ((generator.LEVEL_CONVERTER, SPEC_LLC_PADS), (generator.BUCK_CONVERTER, SPEC_BUCK_PADS)):
        pdf: Any = new_canvas(tmp_path / f"{module.key}.pdf")
        recorder: CanvasRecorder = CanvasRecorder(pdf)
        scale: float = 6 * PT_PER_MM
        box: Box = generator._draw_module(pdf, 300.0, 400.0, scale, module)
        length, width = SPEC_OUTLINES[module.key]
        assert box == pytest.approx(
            (300 - length / 2 * scale, 400 - width / 2 * scale, 300 + length / 2 * scale, 400 + width / 2 * scale)
        )
        labels: list[DrawnString] = [item for item in recorder.strings if contains(box, item.box)]
        for pad in module.pads:
            pad_x: float = box[0] + pads[pad.key][0] * scale
            assert [item for item in labels if item.text == pad.label and item.anchor[0] == pytest.approx(pad_x)], pad


def test_case_plan_at_actual_size_puts_every_post_and_slot_where_the_case_has_them(tmp_path: Path) -> None:
    """At 100 % the plan is 84 x 82 mm, with each post and the floor tie's slots at the case's positions.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    pdf: Any = new_canvas(tmp_path / "case.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    x0, y0 = 300.0, 400.0
    extent: Box = generator._draw_case_plan(pdf, x0, y0, PT_PER_MM, labels=False)
    assert extent == pytest.approx((x0 - 42 * PT_PER_MM, y0 - 41 * PT_PER_MM, x0 + 42 * PT_PER_MM, y0 + 41 * PT_PER_MM))

    def circles_at(points: list[Point], radius_mm: float) -> None:
        """Require a circle of one radius at each case point.

        Args:
            points: Case mm.
            radius_mm: Radius in mm.

        """
        for px, py in points:
            assert [
                circle
                for circle in recorder.circles
                if math.dist((circle.x, circle.y), (x0 + px * PT_PER_MM, y0 + py * PT_PER_MM)) < 0.01
                and circle.radius == pytest.approx(radius_mm * PT_PER_MM)
            ], (px, py, radius_mm)

    lid: list[Point] = [(sx * 37.0, sy * 36.4) for sx in (-1, 1) for sy in (-1, 1)]
    pi: list[Point] = [(sx * 29.0, -21.5 + sy * 11.5) for sx in (-1, 1) for sy in (-1, 1)]
    board: list[Point] = [(sx * 20.32, 17.0) for sx in (-1, 1)]
    rests: list[Point] = [(sx * 22.225, 17.0 + sy * 15.875) for sx in (-1, 1) for sy in (-1, 1)]
    circles_at(lid, 3.5)
    circles_at(pi + board + rests, 2.75)
    circles_at(lid + pi + board, 1.05)
    pilots: list[Any] = [circle for circle in recorder.circles if circle.radius == pytest.approx(1.05 * PT_PER_MM)]
    assert len(pilots) == generator.TAPPED_HOLES
    for sy in (-1, 1):
        centre: Point = (x0 + 30.7 * PT_PER_MM, y0 + (4.0 + sy * 4.2) * PT_PER_MM)
        assert [
            rect
            for rect in recorder.rects
            if math.dist(((rect.box[0] + rect.box[2]) / 2, (rect.box[1] + rect.box[3]) / 2), centre) < 0.01
            and rect.box[2] - rect.box[0] == pytest.approx(3.6 * PT_PER_MM)
            and rect.box[3] - rect.box[1] == pytest.approx(2.8 * PT_PER_MM)
        ]


def test_pi_header_detail_marks_the_chosen_pins_in_their_colours(tmp_path: Path) -> None:
    """The enlarged header marks each chosen pin in its wire's colour, in the right row, and numbers it.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    pdf: Any = new_canvas(tmp_path / "header.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    detail: Any = generator.HeaderDetail(x=100.0, y=300.0, pitch=20.0, pairs=7, cut=260.0)
    marks: tuple[tuple[int, str], ...] = tuple((wire.pin, wire.colour_hex) for wire in generator.BOARD_LAYOUT.pi_wires)
    generator._draw_pi_header_detail(pdf, detail, marks)
    for pin, colour in marks:
        # Pin p is the ((p + 1) // 2)th of its row; even pins are in the upper, edge row.
        expected: Point = (100.0 + ((pin + 1) // 2 - 1) * 20.0, 300.0 + (20.0 if pin % 2 == 0 else 0.0))
        assert [c for c in recorder.circles if math.dist((c.x, c.y), expected) < 0.01 and c.fill == colour], pin
        assert recorder.find(str(pin)), pin
    with pytest.raises(ValueError, match="pins 1 to 14"):
        generator._draw_pi_header_detail(pdf, detail, ((16, "#000000"),))


def test_page_5_draws_the_bare_board_at_actual_size_with_a_50_mm_check(tmp_path: Path) -> None:
    """Card 1's board outline is 50.8 x 38.1 mm on paper, its holes are on ElectroCookie's grid, the bar is 50 mm.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 5, tmp_path)
    view: Any = generator.PAGE6_CHECK_VIEW
    assert view.scale == pytest.approx(PT_PER_MM) and not view.underside
    outline: list[Any] = [
        rect
        for rect in page.rects
        if rect.rounded
        and rect.box[2] - rect.box[0] == pytest.approx(50.8 * PT_PER_MM)
        and rect.box[3] - rect.box[1] == pytest.approx(38.1 * PT_PER_MM)
        and rect.fill == "#ffffff"
    ]
    assert len(outline) == 1
    centre: Point = ((outline[0].box[0] + outline[0].box[2]) / 2, (outline[0].box[1] + outline[0].box[3]) / 2)
    for hole in ("A1", "J17", "E9", "F9", "C12"):
        x, y = hole_xy(hole)
        expected: Point = (centre[0] + x * PT_PER_MM, centre[1] + y * PT_PER_MM)
        assert [
            c
            for c in page.circles
            if math.dist((c.x, c.y), expected) < 0.01 and c.radius == pytest.approx(0.6 * PT_PER_MM)
        ]
    assert [line for line in page.lines if abs(line[1][0] - line[0][0]) == pytest.approx(50 * PT_PER_MM)]
    for label in ("50.8 mm", "38.1 mm", "40.64 mm", "44.45 mm", "31.75 mm", "5.08 mm", "3.2 mm hole", "2.2 mm hole"):
        assert page.find(label), label


def test_page_5_names_every_used_hole_on_its_hole_in_the_enlarged_view(tmp_path: Path) -> None:
    """Each of the 34 used holes has its name printed on it, and no other hole is named in the drawing.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 5, tmp_path)
    view: Any = generator.PAGE6_TOP_VIEW
    assert view.scale > 2 * PT_PER_MM and not view.underside
    board: Box = (
        view.x - BOARD_HALF[0] * view.scale,
        view.y - BOARD_HALF[1] * view.scale,
        view.x + BOARD_HALF[0] * view.scale,
        view.y + BOARD_HALF[1] * view.scale,
    )
    named: dict[str, list[DrawnString]] = {}
    for item in page.within(board):
        if re.fullmatch(r"[A-J]\d{1,2}", item.text):
            named.setdefault(item.text, []).append(item)
    assert set(named) == set(SPEC_HOLES.values())
    for hole, items in named.items():
        x, y = hole_xy(hole)
        expected: Point = (view.x + x * view.scale, view.y + y * view.scale)
        assert len(items) == 1, hole
        box: Box = items[0].box
        assert ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2) == pytest.approx(expected, abs=1.2), hole


def test_page_5_ends_each_wire_at_a_disc_with_its_pi_pin(tmp_path: Path) -> None:
    """Below the column-A edge, each wire ends at a disc that names its Pi pin, in line with where it leaves.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 5, tmp_path)
    view: Any = generator.PAGE6_TOP_VIEW
    board_bottom: float = view.y - 19.05 * view.scale
    for wire in generator.BOARD_LAYOUT.pi_wires:
        exit_x: float = view.x + generator.pi_wire_board_route(wire)[-1][0] * view.scale
        discs: list[Any] = [
            circle
            for circle in page.circles
            if circle.fill == wire.colour_hex and circle.y < board_bottom and circle.x == pytest.approx(exit_x)
        ]
        assert len(discs) == 1, wire.pin
        assert [item for item in page.find(str(wire.pin)) if item.anchor[0] == pytest.approx(exit_x)], wire.pin
    # The two wires that start in the F-J half leave the board along empty rows: I9 along row 9, J16 along row 14.
    routes: dict[int, Any] = {wire.pin: generator.pi_wire_board_route(wire) for wire in generator.BOARD_LAYOUT.pi_wires}
    assert routes[11][-1][0] == pytest.approx(hole_xy("A9")[0])
    assert routes[9][-1][0] == pytest.approx(hole_xy("A14")[0])


def test_page_5_hole_table_lists_every_hole_with_what_goes_in_it(tmp_path: Path) -> None:
    """The table's rows pair each hole with its part, Pi pin or cable core, as the specification's table does.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 5, tmp_path)
    card: Box = (
        generator.MARGIN + generator.PAGE6_CHECK_W,
        generator.PAGE6_ROW_BOTTOM,
        generator.PAGE_W,
        generator.CONTENT_TOP,
    )
    cells: list[DrawnString] = page.within(card)

    def same_row(first: str, second: str) -> bool:
        """Say whether two cells are printed on one baseline of the table.

        Args:
            first: Text of one cell's first line.
            second: Text of the other's.

        Returns:
            True when they share a baseline.

        """
        lows: list[float] = [item.anchor[1] for item in cells if item.text == first]
        highs: list[float] = [item.anchor[1] for item in cells if item.text == second]
        return any(abs(low - high) < 0.01 for low in lows for high in highs)

    for hole, what, net in (
        ("D3 to D8", "level converter LV1, LV2, LV, GND, LV3, LV4", "PI_TX, PI_RX, 3V3, GND, -, -"),
        ("F3 to F8", "level converter HV1, HV2, HV, GND, HV3, HV4", "UNIT_RX, UNIT_TX, 5V_HV, GND, -, -"),
        ("E10 to E13", "buck GND, 5V, Vin, En", "GND, 5V_PI, VIN, -"),
        ("J9 and J15", "R1, 1 kOhm", "LED_DRIVE, LED_MID"),
        ("H15", "LED anode", "LED_MID"),
        ("H16", "LED cathode", "LED_RETURN"),
        ("B6 and B10", "insulated link", "GND"),
    ):
        row: list[DrawnString] = [item for item in cells if item.text == hole]
        assert len(row) == 1, hole
        line: list[str] = [
            item.text
            for item in cells
            if abs(item.anchor[1] - row[0].anchor[1]) < 30 and item.anchor[1] <= row[0].anchor[1] + 0.01
        ]
        joined: str = " ".join(line)
        assert what in joined and net.split(",")[0] in joined, (hole, joined)
    for pin, (hole, _, _) in CONFIRMED_WIRES.items():
        signal: str = next(wire.signal for wire in generator.BOARD_LAYOUT.pi_wires if wire.pin == pin)
        assert same_row(hole, f"wire to Pi pin {pin}, {signal}"), pin
    for pin, signal, colour, _ in SPEC_CN105:
        assert same_row(CONFIRMED_CORES[pin][0], f"cable core {colour}: CN105 pin {pin} ({signal})"), pin
    assert page.find("34 holes are soldered under the board, and 16 pads on top of the two modules.")
    text: str = " ".join(page.text().split())
    assert "Rows 1, 2 and 17 carry nothing; a dash for a net in card 2 means the pin only holds its module." in text


def test_page_5_strip_check_names_holes_on_the_right_strips(tmp_path: Path) -> None:
    """The bare-board meter check pairs holes on one strip (beeps), across the gap and on the next row (silent).

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    sentence: str = generator._page6_strip_check(generator.BOARD_LAYOUT)
    beep: re.Match[str] | None = re.search(r"([A-J]\d+) to ([A-J]\d+) beeps", sentence)
    silent: list[tuple[str, str]] = re.findall(r"([A-J]\d+) to ([A-J]\d+) stays silent", sentence)
    assert beep is not None and len(silent) == 2
    assert strip(beep.group(1)) == strip(beep.group(2)) and beep.group(1) != beep.group(2)
    across, next_row = silent
    assert strip(across[0])[0] == strip(across[1])[0] and strip(across[0])[1] != strip(across[1])[1]
    assert strip(next_row[0])[1] == strip(next_row[1])[1] and abs(strip(next_row[0])[0] - strip(next_row[1])[0]) == 1
    assert sentence.split()[0:2] == ["Then", "the"]
    page: str = record_page(generator, 5, tmp_path).text()
    assert beep.group(0) in page and f"{across[0]} to {across[1]}" in page


def test_page_5_text_does_not_overlap_and_stays_in_its_cards(tmp_path: Path) -> None:
    """No two strings on page 5 overlap, and every string in the content area stays inside a card or gate note.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    page: CanvasRecorder = record_page(generator, 5, tmp_path)
    assert overlapping_strings(page.strings) == []
    view: Any = generator.PAGE6_TOP_VIEW
    card_3: Box = (
        generator.MARGIN,
        generator.CONTENT_BOTTOM + 24.0,
        generator.PAGE_W - generator.MARGIN,
        generator.PAGE6_ROW_BOTTOM - 28,
    )
    strings: list[DrawnString] = page.within(card_3)
    legend: list[DrawnString] = [item for item in strings if item.size >= 7.5]
    drawing_right: float = max(
        view.x + BOARD_HALF[0] * view.scale,
        *(item.box[2] for item in page.find("jacket, to CN105")),
        *(rect.box[2] for rect in page.rects if rect.fill == "#111827" and contains(card_3, rect.box)),
    )
    assert legend and min(item.box[0] for item in legend) > drawing_right + 4
    cards: list[Any] = [rect for rect in page.rects if rect.rounded and rect.fill == generator.CARD_FILL]
    assert len(cards) == 3
    note_fills: set[str] = {fill for fill, _, _ in generator.NOTE_TONES.values()}
    holders: list[Box] = [card.box for card in cards] + [
        rect.box for rect in page.rects if rect.rounded and rect.fill in note_fills
    ]
    body: list[DrawnString] = [
        item for item in page.strings if generator.CONTENT_BOTTOM < item.box[1] < generator.CONTENT_TOP
    ]
    for item in body:
        assert any(contains(holder, item.box) for holder in holders), item.text


def test_note_and_step_helpers_wrap_number_and_refuse_to_overflow(tmp_path: Path) -> None:
    """A note sizes its box to its wrapped text with a bold lead-in; numbered steps print 1, 2, 3 beside the text.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    pdf: Any = new_canvas(tmp_path / "notes.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    text: str = "Switch the breaker off before you open the unit, plug the cable in or pull it out. " * 2
    bottom: float = generator._draw_note(pdf, 40, 700, 200, "Breaker off.", text, "stop")
    lines: int = len(
        [item for item in recorder.strings if item.font == "Helvetica" and item.size == generator.BODY_SIZE]
    )
    assert lines > 2
    assert bottom == pytest.approx(700 - 7 - (generator.BODY_SIZE + 2.0) * lines)
    (title,) = recorder.find("Breaker off.")
    assert title.font == "Helvetica-Bold" and title.fill == generator.NOTE_TONES["stop"][1]
    with pytest.raises(ValueError, match="too low"):
        generator._draw_note(pdf, 40, 120, 200, "Breaker off.", text, "stop", bottom=100)
    steps: tuple[str, ...] = ("Strip 3 mm.", "Tin the end.", f"Check it on {generator.page_ref('meter-checks')}.")
    end: float = generator._draw_steps(pdf, 300, 500, 200, steps)
    numbers: list[DrawnString] = [item for item in recorder.strings if item.text in ("1", "2", "3")]
    assert [item.text for item in numbers] == ["1", "2", "3"]
    assert [item.anchor[1] for item in numbers] == sorted((item.anchor[1] for item in numbers), reverse=True)
    for number, step in zip(numbers, steps, strict=True):
        (body,) = recorder.find(step)
        assert body.anchor[1] == number.anchor[1] and body.box[0] > number.box[2]
    assert end < numbers[-1].anchor[1]
    assert ("page-13", recorder.links[-1][1]) == recorder.links[-1]
    with pytest.raises(ValueError, match="too low"):
        generator._draw_steps(pdf, 300, 60, 200, steps, bottom=50)


def test_board_top_view_without_labels_or_routes_marks_each_used_hole(tmp_path: Path) -> None:
    """The plain top view (for a small board in the case) marks every used hole, names none and draws no wire ends.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    pdf: Any = new_canvas(tmp_path / "plain.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    view: Any = generator.BoardView(x=300.0, y=400.0, scale=3.0, underside=False)
    extent, labels = generator._draw_board_top(pdf, view, pills=False, routes=False)
    assert labels == []
    assert extent == pytest.approx((300 - 25.4 * 3, 400 - 19.05 * 3, 300 + 25.4 * 3, 400 + 19.05 * 3))
    for hole in SPEC_HOLES.values():
        x, y = hole_xy(hole)
        assert [
            circle
            for circle in recorder.circles
            if math.dist((circle.x, circle.y), (300 + x * 3, 400 + y * 3)) < 0.01 and circle.fill == "#e2e8f0"
        ], hole
    assert not [item for item in recorder.strings if re.fullmatch(r"[A-J]\d{1,2}", item.text)]
    with pytest.raises(ValueError, match="component side"):
        generator._draw_board_top(pdf, view._replace(underside=True))
