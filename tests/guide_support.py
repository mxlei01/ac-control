"""Shared tools for the guide tests: load the guide and case generators, and record what a page draws.

A page test draws one page on a fresh canvas with `record_page` and inspects what it drew:

    generator = load_generator()
    page = record_page(generator, 6, tmp_path)
    assert "D3 to D8" in page.text()
    centred = page.find("A3")          # every string "A3", with its font, size and page box
    assert not overlapping_strings(page.strings)

`DrawnString.box` is the string's box on the page, through any transform, so rotated text is placed correctly, and
`DrawnString.size` is the size it prints at once the transform has scaled it. Text drawn any other way than the three
string methods (a ReportLab text object) fails the test that draws it. `card_boxes` finds the titled cards.
`load_case_generator` and `build_case` run `enclosure/generate_case.py` against recording stand-ins for Blender.

"""

from __future__ import annotations

import importlib.util
import math
import re
import sys
from collections.abc import Callable
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple, TypeAlias

import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
GENERATOR: Path = REPO_ROOT / "docs" / "hardware" / "generate_guide_pdf.py"
CASE_GENERATOR: Path = REPO_ROOT / "enclosure" / "generate_case.py"
COMMITTED_PDF: Path = REPO_ROOT / "docs" / "hardware" / "ac-control-soldering-and-setup-guide.pdf"
# Points per millimetre at 100 %.
PT_PER_MM: float = 72 / 25.4

Point: TypeAlias = tuple[float, float]
Box: TypeAlias = tuple[float, float, float, float]

# Round 3, corrected after the safety review (specification 2.1): the LED sits low again, its rim 2 mm above the board.
# The tall LED's method (a strip of card, tape over its dome, a height band, straight legs checked again on later
# pages) and its figures (12 mm up, its tip 2.1 mm under the lid, seen from about 40 degrees off) are withdrawn;
# nothing may promise that the LED can be seen from the side.
TALL_LED_PATTERNS: tuple[str, ...] = (
    r"\bstrip of card\b",
    r"\bcard (?:strip|gauge)\b",
    r"\bstiff card\b",
    r"\bdome\b",
    r"\blegs? (?:straight|uncut)\b",
    r"\bcut the legs\b",
    r"\blean(?:s|ing)? towards the buck\b",
    r"\bstand(?:s|ing)? (?:tall|straight up)\b",
    r"\bsoldered (?:standing )?tall\b",
    r"\b11\.5 to 12\.5\b",
    # The withdrawn height in every way a sentence gives it, under the rim included (the final safety review).
    r"\b12 mm (?:above the board|legs|tall|wide|up|under (?:its|the) rim)\b",
    r"\brim 12 mm\b",
    r"\bbare for 12 mm\b",
    r"\b3\.8 mm from the buck\b",
    r"\b13\.6 mm\b",
    r"\b20\.89? mm\b",
    r"\b2\.11? mm under\b",
    r"\b41\.6 ?(?:°|degrees)",
    r"\babout 40 ?(?:°|degrees)",
    r"\bseen from (?:up to )?about \d+",
    r"\b\d+ ?(?:°|degrees) to the side\b",
    r"\bshows from the side\b",
)
# The retired vocabulary of the build specification (section 0, rule 5). "Hold" is retired as a status (on hold,
# held for later); "hold the probes" as a verb is fine.
RETIRED_PATTERNS: tuple[str, ...] = (
    r"\bbench build",
    r"\bbench case",
    r"\bbb170\b",
    r"\bsolderless\b",
    r"\bwindow-lid build",
    r"\bpanel-lid build",
    r"\bsoldered mini build",
    r"\bcn105 stays unplugged",
    r"\bstays unplugged\b",
    r"\bpending verification\b",
    r"\bcandidate level shifter\b",
    r"\bon hold\b",
    r"\(hold\)",
    r"\bstatus:?\s+hold\b",
    r"\bhold\s+(?:status|pending|until verified)\b",
    r"^hold$",
    # Round 3 (2026-12-03): the lid is closed but for one 8 mm opening over the LED, so nothing may speak of a window
    # in it or of probing through it.
    r"\bwindows?\b",
    r"\bthrough the lid\b",
    *TALL_LED_PATTERNS,
)
# Any claim that the LED's long lead is its anode: on the MV5754A the longer lead is the cathode.
LONG_LEAD_ANODE_PATTERNS: tuple[str, ...] = (
    r"\blong(?:er)?[- ](?:lead|leg)\b[^.;:]*?(?:\banode\b|\bpositive\b|\(\+\))",
    r"(?:\banode\b|\bpositive\b)[^.;:]*?\blong(?:er)?[- ](?:lead|leg)\b",
    r"\+\s*\(?long(?:er)?[- ](?:lead|leg)",
)


