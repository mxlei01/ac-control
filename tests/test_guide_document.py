"""Check the whole guide at once: every string inside a card, and the recorder the page tests rely on.

The page tests see a page's text only through `tests.guide_support.CanvasRecorder`. These tests make sure that nothing
the guide prints escapes it: no text drawn a way the recorder cannot see, no size it misreads, and no line left between
the cards or under them, where a reader's eye does not look for it.

"""

from __future__ import annotations

import ast
import os
import py_compile
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests import guide_support
from tests.guide_support import (
    GENERATOR,
    Box,
    CanvasRecorder,
    DrawnString,
    card_boxes,
    contains,
    load_generator,
    new_canvas,
    record_document,
)

# The page frame's own strings: the title, subtitle and page number in the header band, and the footer's two lines.
FOOTER_LEFT: str = "ac-control: the CN105-powered controller, build guide"
FOOTER_RIGHT: str = "UART 2400 8E1 on /dev/serial0 | LED: GPIO17 (Pi pin 11)"
# The fills of the boxed notes (info, warn, stop): a note's box is sized to its own lines, so it holds its text.
NOTE_FILLS: frozenset[str] = frozenset({"#ecfdf5", "#fffbeb", "#fef2f2"})


def test_every_string_but_the_page_frame_lies_inside_a_card(tmp_path: Path) -> None:
    """On every page, each string other than the header's three and the footer's two lies inside a card or a note.

    A card is a rounded box with a title bar of its own width across its top; a note is a boxed note such as page 4's
    opening one. Nothing is filtered by height, so a line that runs out of a card's bottom into the footer band fails
    as surely as one between two cards.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    for page, recorder in zip(generator.GUIDE_PAGES, record_document(generator, tmp_path), strict=True):
        frame: dict[str, int] = {
            page.title: 1,
            page.subtitle: 1,
            f"Page {page.number} of 22": 1,
            FOOTER_LEFT: 1,
            FOOTER_RIGHT: 1,
        }
        cards: list[Box] = card_boxes(recorder)
        assert len(cards) >= 2, page.key
        cards += [rect.box for rect in recorder.rects if rect.rounded and rect.fill in NOTE_FILLS]
        for item in recorder.strings:
            if frame.get(item.text):
                frame[item.text] -= 1
                in_header: bool = item.box[1] >= generator.PAGE_H - generator.HEADER_H
                in_footer: bool = item.box[3] <= 28
                assert in_header or in_footer, (page.key, item.text)
                continue
            assert any(contains(card, item.box, slack=0.0) for card in cards), (page.key, item.text, item.box)
        assert not any(frame.values()), (page.key, frame)
        if 3 <= page.number <= 21:
            step: int = page.number - 2
            assert page.title.startswith(f"Step {step}: ")
            expected_gate: str = "Installation complete:" if step == 19 else f"Check before Step {step + 1}:"
            (gate,) = recorder.find(expected_gate)
            assert gate.fill == "#0f766e" and gate.font == "Helvetica-Bold"
            assert any(
                rect.rounded and rect.fill == "#ecfdf5" and contains(rect.box, gate.box) for rect in recorder.rects
            )


def test_the_recorder_refuses_text_objects_and_reads_the_printed_size(tmp_path: Path) -> None:
    """Text drawn through a text object fails the test that draws it; a scaled page's text is recorded smaller.

    Args:
        tmp_path: Per-test temporary directory.

    """
    pdf: Any = new_canvas(tmp_path / "recorder.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    pdf.setFont("Helvetica", 8)
    pdf.drawString(100, 100, "seen")
    (seen,) = recorder.find("seen")
    assert seen.size == pytest.approx(8)
    with pytest.raises(AssertionError, match="text object|beginText"):
        pdf.beginText(100, 200)
    with pytest.raises(AssertionError, match="drawText"):
        pdf.drawText(object())
    pdf.saveState()
    pdf.scale(0.5, 0.5)
    pdf.drawString(100, 100, "halved")
    pdf.restoreState()
    pdf.saveState()
    pdf.translate(300, 300)
    pdf.rotate(90)
    pdf.drawCentredString(0, 0, "turned")
    pdf.restoreState()
    (halved,) = recorder.find("halved")
    (turned,) = recorder.find("turned")
    assert halved.size == pytest.approx(4) and turned.size == pytest.approx(8)


def test_the_guide_draws_text_only_through_its_own_helpers() -> None:
    """The generator never uses ReportLab's text objects, its Platypus paragraphs or a scaling transform.

    Text drawn those ways would reach the PDF without passing the recorder's checks of size, glyphs and place.

    """
    tree: ast.Module = ast.parse(GENERATOR.read_text("utf-8"))
    called: set[str] = {
        node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    named: set[str] = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    imported: set[str] = {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names
    }
    assert not {"beginText", "drawText", "textObject", "scale", "drawOn", "wrapOn"} & called
    assert not {"Paragraph", "Frame", "SimpleDocTemplate"} & (named | imported)


def test_load_generator_compiles_the_source_and_never_trusts_stale_bytecode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An edit that keeps the generator's size and time reaches the loaded module, as stale bytecode would not.

    The test writes a copy of the generator and its bytecode cache, then edits the copy without changing its size or
    time, the case the project notes warn about: Python's own loader would trust the cache and miss the edit.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Points the loader at the copy.

    """
    source: str = GENERATOR.read_text("utf-8")
    assert source.count('PI_USER: str = "pi"') == 1
    copy: Path = tmp_path / "generate_guide_pdf.py"
    copy.write_text(source, "utf-8")
    stamp: float = time.time() - 100
    os.utime(copy, (stamp, stamp))
    py_compile.compile(str(copy), doraise=True)
    copy.write_text(source.replace('PI_USER: str = "pi"', 'PI_USER: str = "xx"'), "utf-8")
    os.utime(copy, (stamp, stamp))
    monkeypatch.setattr(guide_support, "GENERATOR", copy)
    assert guide_support.load_generator().PI_USER == "xx"


def test_the_guide_never_says_the_led_follows_the_unit(tmp_path: Path) -> None:
    """No page claims the LED shows the unit's state as it changes: it shows what the agent last read.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = load_generator()
    for page, recorder in zip(generator.GUIDE_PAGES, record_document(generator, tmp_path), strict=True):
        text: str = " ".join(recorder.text().split()).lower()
        for claim in ("lit while the unit is on", "dark while it is off", "follows the unit", "shows the unit's state"):
            assert claim not in text, (page.key, claim)
    strings: list[DrawnString] = [
        item
        for recorder in record_document(generator, tmp_path)
        for item in recorder.strings
        if "power state the agent last read" in item.text
    ]
    assert len(strings) == 1
