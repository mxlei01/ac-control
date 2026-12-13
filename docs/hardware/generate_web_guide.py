"""Build an offline HTML manual from the same drawings and electrical model as the print guide."""

from __future__ import annotations

import base64
import csv
import json
import re
from copy import copy
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import cast

from reportlab.lib.colors import Color
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfgen.pathobject import PDFPathObject

if __package__:
    from . import generate_guide_pdf as guide
else:
    import generate_guide_pdf as guide

HERE = Path(__file__).resolve().parent
STEM = "ac-control-soldering-and-setup-guide"


@dataclass
class Paint:
    """The drawing state used by the print guide's ReportLab primitives."""

    fill: str = "#000000"
    ink: str = "#000000"
    weight: float = 1
    opacity: float = 1
    dash: str = ""
    cap: str = "butt"
    join: str = "miter"
    font: str = "Helvetica"
    size: float = 12
    transform: str = ""


class Sheet:
    """Record one page as scalable, selectable artwork without an external PDF viewer.

    Each call to a print drawing helper also works on this small subset of the Canvas API. Unknown
    drawing methods fail at build time. Coordinates stay in points from the bottom left until display.
    """

    def __init__(self) -> None:
        self.state = Paint()
        self.stack: list[Paint] = []
        self.shapes: list[str] = []
        self.gate: list[str] = []
        self.gate_top = 0.0
        self.titles: list[str] = []
        self.boxes: list[tuple[float, float, float, float]] = []

    def saveState(self) -> None:
        """Save the current paint and coordinates."""
        self.stack.append(copy(self.state))

    def restoreState(self) -> None:
        """Restore a previous paint and coordinate system."""
        self.state = self.stack.pop()

    def translate(self, x: float, y: float) -> None:
        """Move the drawing origin."""
        self.state.transform += f"translate({x:g} {y:g}) "

    def rotate(self, angle: float) -> None:
        """Rotate around the local origin."""
        self.state.transform += f"rotate({angle:g}) "

    def setFillColor(self, colour: Color) -> None:
        """Apply a solid fill."""
        self.state.fill = colour.hexval().replace("0x", "#")

    def setStrokeColor(self, colour: Color) -> None:
        """Apply a line colour."""
        self.state.ink = colour.hexval().replace("0x", "#")

    def setLineWidth(self, width: float) -> None:
        """Set the pen width."""
        self.state.weight = width

    def setFillAlpha(self, alpha: float) -> None:
        """Set the overlay opacity."""
        self.state.opacity = alpha

    def setLineJoin(self, join: int) -> None:
        """Select a join shape."""
        self.state.join = ("miter", "round", "bevel")[join]

    def setLineCap(self, cap: int) -> None:
        """Select a line end shape."""
        self.state.cap = ("butt", "round", "square")[cap]

    def setDash(self, *lengths: float) -> None:
        """Mark hidden outlines."""
        self.state.dash = " ".join(map(str, lengths))

    def _shape(self, shape: str, stroke: int, fill: int) -> None:
        """Attach paint to one SVG shape."""
        s = self.state
        attrs = [f'fill="{s.fill if fill else "none"}"']
        if stroke:
            attrs.extend((f'stroke="{s.ink}"', f'stroke-width="{s.weight:g}"'))
            if s.dash:
                attrs.append(f'stroke-dasharray="{s.dash}"')
            if s.cap != "butt":
                attrs.append(f'stroke-linecap="{s.cap}"')
            if s.join != "miter":
                attrs.append(f'stroke-linejoin="{s.join}"')
        if fill and s.opacity != 1:
            attrs.append(f'fill-opacity="{s.opacity:g}"')
        if s.transform:
            attrs.append(f'transform="{s.transform}"')
        self.shapes.append(f"<{shape} {' '.join(attrs)}/>")

    def roundRect(self, x: float, y: float, w: float, h: float, r: float, stroke: int = 1, fill: int = 0) -> None:
        """Record card bounds for enlarging one instruction at a time as well as the artwork."""
        if r == 4 and y == guide.CONTENT_BOTTOM and self.state.fill == "#ecfdf5":
            self.gate_top = y + h
        if r == 6 and h > guide.CARD_TITLE_H and self.state.fill in (guide.CARD_FILL, "#fef2f2"):
            self.boxes.append((round(x, 2), round(guide.PAGE_H - y - h, 2), round(w, 2), round(h, 2)))
        self._shape(f'rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{r:g}"', stroke, fill)

    def rect(self, x: float, y: float, w: float, h: float, stroke: int = 1, fill: int = 0) -> None:
        """Draw a square-cornered rectangle."""
        self.roundRect(x, y, w, h, 0, stroke, fill)

    def circle(self, x: float, y: float, r: float, stroke: int = 1, fill: int = 0) -> None:
        """Draw one pad or marker."""
        self._shape(f'circle cx="{x:g}" cy="{y:g}" r="{r:g}"', stroke, fill)

    def ellipse(self, x: float, y: float, x2: float, y2: float, stroke: int = 1, fill: int = 0) -> None:
        """Draw a curved crimp detail."""
        self._shape(
            f'ellipse cx="{(x + x2) / 2:g}" cy="{(y + y2) / 2:g}" rx="{abs(x2 - x) / 2:g}" ry="{abs(y2 - y) / 2:g}"',
            stroke,
            fill,
        )

    def line(self, x: float, y: float, x2: float, y2: float) -> None:
        """Connect two points."""
        self._shape(f'path d="M{x:g} {y:g}L{x2:g} {y2:g}"', 1, 0)

    def beginPath(self) -> PDFPathObject:
        """Use ReportLab to construct exactly the same curves in both editions."""
        return PDFPathObject()

    def drawPath(self, path: PDFPathObject, stroke: int = 1, fill: int = 0) -> None:
        """Convert the guide's absolute PDF move, line, curve and close operators to SVG."""
        d: list[str] = []
        args: list[str] = []
        for word in path.getCode().split():
            if word == "n":
                continue
            if word == "re":
                x, y, w, h = args
                d.append(f"M{x} {y}h{w}v{h}h{-float(w):g}Z")
                args.clear()
            elif word in ("m", "l", "c", "h"):
                d.append(("Z" if word == "h" else word.upper()) + " ".join(args))
                args.clear()
            else:
                float(word)
                args.append(word)
        if args:
            raise ValueError("Incomplete drawing path")
        self._shape(f'path d="{"".join(d)}"', stroke, fill)

    def arc(self, x: float, y: float, x2: float, y2: float, startAng: float, extent: float) -> None:
        """Record a wire crossover or a radio wave."""
        path = self.beginPath()
        path.arc(x, y, x2, y2, startAng, extent)
        self.drawPath(path)

    def setFont(self, font: str, size: float) -> None:
        """Set the size and face for the next line."""
        self.state.font = font
        self.state.size = size

    def drawString(self, x: float, y: float, text: str) -> None:
        """Keep native text at its measured print width, regardless of browser font substitution."""
        s = self.state
        if not text:
            return
        if s.size == 10 and s.font == "Helvetica-Bold" and s.fill == "#ffffff":
            self.titles.append(text)
        if not s.transform and guide.CONTENT_BOTTOM < y < self.gate_top:
            self.gate.append(text)
        width = stringWidth(text, s.font, s.size)
        family = "monospace" if "Courier" in s.font else "Arial, sans-serif"
        weight = 700 if "Bold" in s.font else 400
        self.shapes.append(
            f'<text transform="{s.transform}translate({x:g} {y:g}) scale(1 -1)" fill="{s.fill}" '
            f'font-family="{family}" font-size="{s.size:g}" font-weight="{weight}" '
            f'textLength="{width:g}" lengthAdjust="spacingAndGlyphs">{escape(text, quote=False)}</text>'
        )

    def drawCentredString(self, x: float, y: float, text: str) -> None:
        """Centre a line on its anchor."""
        self.drawString(x - stringWidth(text, self.state.font, self.state.size) / 2, y, text)

    def drawRightString(self, x: float, y: float, text: str) -> None:
        """Align a line to its right edge."""
        self.drawString(x - stringWidth(text, self.state.font, self.state.size), y, text)

    def bookmarkPage(self, key: str) -> None:
        """Use the page key in the location hash instead."""

    def addOutlineEntry(self, *args: object, **kwargs: object) -> None:
        """Build the contents menu from the page table instead."""

    def linkRect(self, *args: object, **kwargs: object) -> None:
        """Leave the paper page references selectable in the artwork."""

    def draw(self, page: guide.GuidePage) -> str:
        """Draw and delimit a single, lazily displayed sheet."""
        guide.PAGES[page.number - 1](cast(Canvas, self))
        if self.stack:
            raise ValueError(f"Unbalanced drawing state on page {page.number}")
        return "\n".join(
            (
                f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {guide.PAGE_W:g} {guide.PAGE_H:g}" '
                f'aria-label="{escape(page.title)}">',
                f'<g transform="translate(0 {guide.PAGE_H:g}) scale(1 -1)">',
                *self.shapes,
                "</g></svg>",
            )
        )