def load_generator() -> ModuleType:
    """Load the guide generator fresh from its source text.

    The source is compiled every time, never read from `__pycache__`: an edit that is undone keeps the file's size and
    time, and Python would then trust the stale bytecode of the edit.

    Returns:
        The loaded `generate_guide_pdf` module.

    """
    module: ModuleType = ModuleType("generate_guide_pdf")
    module.__file__ = str(GENERATOR)
    exec(compile(GENERATOR.read_text("utf-8"), str(GENERATOR), "exec"), module.__dict__)
    return module


class DrawnString(NamedTuple):
    """One string a page drew.

    Attributes:
        text: The string.
        anchor: The page point passed to the call: left end, centre or right end, as `align` says.
        align: `left`, `centre` or `right`.
        font: Font name.
        size: Font size.
        fill: Fill colour as `#rrggbb`.
        box: Page box `(x0, y0, x1, y1)` from descender to cap height, through the transform in force.

    """

    text: str
    anchor: Point
    align: str
    font: str
    size: float
    fill: str
    box: Box


class DrawnCircle(NamedTuple):
    """One circle a page drew, in page coordinates.

    Attributes:
        x: Centre x.
        y: Centre y.
        radius: Radius.
        fill: Fill colour in force, as `#rrggbb`.
        filled: The circle was filled, not only outlined.
        stroke: Stroke colour in force, as `#rrggbb`.

    """

    x: float
    y: float
    radius: float
    fill: str
    filled: bool = True
    stroke: str = ""


class DrawnRect(NamedTuple):
    """One rectangle or rounded rectangle a page drew, as its page box.

    Attributes:
        box: `(x0, y0, x1, y1)`.
        fill: Fill colour in force, as `#rrggbb`.
        rounded: Drawn with `roundRect`.
        stroke: Stroke colour in force, as `#rrggbb`.

    """

    box: Box
    fill: str
    rounded: bool
    stroke: str = ""


class DrawnShape(NamedTuple):
    """One path a page drew with `drawPath`, in page coordinates.

    Attributes:
        points: Where each move, line and curve ends, in order.
        stroke: Stroke colour as `#rrggbb`, when stroked.
        fill: Fill colour as `#rrggbb`, when filled.

    """

    points: tuple[Point, ...]
    stroke: str | None
    fill: str | None


def _flag(args: tuple[Any, ...], kwargs: dict[str, Any], name: str, index: int, default: int) -> bool:
    """Read a canvas call's `stroke` or `fill` flag, given by position or by name.

    Args:
        args: The call's positional arguments after the shape's own.
        kwargs: Its keyword arguments.
        name: `stroke` or `fill`.
        index: Its position among `args`.
        default: The canvas method's default.

    Returns:
        Whether the flag is on.

    """
    return bool(kwargs.get(name, args[index] if len(args) > index else default))


def _hex(colour: Any) -> str:
    """Write a ReportLab colour as `#rrggbb`.

    Args:
        colour: A ReportLab colour, or an RGB tuple of fractions.

    Returns:
        The colour.

    """
    if isinstance(colour, tuple):
        return "#" + "".join(f"{round(component * 255):02x}" for component in colour)
    return "#" + colour.hexval()[2:].lower()