def board_data() -> dict[str, object]:
    """Project the measured route, pad and lead data into the interactive board view."""
    return {
        "wires": [dict(w._asdict(), route=guide.pi_wire_route(w)) for w in guide.BOARD_LAYOUT.pi_wires],
        "cores": [
            dict(
                c._asdict(),
                route=[guide.board_to_case(p) for p in guide.core_route(c)],
                colour_hex=guide.cn105_pin(c.pin).core_hex,
                colour=guide.cn105_pin(c.pin).core,
                signal=guide.cn105_pin(c.pin).signal,
            )
            for c in guide.BOARD_LAYOUT.cores
        ],
        "pads": guide.terminal_holes(),
        "header": [guide.header_pin_mm(i) for i in range(1, 41)],
        "joints": [j._asdict() for j in guide.solder_joints()],
    }


def _panel_order(panel: tuple[str, guide.Box]) -> int:
    """Present numbered diagrams in reading order even when the drawing was laid out by column."""
    prefix = panel[0].partition(".")[0]
    return int(prefix) if prefix.isdigit() else 0


def make_manual() -> tuple[str, str]:
    """Build sheet templates and structured task data in the print guide's page order."""
    pages: list[dict[str, object]] = []
    templates: list[str] = []
    for page in guide.GUIDE_PAGES:
        sheet = Sheet()
        artwork = sheet.draw(page)
        panels = sorted(zip(sheet.titles, sheet.boxes, strict=True), key=_panel_order)
        if not panels or (3 <= page.number <= 21) != bool(sheet.gate):
            raise ValueError(f"Missing instruction panels or unexpected sign-off on page {page.number}")
        templates.append(f'<template id="page-{page.number}">\n{artwork}\n</template>')
        pages.append(dict(page._asdict(), panels=panels, gate=" ".join(sheet.gate)))
    with (HERE.parent / "bom" / "bill-of-materials.csv").open(encoding="utf-8-sig", newline="") as source:
        parts = [
            [
                row[key]
                for key in ("Item", "Manufacturer part number", "Qty per controller", "Unit", "Status", "Purpose")
            ]
            for row in csv.DictReader(source)
            if row["Status"] != "Not used"
        ]
    model = {
        "pages": pages,
        "board": board_data(),
        "parts": parts,
        "safety": guide.SAFETY_RULES,
        "checks": [item._asdict() for item in guide.METER_CHECKS],
        "solder": [item._asdict() for item in guide.SOLDER_STEPS],
        "commands": [item._asdict() for item in guide.COMMANDS],
    }
    return json.dumps(model, ensure_ascii=False, indent=1).replace("<", r"\u003c"), "\n".join(templates)


def render_html() -> str:
    """Include the drawings, local scripts, styles and a copy of the verified print edition."""
    model, artwork = make_manual()
    pdf = (HERE / f"{STEM}.pdf").read_bytes()
    # Base64 lines keep the standalone download readable by diff tools without one enormous line.
    values = {
        "manual": model,
        "artwork": artwork,
        "pdf": base64.encodebytes(pdf).decode("ascii").strip(),
        "styles": (HERE / "guide.css").read_text(encoding="utf-8"),
        "viewer": (HERE / "guide-board.js").read_text(encoding="utf-8"),
        "app": (HERE / "guide.js").read_text(encoding="utf-8"),
    }
    template = (HERE / "guide-template.html").read_text(encoding="utf-8")
    return re.sub(r"@@(\w+)@@", lambda m: values[m[1]], template)


if __name__ == "__main__":
    destination = HERE / f"{STEM}.html"
    destination.write_text(render_html(), encoding="utf-8")
    print(f"Generated offline guide: {destination} ({destination.stat().st_size} bytes)")