class CanvasRecorder:
    """Wrap a canvas's text, shape and link calls and record them in page coordinates."""

    def __init__(self, pdf: canvas.Canvas) -> None:
        """Start recording on a canvas; the wrappers are instance attributes, so the canvas is not shared.

        Args:
            pdf: Canvas to wrap.

        """
        self.pdf: canvas.Canvas = pdf
        self.strings: list[DrawnString] = []
        self.circles: list[DrawnCircle] = []
        self.rects: list[DrawnRect] = []
        self.lines: list[tuple[Point, Point]] = []
        self.links: list[tuple[str, Box]] = []
        self.shapes: list[DrawnShape] = []
        # ReportLab's string methods draw through a text object themselves; outside them, a text object places text
        # where no recorder sees it, so a page that uses one fails at once.
        self._in_string: bool = False
        for method in ("beginText", "drawText"):
            setattr(pdf, method, self._guarded(method, getattr(pdf, method)))
        for method, align in (("drawString", "left"), ("drawCentredString", "centre"), ("drawRightString", "right")):
            setattr(pdf, method, self._text_wrapper(getattr(pdf, method), align))
        draw_circle: Callable[..., None] = pdf.circle
        draw_path: Callable[..., None] = pdf.drawPath
        draw_rect: Callable[..., None] = pdf.rect
        draw_round_rect: Callable[..., None] = pdf.roundRect
        draw_line: Callable[..., None] = pdf.line
        link_rect: Callable[..., None] = pdf.linkRect

        def circle(x: float, y: float, radius: float, *args: Any, **kwargs: Any) -> None:
            """Record a circle, then draw it.

            Args:
                x: Centre x.
                y: Centre y.
                radius: Radius.
                *args: Further positional arguments of `circle`.
                **kwargs: Further keyword arguments of `circle`.

            """
            a, b, *_ = self.matrix()
            page_x, page_y = self.to_page(x, y)
            filled: bool = _flag(args, kwargs, "fill", 1, 0)
            self.circles.append(
                DrawnCircle(page_x, page_y, radius * (a * a + b * b) ** 0.5, self.fill(), filled, self.stroke())
            )
            draw_circle(x, y, radius, *args, **kwargs)

        def rect(x: float, y: float, width: float, height: float, *args: Any, **kwargs: Any) -> None:
            """Record a rectangle, then draw it.

            Args:
                x: Left edge.
                y: Bottom edge.
                width: Width.
                height: Height.
                *args: Further positional arguments of `rect`.
                **kwargs: Further keyword arguments of `rect`.

            """
            self.rects.append(DrawnRect(self.page_box(x, y, x + width, y + height), self.fill(), False, self.stroke()))
            draw_rect(x, y, width, height, *args, **kwargs)

        def round_rect(x: float, y: float, width: float, height: float, *args: Any, **kwargs: Any) -> None:
            """Record a rounded rectangle, then draw it.

            Args:
                x: Left edge.
                y: Bottom edge.
                width: Width.
                height: Height.
                *args: Further positional arguments of `roundRect`.
                **kwargs: Further keyword arguments of `roundRect`.

            """
            self.rects.append(DrawnRect(self.page_box(x, y, x + width, y + height), self.fill(), True, self.stroke()))
            draw_round_rect(x, y, width, height, *args, **kwargs)

        def line(x1: float, y1: float, x2: float, y2: float) -> None:
            """Record a straight line, then draw it.

            Args:
                x1: Start x.
                y1: Start y.
                x2: End x.
                y2: End y.

            """
            self.lines.append((self.to_page(x1, y1), self.to_page(x2, y2)))
            draw_line(x1, y1, x2, y2)

        def link(contents: str, destination: str, area: Box, *args: Any, **kwargs: Any) -> None:
            """Record an internal link, then add it.

            Args:
                contents: Link text.
                destination: Bookmark name.
                area: Its rectangle.
                *args: Further positional arguments of `linkRect`.
                **kwargs: Further keyword arguments of `linkRect`.

            """
            self.links.append((destination, area))
            link_rect(contents, destination, area, *args, **kwargs)

        def path(shape: Any, *args: Any, **kwargs: Any) -> None:
            """Record a path's end points and colours, then draw it.

            Args:
                shape: The ReportLab path.
                *args: Further positional arguments of `drawPath` (stroke, fill).
                **kwargs: Further keyword arguments of `drawPath`.

            """
            points: list[Point] = []
            for operation in shape._code:
                *values, operator = operation.split()
                if operator in ("m", "l", "c"):
                    points.append(self.to_page(float(values[-2]), float(values[-1])))
            stroke: str | None = self.stroke() if _flag(args, kwargs, "stroke", 0, 1) else None
            fill: str | None = self.fill() if _flag(args, kwargs, "fill", 1, 0) else None
            self.shapes.append(DrawnShape(tuple(points), stroke, fill))
            draw_path(shape, *args, **kwargs)

        pdf.circle = circle
        pdf.rect = rect
        pdf.roundRect = round_rect
        pdf.line = line
        pdf.linkRect = link
        pdf.drawPath = path

    def _guarded(self, method: str, original: Callable[..., Any]) -> Callable[..., Any]:
        """Wrap a text-object method so that only the recorded string methods may use it.

        Args:
            method: The method's name.
            original: The canvas's own method.

        Returns:
            The wrapper.

        """

        def guard(*args: Any, **kwargs: Any) -> Any:
            """Call the method from inside a recorded string method, and fail anywhere else.

            Args:
                *args: Positional arguments of the method.
                **kwargs: Keyword arguments of the method.

            Returns:
                What the method returns.

            Raises:
                AssertionError: When the page itself calls it: such text escapes every check on the guide's text.

            """
            if not self._in_string:
                raise AssertionError(f"The guide drew text with canvas.{method}; use the string methods (_text).")
            return original(*args, **kwargs)

        return guard

    def _text_wrapper(self, draw: Callable[..., None], align: str) -> Callable[..., None]:
        """Make a wrapper for one of the three string methods.

        Args:
            draw: The canvas method to call afterwards.
            align: How that method aligns its text.

        Returns:
            The wrapper.

        """

        def record(x: float, y: float, text: str, *args: Any, **kwargs: Any) -> None:
            """Record a string with its font, size, colour and page box, then draw it.

            Args:
                x: X in the current user space.
                y: Y in the current user space.
                text: Text.
                *args: Further positional arguments of the string method.
                **kwargs: Further keyword arguments of the string method.

            """
            font: str = self.pdf._fontname
            size: float = self.pdf._fontsize
            width: float = pdfmetrics.stringWidth(text, font, size)
            left: float = {"left": x, "centre": x - width / 2, "right": x - width}[align]
            box: Box = self.page_box(left, y - 0.21 * size, left + width, y + 0.72 * size)
            # The size as printed: a transform that scales the page scales the text with it.
            a, b, c, d, *_ = self.matrix()
            printed: float = size * math.sqrt(abs(a * d - b * c))
            self.strings.append(DrawnString(text, self.to_page(x, y), align, font, printed, self.fill(), box))
            self._in_string = True
            try:
                draw(x, y, text, *args, **kwargs)
            finally:
                self._in_string = False

        return record

    def matrix(self) -> tuple[float, ...]:
        """Give the transform in force.

        Returns:
            ReportLab's `(a, b, c, d, e, f)` from user space to the page.

        """
        return tuple(self.pdf._currentMatrix)

    def to_page(self, x: float, y: float) -> Point:
        """Map a point of the current user space to the page.

        Args:
            x: User-space x.
            y: User-space y.

        Returns:
            The page coordinates.

        """
        a, b, c, d, e, f = self.matrix()
        return a * x + c * y + e, b * x + d * y + f

    def page_box(self, x0: float, y0: float, x1: float, y1: float) -> Box:
        """Map a user-space box to the page box that holds it.

        Args:
            x0: Left.
            y0: Bottom.
            x1: Right.
            y1: Top.

        Returns:
            `(x0, y0, x1, y1)` on the page.

        """
        corners: list[Point] = [self.to_page(x, y) for x in (x0, x1) for y in (y0, y1)]
        xs: list[float] = [point[0] for point in corners]
        ys: list[float] = [point[1] for point in corners]
        return min(xs), min(ys), max(xs), max(ys)

    def fill(self) -> str:
        """Name the fill colour in force.

        Returns:
            The colour as `#rrggbb`.

        """
        return _hex(self.pdf._fillColorObj)

    def stroke(self) -> str:
        """Name the stroke colour in force.

        Returns:
            The colour as `#rrggbb`.

        """
        return _hex(self.pdf._strokeColorObj)

    def texts(self) -> list[str]:
        """List every string in drawing order.

        Returns:
            The strings.

        """
        return [item.text for item in self.strings]

    def text(self) -> str:
        """Give the page's text as a reader takes it in: every string in drawing order, one space apart.

        Returns:
            The text.

        """
        return " ".join(self.texts())

    def find(self, text: str) -> list[DrawnString]:
        """Find every drawing of one exact string.

        Args:
            text: The string.

        Returns:
            Its drawings.

        """
        return [item for item in self.strings if item.text == text]

    def within(self, box: Box) -> list[DrawnString]:
        """List the strings whose boxes lie inside a page area.

        Args:
            box: `(x0, y0, x1, y1)`.

        Returns:
            The strings.

        """
        return [item for item in self.strings if contains(box, item.box)]


def new_canvas(path: Path) -> canvas.Canvas:
    """Make a letter-size canvas like the guide's, which the tests draw on and never save.

    Args:
        path: Unsaved PDF path.

    Returns:
        The canvas.

    """
    return canvas.Canvas(str(path), pagesize=letter, invariant=1)


def record_page(generator: ModuleType, number: int, tmp_path: Path) -> CanvasRecorder:
    """Draw one page of the guide on a fresh canvas and record it.

    Args:
        generator: Loaded guide generator.
        number: Page number.
        tmp_path: Directory for the unsaved PDF.

    Returns:
        What the page drew.

    """
    pdf: canvas.Canvas = new_canvas(tmp_path / f"page-{number}.pdf")
    recorder: CanvasRecorder = CanvasRecorder(pdf)
    generator.PAGES[number - 1](pdf)
    return recorder


def record_document(generator: ModuleType, tmp_path: Path) -> list[CanvasRecorder]:
    """Draw and record every page of the guide.

    Args:
        generator: Loaded guide generator.
        tmp_path: Directory for the unsaved PDFs.

    Returns:
        One recorder per page, page 1 first.

    """
    return [record_page(generator, number, tmp_path) for number in range(1, len(generator.PAGES) + 1)]


def card_boxes(recorder: CanvasRecorder, title_h: float = 22.0) -> list[Box]:
    """Find a page's cards: rounded boxes with a title bar of their own width across their top.

    Args:
        recorder: What the page drew.
        title_h: Height of a card's title bar.

    Returns:
        Each card's box.

    """
    rounded: list[DrawnRect] = [rect for rect in recorder.rects if rect.rounded]
    cards: list[Box] = []
    for card in rounded:
        x0, y0, x1, y1 = card.box
        if y1 - y0 <= title_h + 1:
            continue
        bars: list[DrawnRect] = [
            bar
            for bar in rounded
            if bar is not card
            and abs(bar.box[0] - x0) < 0.01
            and abs(bar.box[2] - x1) < 0.01
            and abs(bar.box[3] - y1) < 0.01
            and abs(bar.box[3] - bar.box[1] - title_h) < 0.01
        ]
        if bars:
            cards.append(card.box)
    return cards


def contains(outer: Box, inner: Box, slack: float = 0.5) -> bool:
    """Say whether one box lies inside another.

    Args:
        outer: The containing box.
        inner: The contained box.
        slack: Allowed overhang in points.

    Returns:
        True when it does.

    """
    return (
        inner[0] >= outer[0] - slack
        and inner[1] >= outer[1] - slack
        and inner[2] <= outer[2] + slack
        and inner[3] <= outer[3] + slack
    )


def boxes_overlap(first: Box, second: Box) -> bool:
    """Say whether two boxes overlap.

    Args:
        first: `(x0, y0, x1, y1)`.
        second: `(x0, y0, x1, y1)`.

    Returns:
        True when they share any area.

    """
    return first[0] < second[2] and second[0] < first[2] and first[1] < second[3] and second[1] < first[3]


def overlapping_strings(strings: list[DrawnString]) -> list[tuple[DrawnString, DrawnString]]:
    """Find every pair of strings whose boxes overlap.

    Args:
        strings: Recorded strings.

    Returns:
        The overlapping pairs.

    """
    return [
        (first, second)
        for index, first in enumerate(strings)
        for second in strings[index + 1 :]
        if boxes_overlap(first.box, second.box)
    ]


def pdf_page_count(path: Path) -> int:
    """Count the pages of a PDF file.

    Args:
        path: The PDF.

    Returns:
        Its number of `/Type /Page` objects.

    """
    return len(re.findall(rb"/Type /Page\b(?!s)", path.read_bytes()))


def retired_phrases(text: str) -> list[str]:
    """Find the retired vocabulary and any long-lead-is-the-anode claim in a text.

    Args:
        text: Text, any case.

    Returns:
        Each match.

    """
    lowered: str = text.lower()
    found: list[str] = []
    for pattern in (*RETIRED_PATTERNS, *LONG_LEAD_ANODE_PATTERNS):
        found += [match.group(0) for match in re.finditer(pattern, lowered, re.MULTILINE)]
    return found


def tall_led_phrases(text: str) -> list[str]:
    """Find the withdrawn tall LED's method and figures in a text that may speak of other windows than the lid's.

    Args:
        text: Text, any case.

    Returns:
        Each match.

    """
    lowered: str = text.lower()
    return [match.group(0) for pattern in TALL_LED_PATTERNS for match in re.finditer(pattern, lowered)]


class BlenderRecorder:
    """Stand-in for the Blender helpers the case generator calls, recording every solid it builds."""

    def __init__(self) -> None:
        """Start with no recorded solids."""
        self.cylinders: list[tuple[str, float, float, tuple[float, float, float]]] = []
        self.boxes: list[tuple[str, tuple[float, float, float], tuple[float, float, float]]] = []
        self.blanks: list[tuple[str, float, float, float, float, float]] = []
        self.slots: list[tuple[str, float, float, float, float, float, float]] = []
        self.grooves: list[tuple[str, float, float, float]] = []

    def create_cylinder(self, name: str, radius: float, depth: float, location: tuple[float, float, float]) -> str:
        """Record a cylinder.

        Args:
            name: Object name.
            radius: Radius in mm.
            depth: Height in mm.
            location: Centre in mm.

        Returns:
            The name, standing in for the Blender object.

        """
        self.cylinders.append((name, radius, depth, location))
        return name

    def create_box(self, name: str, size: tuple[float, float, float], location: tuple[float, float, float]) -> str:
        """Record a box.

        Args:
            name: Object name.
            size: Size in mm.
            location: Centre in mm.

        Returns:
            The name, standing in for the Blender object.

        """
        self.boxes.append((name, size, location))
        return name

    def apply_boolean(self, target: object, cutter: object, operation: str = "DIFFERENCE") -> None:
        """Ignore the boolean; only the solids' geometry matters here.

        Args:
            target: Solid being modified.
            cutter: Solid cut from or fused to it.
            operation: Boolean mode.

        """

    def shell_blank(self, name: str, length: float, width: float, corner: float, bottom: float, top: float) -> str:
        """Record a chamfered shell.

        Args:
            name: Object name.
            length: Length in X.
            width: Width in Y.
            corner: Chamfer setback.
            bottom: Lower Z.
            top: Upper Z.

        Returns:
            The name, standing in for the Blender object.

        """
        self.blanks.append((name, length, width, corner, bottom, top))
        return name

    def cable_slot_cutter(
        self, name: str, center_y: float, width: float, bottom: float, top: float, x_inner: float, x_outer: float
    ) -> str:
        """Record the cable slot's cutter.

        Args:
            name: Object name.
            center_y: Slot centre in Y.
            width: Slot width.
            bottom: Lowest point of its round bottom.
            top: Top of its straight sides.
            x_inner: Its end inside the case.
            x_outer: Its end outside the case.

        Returns:
            The name, standing in for the Blender object.

        """
        self.slots.append((name, center_y, width, bottom, top, x_inner, x_outer))
        return name

    def tie_groove_cutter(self, name: str, x: float, center_y: float, length: float) -> str:
        """Record the cutter of the groove under the floor that joins the tie's two slots.

        Its section (straight sides, 45 degree slopes, a flat top) comes from the script's `TIE_GROOVE_*` constants.

        Args:
            name: Object name.
            x: X of the groove's centre.
            center_y: Y of the groove's centre.
            length: Length along Y.

        Returns:
            The name, standing in for the Blender object.

        """
        self.grooves.append((name, x, center_y, length))
        return name

    def named(self, solids: list[Any], name: str) -> list[Any]:
        """Select the recorded solids with one name.

        Args:
            solids: One of the recorded lists.
            name: Object name used in the case generator.

        Returns:
            The matching tuples.

        """
        found: list[Any] = [solid for solid in solids if solid[0] == name]
        assert found, f"The case generator no longer builds {name!r}; update CASE and the guide tests."
        return found


def load_case_generator(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, BlenderRecorder]:
    """Import `enclosure/generate_case.py` with recording stand-ins in place of Blender, without building anything.

    Args:
        monkeypatch: Restores `sys.modules` and `sys.path` afterwards.

    Returns:
        The loaded script and the recorder that will hold what it builds.

    """
    recorder: BlenderRecorder = BlenderRecorder()
    cad: ModuleType = ModuleType("enclosure.generate_shell")
    cad.__dict__.update(
        create_cylinder=recorder.create_cylinder,
        create_box=recorder.create_box,
        apply_boolean=recorder.apply_boolean,
    )
    mathutils: ModuleType = ModuleType("mathutils")
    mathutils.__dict__.update(Matrix=object, Vector=object)
    for name, module in (
        ("bpy", ModuleType("bpy")),
        ("bmesh", ModuleType("bmesh")),
        ("mathutils", mathutils),
        ("enclosure.generate_shell", cad),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    # The script puts the repository root on sys.path when it is imported.
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec: ModuleSpec | None = importlib.util.spec_from_file_location("case_under_test", CASE_GENERATOR)
    assert spec is not None
    assert spec.loader is not None
    script: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "shell_blank", recorder.shell_blank)
    monkeypatch.setattr(script, "cable_slot_cutter", recorder.cable_slot_cutter)
    monkeypatch.setattr(script, "tie_groove_cutter", recorder.tie_groove_cutter)
    return script, recorder


def build_case(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, BlenderRecorder]:
    """Run the case generator's base and lid against the recording stand-ins.

    Args:
        monkeypatch: Restores `sys.modules` and `sys.path` afterwards.

    Returns:
        The loaded script and the recorder holding what it built.

    """
    script, recorder = load_case_generator(monkeypatch)
    script.build_base()
    script.build_lid()
    return script, recorder
