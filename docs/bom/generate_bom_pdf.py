"""Generate the printable full bill of materials, `bill-of-materials.pdf`, from `bill-of-materials.csv`.

The CSV lists every part, fastener, consumable, printed part and tool that one controller needs: a Raspberry Pi Zero 2 W
and its interface board in a printed case, connected to the indoor unit's CN105 and powered from it. There is one
build, so there is one quantity column. This script checks every row, including that each purchase-record index it
cites is a row of `materials.csv`, then prints a key, one table over as many landscape US Letter pages as it needs and,
at the end, the lines that the purchase record does not cover.

"""

from __future__ import annotations

import csv
import datetime
import re
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

BOM_DIR: Path = Path(__file__).resolve().parent
REPO_ROOT: Path = BOM_DIR.parents[1]
CSV_PATH: Path = BOM_DIR / "bill-of-materials.csv"
PDF_PATH: Path = BOM_DIR / "bill-of-materials.pdf"
RECORD_PATH: Path = BOM_DIR / "materials.csv"
CSV_LABEL: str = "docs/bom/bill-of-materials.csv"
PDF_LABEL: str = "docs/bom/bill-of-materials.pdf"
RECORD_LABEL: str = "docs/bom/materials.csv"

COLUMNS: tuple[str, ...] = (
    "Line",
    "Section",
    "Item",
    "Manufacturer",
    "Manufacturer part number",
    "Qty per controller",
    "Unit",
    "Status",
    "Purpose",
    "Notes",
    "Purchase record index",
    "Ordered",
    "Supplier",
    "Supplier part number",
    "Sold as",
    "Price USD",
    "Price basis",
    "Link",
)
# The one quantity column: how many one controller needs.
QUANTITY_COLUMN: str = "Qty per controller"
# The section of the rows that were ordered but have no role in the build: exactly the "Not used" rows.
NOT_USED_SECTION: str = "Ordered, no role in the build"
# Rows are grouped by section, and the sections follow this order.
SECTIONS: tuple[str, ...] = (
    "Controller",
    "Interface board",
    "CN105 cable",
    "Case and fasteners",
    "Tools",
    "Shared by all controllers",
    NOT_USED_SECTION,
)
# Each status word with the meaning that the key on page 1 prints.
STATUSES: dict[str, str] = {
    "Required": "Needed for every controller.",
    "If needed": "Needed only in the case that its text describes.",
    "Optional": "Helps, but the controller can be built without it.",
    "Tool": "Used to build, check or set up the controller; not part of it.",
    "Not used": "Ordered, but has no role in the build. Its quantity is 0.",
}
# The final list counts the rows of these sections as tools, whatever their status.
TOOL_SECTIONS: tuple[str, ...] = ("Tools", "Shared by all controllers")
# The final list's two groups, and the mark it adds after the item of an "If needed" or "Optional" row.
PARTS_LABEL: str = "Parts"
TOOLS_LABEL: str = "Tools and shared equipment"
FINAL_LIST_MARKS: dict[str, str] = {"If needed": "(if needed)", "Optional": "(optional)"}
DIGIKEY_BASIS: str = "DigiKey order"
VENDOR_BASIS: re.Pattern[str] = re.compile(r"Vendor page (\d{4}-\d{2}-\d{2})")
NUMBER: re.Pattern[str] = re.compile(r"\d+(\.\d+)?")
RECORD_INDEX: re.Pattern[str] = re.compile(r"\d+( *, *\d+)*")
HTTPS_URL: re.Pattern[str] = re.compile(r"https://[^\s/]+\S*")
# The power rule the key ends with: the controller runs from CN105, and the USB supply only ever powers the bare Pi
# on the desk. Pin 4 is the Pi's 5 V pin, which the buck converter feeds.
POWER_RULE: str = (
    "Verify the rating and fit F1 before connecting to CN105. Never bypass the fuse. The indoor unit powers the Pi "
    "through F1 and the buck converter. Use USB only to set up the bare Pi. Never power the Pi from USB while its "
    "pin-4 wire is connected."
)
# The project the printed parts come from, which the key names.
CASE_PROJECT: str = "enclosure/output/case/ac_control_case.3mf"
# Helvetica has no ohm sign, so it prints as the word, as in the hardware guide.
OHM_SIGNS: tuple[str, ...] = ("\u03a9", "\u2126")
# An en dash stands for "none" in the quantity, purchase-record and supplier cells.
DASH: str = "\u2013"

PAGE_W: float = landscape(letter)[0]
PAGE_H: float = landscape(letter)[1]
MARGIN_X: float = 30.0
CONTENT_W: float = PAGE_W - 2 * MARGIN_X
TOP: float = PAGE_H - 28.0
# Content ends above the footer rule; the footer stays inside the quarter inch that most printers cannot reach.
BOTTOM: float = 40.0
FOOTER_RULE_Y: float = 32.0
FOOTER_Y: float = 21.0

REGULAR: str = "Helvetica"
BOLD: str = "Helvetica-Bold"
BODY: float = 7.5
SMALL: float = 7.0
# Line pitch and baseline depth as fractions of the font size.
LEADING: float = 1.22
BASELINE: float = 0.9
RUN_GAP: float = 1.5
CELL_PAD: float = 3.0
ROW_PAD: float = 3.5

INK: str = "#0f172a"
TEAL: str = "#0f766e"
SLATE: str = "#64748b"
MUTED: str = "#475569"
PALE: str = "#b6c0cc"
RULE: str = "#d5dbe3"
ZEBRA: str = "#f6f8fa"
HEADER_FILL: str = "#e2e8f0"
BAND_FILL: str = "#dff0ed"
KEY_FILL: str = "#f8fafc"
WARN_FILL: str = "#fef2f2"
WARN_INK: str = "#991b1b"
STATUS_COLORS: dict[str, str] = {
    "Required": INK,
    "If needed": "#b45309",
    "Optional": MUTED,
    "Tool": TEAL,
    "Not used": SLATE,
}
# A number followed by one of these words, or one of the reference words followed by a number, is kept on one line.
UNITS: frozenset[str] = frozenset("mm cm m g kg V A W mA Ohm kOhm % GB GHz AWG in h min".split())
REFERENCE_WORDS: frozenset[str] = frozenset("page pages pin pins row rows Row Rows".split())
# A number followed by one of these words joins the number after it, as in `24 to 28 AWG` or `6 x 6 mm`.
RANGE_WORDS: frozenset[str] = frozenset(("to", "x"))
# The dot between a maker and its part number.
MAKER_SEPARATOR: str = "\u00b7"
# The title of the final list, and the note on the right of the running head of every page after the first.
MISSING_TITLE: str = "Not in the purchase record: the lines to buy, print or find in the parts box"
RUNNING_LEGEND: str = "Quantities are for one controller"
# The line under the title on page 1; it says what one controller is.
SUBTITLE: str = (
    "Quantities are for one controller: a Raspberry Pi Zero 2 W and its interface board in a printed case, plugged "
    "into the indoor unit's CN105 and powered from it."
)


class TableColumn(NamedTuple):
    """One column of the printed table.

    Attributes:
        title: Heading text.
        subtitle: Lighter second heading line, or an empty string.
        width: Width in points.
        align: `left`, `right` or `centre`.

    """

    title: str
    subtitle: str
    width: float
    align: str


TABLE: tuple[TableColumn, ...] = (
    TableColumn("#", "", 20.0, "right"),
    TableColumn("Item", "maker and part number", 142.0, "left"),
    TableColumn("Qty", "", 30.0, "centre"),
    TableColumn("Unit", "", 40.0, "left"),
    TableColumn("Status", "", 42.0, "left"),
    TableColumn("What it is for", "notes in grey", 264.0, "left"),
    TableColumn("Purchase record", "", 56.0, "left"),
    TableColumn("Supplier", "part number", 84.0, "left"),
    TableColumn("Price USD", "per unit sold", 54.0, "right"),
)
COLUMN_LEFTS: tuple[float, ...] = tuple(MARGIN_X + sum(column.width for column in TABLE[:i]) for i in range(len(TABLE)))
SUPPLIER_COLUMN: int = [column.title for column in TABLE].index("Supplier")


class BomRow(NamedTuple):
    """One validated row of the bill of materials.

    Attributes:
        csv_line: Line of the CSV file that holds the row, for error messages.
        line: The row's `Line` number.
        section: Section name.
        item: What the part or tool is.
        manufacturer: Manufacturer, or an empty string.
        part_number: Manufacturer part number, or an empty string.
        quantity: Quantity one controller needs.
        quantity_text: The same quantity as written in the CSV.
        unit: Unit of the quantity.
        status: One of the `STATUSES` words.
        purpose: What the row is for.
        notes: Further notes, or an empty string.
        record_index: Index values of the matching purchase-record rows; empty when there is none.
        ordered: Quantity ordered in the purchase record, as written there.
        supplier: Supplier, or an empty string.
        supplier_part: Supplier part number, or an empty string.
        sold_as: Purchase unit that the price is for.
        price: Price in USD as written, or an empty string.
        price_basis: Where the price comes from, or an empty string.
        link: Supplier page, a relative path to a repository file, or an empty string.

    """

    csv_line: int
    line: int
    section: str
    item: str
    manufacturer: str
    part_number: str
    quantity: Decimal
    quantity_text: str
    unit: str
    status: str
    purpose: str
    notes: str
    record_index: tuple[int, ...]
    ordered: str
    supplier: str
    supplier_part: str
    sold_as: str
    price: str
    price_basis: str
    link: str


class Run(NamedTuple):
    """A paragraph in one style, wrapped inside a cell or a key entry.

    Attributes:
        text: Text to wrap.
        font: Font name.
        size: Font size in points.
        color: Text color as `#rrggbb`.

    """

    text: str
    font: str
    size: float
    color: str


class Placed(NamedTuple):
    """One line of text placed in a block.

    Attributes:
        text: Text to draw.
        font: Font name.
        size: Font size in points.
        color: Text color as `#rrggbb`.
        x: Anchor x on the page: the left end, the right end or the centre, as `align` says.
        dy: Baseline distance below the top of the block.
        align: `left`, `right` or `centre`.

    """

    text: str
    font: str
    size: float
    color: str
    x: float
    dy: float
    align: str


class Box(NamedTuple):
    """A filled rectangle placed in a block; thin boxes serve as rules.

    Attributes:
        x: Left edge on the page.
        dy: Distance of its top edge below the top of the block.
        width: Width in points.
        height: Height in points.
        color: Fill color as `#rrggbb`.

    """

    x: float
    dy: float
    width: float
    height: float
    color: str


class Link(NamedTuple):
    """A clickable web link over a cell, spanning the full height of its block.

    Attributes:
        x0: Left edge on the page.
        x1: Right edge on the page.
        url: The https URL.

    """

    x0: float
    x1: float
    url: str


class Block(NamedTuple):
    """A horizontal strip of a page that is never split, such as a table row or a section band.

    Attributes:
        height: Height in points.
        boxes: Filled rectangles, drawn first.
        texts: Lines of text, drawn over the boxes.
        link: Optional web link.

    """

    height: float
    boxes: tuple[Box, ...]
    texts: tuple[Placed, ...]
    link: Link | None = None


class Missing(NamedTuple):
    """The lines one controller needs that the purchase record does not cover.

    Attributes:
        parts: Parts, consumables and printed parts.
        tools: Tools and the shared equipment.

    """

    parts: tuple[BomRow, ...]
    tools: tuple[BomRow, ...]


def pdf_text(text: str, context: str = "") -> str:
    """Return text in the form the PDF's Helvetica can draw: the ohm sign becomes the word `Ohm`.

    Args:
        text: Text to draw.
        context: Where the text comes from, for the error message.

    Returns:
        The text with every ohm sign replaced.

    Raises:
        ValueError: If a character has no glyph in Helvetica, which covers cp1252 only.

    """
    for sign in OHM_SIGNS:
        text = text.replace(sign, "Ohm")
    try:
        text.encode("cp1252")
    except UnicodeEncodeError as error:
        bad: str = text[error.start]
        where: str = f"{context}: " if context else ""
        raise ValueError(
            f"{where}{bad!r} (U+{ord(bad):04X}) cannot be printed in Helvetica, which covers cp1252 only: {text!r}"
        ) from error
    return text


def _field_error(path: Path, csv_line: int, column: str, problem: str) -> ValueError:
    """Build the error for one bad CSV field.

    Args:
        path: CSV file.
        csv_line: Line of the file that holds the field.
        column: Column name.
        problem: What is wrong.

    Returns:
        The error to raise.

    """
    return ValueError(f"{path.name} line {csv_line}, column {column!r}: {problem}")


def _check_link(link: str) -> str | None:
    """Check a Link value.

    Args:
        link: The value.

    Returns:
        What is wrong with it, or None when it is empty, an https URL or a relative path to an existing file.

    """
    if not link or HTTPS_URL.fullmatch(link):
        return None
    # Any other scheme, a drive letter and an absolute path all fail here.
    if ":" in link or link.startswith(("/", "\\")):
        return f"{link!r} is neither an https:// URL nor a relative path"
    target: Path = (BOM_DIR / link).resolve()
    if not target.is_relative_to(REPO_ROOT) or not target.exists():
        return f"{link!r} does not exist relative to docs/bom/"
    return None


def record_indexes(path: Path = RECORD_PATH) -> frozenset[int]:
    """Read the `Index` of every row of the purchase record.

    Args:
        path: The purchase record, `materials.csv`, UTF-8 with or without a byte order mark.

    Returns:
        The indexes.

    Raises:
        ValueError: If the file has no `Index` column or an index is not a whole number.

    """
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader: csv.DictReader[str] = csv.DictReader(handle)
        if reader.fieldnames is None or "Index" not in reader.fieldnames:
            raise ValueError(f"{path.name} line 1: the header has no 'Index' column")
        indexes: set[int] = set()
        for row in reader:
            if not row["Index"].isdigit():
                raise ValueError(f"{path.name} line {reader.line_num}: Index {row['Index']!r} is not a whole number")
            indexes.add(int(row["Index"]))
    return frozenset(indexes)


def _parse_row(path: Path, csv_line: int, line: int, fields: Sequence[str], record: frozenset[int]) -> BomRow:
    """Validate one CSV record and turn it into a row.

    Args:
        path: CSV file, for error messages.
        csv_line: Line of the file that holds the record.
        line: The `Line` value this row must have.
        fields: The record's fields.
        record: The indexes of the purchase record's rows, which are all that the row may cite.

    Returns:
        The validated row.

    Raises:
        ValueError: If a field breaks a rule; the message names the line and the column.

    """
    if len(fields) != len(COLUMNS):
        raise ValueError(f"{path.name} line {csv_line}: {len(fields)} fields where the header has {len(COLUMNS)}")
    value: dict[str, str] = dict(zip(COLUMNS, fields, strict=True))
    for column, text in value.items():
        try:
            pdf_text(text)
        except ValueError as error:
            raise _field_error(path, csv_line, column, str(error)) from None

    def fail(column: str, problem: str) -> ValueError:
        """Build the error for a field of this record.

        Args:
            column: Column name.
            problem: What is wrong.

        Returns:
            The error to raise.

        """
        return _field_error(path, csv_line, column, problem)

    if value["Line"] != str(line):
        raise fail("Line", f"expected {line}, found {value['Line']!r}; lines are numbered 1, 2, 3 and so on")
    if value["Section"] not in SECTIONS:
        raise fail("Section", f"{value['Section']!r} is not one of: {', '.join(SECTIONS)}")
    if not value["Item"].strip():
        raise fail("Item", "must not be empty")
    if not value["Unit"].strip():
        raise fail("Unit", "must not be empty")
    if value["Status"] not in STATUSES:
        raise fail("Status", f"{value['Status']!r} is not one of: {', '.join(STATUSES)}")
    # The section of the parts ordered without a role holds exactly the "Not used" rows, so the key's meaning of the
    # status and the band over the rows say the same.
    if value["Section"] == NOT_USED_SECTION and value["Status"] != "Not used":
        raise fail("Status", f"a row in the section {NOT_USED_SECTION!r} must be 'Not used'")
    if value["Status"] == "Not used" and value["Section"] != NOT_USED_SECTION:
        raise fail("Section", f"a 'Not used' row belongs in the section {NOT_USED_SECTION!r}")

    quantity_text: str = value[QUANTITY_COLUMN]
    if not NUMBER.fullmatch(quantity_text):
        raise fail(QUANTITY_COLUMN, f"{quantity_text!r} is not a non-negative number")
    quantity: Decimal = Decimal(quantity_text)
    if value["Status"] == "Not used" and quantity:
        raise fail("Status", "a 'Not used' row must have the quantity 0")
    if value["Status"] != "Not used" and not quantity:
        raise fail("Status", f"a {value['Status']!r} row needs a quantity above 0")

    price: str = value["Price USD"]
    basis: str = value["Price basis"]
    if price and (not NUMBER.fullmatch(price) or Decimal(price) <= 0):
        raise fail("Price USD", f"{price!r} is not a positive number")
    if bool(price) != bool(basis):
        raise fail("Price basis", "must be given exactly when Price USD is given")
    if basis and basis != DIGIKEY_BASIS:
        vendor: re.Match[str] | None = VENDOR_BASIS.fullmatch(basis)
        if vendor is None:
            raise fail("Price basis", f"{basis!r} is neither {DIGIKEY_BASIS!r} nor 'Vendor page YYYY-MM-DD'")
        try:
            datetime.date.fromisoformat(vendor.group(1))
        except ValueError:
            raise fail("Price basis", f"{vendor.group(1)!r} is not a calendar date") from None
    if price and not value["Sold as"].strip():
        raise fail("Sold as", "must name the purchase unit that the price is for")
    if price and not value["Supplier"].strip():
        raise fail("Supplier", "must name who sells the part at the price given")

    problem: str | None = _check_link(value["Link"])
    if problem is not None:
        raise fail("Link", problem)
    # The web link is drawn over the supplier's name, so a link on a row without one would sit over a dash, unseen.
    if value["Link"].startswith("https://") and not value["Supplier"].strip():
        raise fail("Supplier", "must name the source that the web link opens, because the link is drawn over it")

    index_text: str = value["Purchase record index"]
    if index_text and not RECORD_INDEX.fullmatch(index_text):
        raise fail("Purchase record index", f"{index_text!r} is not a comma-separated list of row numbers")
    cited: tuple[int, ...] = tuple(int(part) for part in index_text.split(",")) if index_text else ()
    unknown: list[str] = [str(index) for index in cited if index not in record]
    if unknown:
        verb: str = "is not an Index" if len(unknown) == 1 else "are not Indexes"
        raise fail("Purchase record index", f"{', '.join(unknown)} {verb} of {RECORD_LABEL}")
    if bool(index_text) != bool(value["Ordered"]):
        raise fail("Ordered", "must be given exactly when Purchase record index is given")

    return BomRow(
        csv_line=csv_line,
        line=line,
        section=value["Section"],
        item=value["Item"],
        manufacturer=value["Manufacturer"],
        part_number=value["Manufacturer part number"],
        quantity=quantity,
        quantity_text=quantity_text,
        unit=value["Unit"],
        status=value["Status"],
        purpose=value["Purpose"],
        notes=value["Notes"],
        record_index=cited,
        ordered=value["Ordered"],
        supplier=value["Supplier"],
        supplier_part=value["Supplier part number"],
        sold_as=value["Sold as"],
        price=price,
        price_basis=basis,
        link=value["Link"],
    )


def load_bom(path: Path = CSV_PATH, record_path: Path = RECORD_PATH) -> tuple[BomRow, ...]:
    """Read and validate the bill of materials.

    Args:
        path: The CSV file, UTF-8 with or without a byte order mark.
        record_path: The purchase record whose rows the bill of materials cites.

    Returns:
        The rows in file order.

    Raises:
        ValueError: If the header, a row or the section order breaks a rule; the message names the line and column.

    """
    record: frozenset[int] = record_indexes(record_path)
    rows: list[BomRow] = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header: list[str] | None = next(reader, None)
        if header != list(COLUMNS):
            raise ValueError(f"{path.name} line 1: the header must be exactly {list(COLUMNS)}, found {header}")
        for fields in reader:
            row: BomRow = _parse_row(path, reader.line_num, len(rows) + 1, fields, record)
            if rows and SECTIONS.index(row.section) < SECTIONS.index(rows[-1].section):
                raise _field_error(
                    path,
                    row.csv_line,
                    "Section",
                    f"{row.section!r} after {rows[-1].section!r}: rows must be grouped by section in the order "
                    f"{', '.join(SECTIONS)}",
                )
            rows.append(row)
    if not rows:
        raise ValueError(f"{path.name} has no rows")
    return tuple(rows)


def is_tool(row: BomRow) -> bool:
    """Tell whether the final list counts a row as a tool rather than a part.

    Args:
        row: Row of the bill of materials.

    Returns:
        True for a `Tool` row or a row of the tool sections.

    """
    return row.status == "Tool" or row.section in TOOL_SECTIONS


def missing_from_purchase_record(rows: Sequence[BomRow]) -> Missing:
    """List the rows with a quantity above 0 that the purchase record does not cover.

    Args:
        rows: Validated rows.

    Returns:
        The parts and the tools, each in table order.

    """
    listed: list[BomRow] = [row for row in rows if row.quantity > 0 and not row.record_index]
    return Missing(
        parts=tuple(row for row in listed if not is_tool(row)),
        tools=tuple(row for row in listed if is_tool(row)),
    )


def _tokens(text: str) -> list[str]:
    """Split text at spaces, keeping a number together with its unit.

    Args:
        text: Text to split.

    Returns:
        The tokens; a token holds one word, a number and its unit, a range or size such as `24 to 28 AWG` or
        `50.8 x 38.1 mm`, a word such as `page` and its number, or a word and the middle dot after it.

    """
    tokens: list[str] = []
    for word in text.split():
        after_number: bool = bool(tokens) and tokens[-1][-1].isdigit() and word.rstrip(".,;:)") in UNITS
        # A bare count never ends a line: "170 tie points" breaks after "tie", not after "170".
        after_count: bool = bool(tokens) and NUMBER.fullmatch(tokens[-1]) is not None
        after_reference: bool = bool(tokens) and tokens[-1] in REFERENCE_WORDS and word[0].isdigit()
        # "24 to 28 AWG" and "45.7 x 35.6 x 9.4 mm" stay whole, and the maker's separating dot ends its line.
        joins_range: bool = bool(tokens) and tokens[-1][-1].isdigit() and word in RANGE_WORDS
        ends_range: bool = (
            bool(tokens) and " " in tokens[-1] and tokens[-1].rsplit(" ", 1)[-1] in RANGE_WORDS and word[0].isdigit()
        )
        separator: bool = bool(tokens) and word == MAKER_SEPARATOR
        # A time in hours and minutes stays whole: "2 h 29 min", not "2 h" at the end of one line and "29 min" below.
        joins_minutes: bool = bool(tokens) and tokens[-1].endswith(" h") and word.isdigit()
        if after_number or after_count or after_reference or joins_range or ends_range or separator or joins_minutes:
            tokens[-1] = f"{tokens[-1]} {word}"
        else:
            tokens.append(word)
    return tokens


def wrap_words(text: str, font: str, size: float, width: float, context: str = "") -> tuple[str, ...]:
    """Break text at spaces into lines no wider than a width.

    A short lone word on the last line, narrower than a third of the width, takes the previous line's last word with
    it, as in the hardware guide, when the previous line keeps at least two words and both still fit.

    Args:
        text: Text to wrap.
        font: Font name.
        size: Font size in points.
        width: Maximum line width in points.
        context: Where the text comes from, for the error message.

    Returns:
        The lines.

    Raises:
        ValueError: If a single word is wider than the width.

    """
    tokens: list[str] = _tokens(text)
    lines: list[list[str]] = []
    while tokens:
        token: str = tokens.pop(0)
        if pdfmetrics.stringWidth(token, font, size) > width:
            if " " in token:
                # A number and its unit that do not fit together are wrapped as separate words.
                tokens[:0] = token.split()
                continue
            where: str = f"{context}: " if context else ""
            raise ValueError(
                f"{where}the word {token!r} is {pdfmetrics.stringWidth(token, font, size):.1f} pt wide and does not "
                f"fit its {width:.1f} pt column"
            )
        if lines and pdfmetrics.stringWidth(" ".join([*lines[-1], token]), font, size) <= width:
            lines[-1].append(token)
        else:
            lines.append([token])
    # A short lone last word reads as a stray; it takes one word along when the line above keeps two or more.
    if (
        len(lines) > 1
        and len(lines[-1]) == 1
        and len(lines[-2]) >= 3
        and pdfmetrics.stringWidth(lines[-1][0], font, size) < width / 3
    ):
        moved: list[str] = [lines[-2][-1], *lines[-1]]
        if pdfmetrics.stringWidth(" ".join(moved), font, size) <= width:
            lines[-2:] = [lines[-2][:-1], moved]
    return tuple(" ".join(line) for line in lines)


def _stack(
    runs: Sequence[Run], x: float, width: float, align: str, top: float, context: str
) -> tuple[list[Placed], float]:
    """Wrap runs of text and place their lines one under another.

    Args:
        runs: Paragraphs in order; empty ones are skipped.
        x: Left edge of the text area on the page.
        width: Width of the text area.
        align: `left`, `right` or `centre`.
        top: Distance of the first line's top below the top of the block.
        context: Where the text comes from, for error messages.

    Returns:
        The placed lines and the height they take.

    """
    anchors: dict[str, float] = {"left": x, "right": x + width, "centre": x + width / 2}
    placed: list[Placed] = []
    dy: float = top
    for run in runs:
        if not run.text:
            continue
        if placed:
            dy += RUN_GAP
        for line in wrap_words(pdf_text(run.text, context), run.font, run.size, width, context):
            placed.append(Placed(line, run.font, run.size, run.color, anchors[align], dy + run.size * BASELINE, align))
            dy += run.size * LEADING
    return placed, dy - top


def _quantity_text(quantity: Decimal, text: str) -> Run:
    """Give the run that prints one quantity: the number, or a pale dash for 0.

    Args:
        quantity: The quantity.
        text: The quantity as written in the CSV.

    Returns:
        The run.

    """
    if quantity == 0:
        return Run(DASH, REGULAR, BODY, PALE)
    return Run(text, BOLD, BODY, INK)


def record_text(row: BomRow) -> str:
    """Give the purchase-record cell text, such as `Row 4: 20` or `Rows 6, 7: 40`.

    Args:
        row: Row of the bill of materials.

    Returns:
        The text, or an empty string when the purchase record has no entry.

    """
    if not row.record_index:
        return ""
    label: str = "Row" if len(row.record_index) == 1 else "Rows"
    return f"{label} {', '.join(str(index) for index in row.record_index)}: {row.ordered}"


def price_basis_text(row: BomRow) -> str:
    """Give the line under a price that says where it comes from: `DigiKey order`, or the date a vendor page was read.

    Args:
        row: Row of the bill of materials.

    Returns:
        The text, or an empty string when the row has no price.

    """
    vendor: re.Match[str] | None = VENDOR_BASIS.fullmatch(row.price_basis)
    return vendor.group(1) if vendor else row.price_basis


def _row_cells(row: BomRow) -> tuple[tuple[Run, ...], ...]:
    """Give the runs of each table cell of a row, in `TABLE` order.

    Args:
        row: Row of the bill of materials.

    Returns:
        One tuple of runs per column.

    """
    dash: Run = Run(DASH, REGULAR, BODY, PALE)
    maker: str = f" {MAKER_SEPARATOR} ".join(part for part in (row.manufacturer, row.part_number) if part)
    record: str = record_text(row)
    supplier: tuple[Run, ...] = (
        Run(row.supplier, REGULAR, BODY, TEAL if row.link.startswith("https://") else INK),
        Run(row.supplier_part, REGULAR, SMALL, SLATE),
    )
    price: tuple[Run, ...] = ()
    if row.price:
        price = (
            Run(row.price, BOLD, BODY, INK),
            Run(row.sold_as, REGULAR, SMALL, SLATE),
            Run(price_basis_text(row), REGULAR, SMALL, SLATE),
        )
    return (
        (Run(str(row.line), BOLD, BODY, INK),),
        (Run(row.item, BOLD, 7.8, INK), Run(maker, REGULAR, SMALL, SLATE)),
        (_quantity_text(row.quantity, row.quantity_text),),
        (Run(row.unit, REGULAR, BODY, INK),),
        (Run(row.status, BOLD, BODY, STATUS_COLORS[row.status]),),
        (Run(row.purpose, REGULAR, BODY, INK), Run(row.notes, REGULAR, SMALL, SLATE)),
        (Run(record, REGULAR, BODY, INK),) if record else (dash,),
        supplier if row.supplier or row.supplier_part else (dash,),
        price,
    )


def row_block(row: BomRow, shaded: bool) -> Block:
    """Lay out one table row.

    Args:
        row: Row of the bill of materials.
        shaded: Give the row the zebra fill.

    Returns:
        The row's block.

    Raises:
        ValueError: If a word does not fit its column or a character cannot be printed.

    """
    texts: list[Placed] = []
    height: float = 0.0
    for column, left, runs in zip(TABLE, COLUMN_LEFTS, _row_cells(row), strict=True):
        context: str = f"{CSV_LABEL} line {row.csv_line} (# {row.line}), column {column.title!r}"
        placed, cell_height = _stack(runs, left + CELL_PAD, column.width - 2 * CELL_PAD, column.align, ROW_PAD, context)
        texts.extend(placed)
        height = max(height, cell_height)
    height += 2 * ROW_PAD
    boxes: list[Box] = [Box(MARGIN_X, 0.0, CONTENT_W, height, ZEBRA)] if shaded else []
    boxes.append(Box(MARGIN_X, height - 0.4, CONTENT_W, 0.4, RULE))
    link: Link | None = None
    if row.link.startswith("https://"):
        left: float = COLUMN_LEFTS[SUPPLIER_COLUMN]
        link = Link(left, left + TABLE[SUPPLIER_COLUMN].width, row.link)
    return Block(height, tuple(boxes), tuple(texts), link)


def header_block() -> Block:
    """Lay out the column header that starts the table on every page.

    Returns:
        The header's block.

    """
    texts: list[Placed] = []
    height: float = 0.0
    for column, left in zip(TABLE, COLUMN_LEFTS, strict=True):
        runs: tuple[Run, ...] = (Run(column.title, BOLD, BODY, INK), Run(column.subtitle, REGULAR, SMALL, SLATE))
        placed, cell_height = _stack(runs, left + CELL_PAD, column.width - 2 * CELL_PAD, column.align, 4.0, "header")
        texts.extend(placed)
        height = max(height, cell_height)
    height += 7.0
    boxes: tuple[Box, ...] = (
        Box(MARGIN_X, 0.0, CONTENT_W, height, HEADER_FILL),
        Box(MARGIN_X, height - 1.0, CONTENT_W, 1.0, SLATE),
    )
    return Block(height, boxes, tuple(texts))


def band_block(section: str, continued: bool) -> Block:
    """Lay out the full-width band that names a section.

    Args:
        section: Section name.
        continued: The section started on an earlier page.

    Returns:
        The band's block.

    """
    title: str = f"{section} (continued)" if continued else section
    placed, _ = _stack((Run(title, BOLD, 8.5, TEAL),), MARGIN_X + 9, CONTENT_W - 12, "left", 4.6, "section band")
    height: float = 17.0
    boxes: tuple[Box, ...] = (
        Box(MARGIN_X, 2.0, CONTENT_W, height - 2.0, BAND_FILL),
        Box(MARGIN_X, 2.0, 3.0, height - 2.0, TEAL),
    )
    return Block(height, boxes, tuple(placed))


def title_block() -> Block:
    """Lay out the document title and subtitle at the top of page 1.

    Returns:
        The title's block.

    """
    texts: tuple[Placed, ...] = (
        Placed("ac-control bill of materials", BOLD, 17.0, INK, MARGIN_X, 16.0, "left"),
        Placed(SUBTITLE, REGULAR, 9.0, MUTED, MARGIN_X, 30.0, "left"),
    )
    return Block(40.0, (Box(MARGIN_X, 36.0, CONTENT_W, 1.2, TEAL),), texts)


def _definitions(
    entries: Sequence[tuple[str, str]], x: float, width: float, term_width: float, top: float, context: str
) -> tuple[list[Placed], float]:
    """Lay out a list of terms in a bold column with their wrapped definitions beside them.

    Args:
        entries: `(term, definition)` pairs.
        x: Left edge on the page.
        width: Total width.
        term_width: Width of the term column.
        top: Distance of the first entry below the top of the block.
        context: Where the text comes from, for error messages.

    Returns:
        The placed lines and the height they take.

    """
    placed: list[Placed] = []
    dy: float = top
    for term, definition in entries:
        terms, term_height = _stack((Run(term, BOLD, BODY, TEAL),), x, term_width - 4, "left", dy, context)
        lines, line_height = _stack(
            (Run(definition, REGULAR, BODY, INK),), x + term_width, width - term_width, "left", dy, context
        )
        placed.extend(terms)
        placed.extend(lines)
        dy += max(term_height, line_height) + 2.0
    return placed, dy - top


def key_block() -> Block:
    """Lay out the key on page 1: quantity, sections, status words, purchase record, prices and the power rule.

    Returns:
        The key's block.

    """
    texts: list[Placed] = []
    left_w: float = 400.0
    gap: float = 22.0
    right_x: float = MARGIN_X + 10 + left_w + gap
    right_w: float = MARGIN_X + CONTENT_W - 10 - right_x
    texts.append(Placed("Quantity and sections", BOLD, 8.5, INK, MARGIN_X + 10, 14.0, "left"))
    texts.append(Placed("Status", BOLD, 8.5, INK, right_x, 14.0, "left"))
    quantity, quantity_h = _definitions(
        [
            (
                "Qty",
                "How many one controller needs, in the unit beside it. A pale dash means none: only the lines "
                "ordered without a role in the build have one.",
            ),
            (
                "Sections",
                f"The parts of one controller, from the Pi to the case ({CASE_PROJECT} holds both printed parts); "
                "the tools that build and check it; what serves every controller once; and last, what was ordered "
                "but has no role.",
            ),
        ],
        MARGIN_X + 10,
        left_w,
        50.0,
        20.0,
        "key",
    )
    statuses, statuses_h = _definitions(list(STATUSES.items()), right_x, right_w, 44.0, 20.0, "key")
    texts.extend(quantity)
    texts.extend(statuses)
    dy: float = 20.0 + max(quantity_h, statuses_h) + 3.0
    columns, columns_h = _definitions(
        [
            (
                "Purchase record",
                f"The row and quantity in {RECORD_LABEL}, the record of what has already been ordered for this "
                "project. A dash means it has no entry, so buy the part or check your parts box.",
            ),
            (
                "Price USD",
                "For one purchase unit, named under the price. 'DigiKey order' under it marks the unit price paid in "
                "the DigiKey order, at the quantity ordered (20 or 100 pieces, or the 153 m spool); a smaller order "
                "may cost more per piece. A date marks the price read on the vendor's page on that date. Check "
                "before ordering. An empty price means none was recorded or read.",
            ),
        ],
        MARGIN_X + 10,
        CONTENT_W - 20,
        72.0,
        dy,
        "key",
    )
    texts.extend(columns)
    dy += columns_h + 3.0
    warn_top: float = dy
    rule, rule_h = _stack(
        (Run(POWER_RULE, BOLD, 8.5, WARN_INK),), MARGIN_X + 10, CONTENT_W - 20, "left", warn_top + 4.0, "key"
    )
    texts.extend(rule)
    warn_h: float = rule_h + 8.0
    height: float = warn_top + warn_h + 6.0
    boxes: tuple[Box, ...] = (
        Box(MARGIN_X, 0.0, CONTENT_W, height - 6.0, KEY_FILL),
        Box(MARGIN_X, warn_top, CONTENT_W, warn_h, WARN_FILL),
        Box(MARGIN_X, warn_top, 3.0, warn_h, WARN_INK),
    )
    return Block(height, boxes, tuple(texts))


def running_head_block() -> Block:
    """Lay out the slim title line at the top of every page after the first.

    Returns:
        The running head's block.

    """
    texts: tuple[Placed, ...] = (
        Placed("ac-control bill of materials", BOLD, 9.0, INK, MARGIN_X, 9.0, "left"),
        Placed(RUNNING_LEGEND, REGULAR, BODY, SLATE, MARGIN_X + CONTENT_W, 9.0, "right"),
    )
    return Block(18.0, (Box(MARGIN_X, 13.0, CONTENT_W, 0.6, TEAL),), texts)


def missing_heading_block() -> Block:
    """Lay out the heading of the final list of lines that the purchase record does not cover.

    Returns:
        The heading's block.

    """
    texts: tuple[Placed, ...] = (
        Placed(MISSING_TITLE, BOLD, 10.0, INK, MARGIN_X + 9, 18.5, "left"),
        Placed(
            f"The lines one controller needs (a quantity above 0) that have no row in {RECORD_LABEL}, by their # in "
            "the table.",
            REGULAR,
            BODY,
            MUTED,
            MARGIN_X,
            36.0,
            "left",
        ),
    )
    boxes: tuple[Box, ...] = (
        Box(MARGIN_X, 6.0, CONTENT_W, 18.0, BAND_FILL),
        Box(MARGIN_X, 6.0, 3.0, 18.0, TEAL),
    )
    return Block(42.0, boxes, texts)


def final_list_item(row: BomRow) -> str:
    """Give the item text of a row in the final list: the item, marked `(if needed)` or `(optional)` by its status.

    Args:
        row: Row of the bill of materials.

    Returns:
        The text.

    """
    mark: str | None = FINAL_LIST_MARKS.get(row.status)
    return f"{row.item} {mark}" if mark else row.item


def _entry_columns(entries: Sequence[BomRow], x: float, width: float, top: float) -> tuple[list[Placed], float]:
    """Lay out `<line> <item>` entries in three columns, filled top to bottom.

    Args:
        entries: Rows to list.
        x: Left edge on the page.
        width: Total width of the three columns.
        top: Distance of the first entry below the top of the block.

    Returns:
        The placed lines and the height they take.

    """
    if not entries:
        return [Placed("None", REGULAR, BODY, SLATE, x + 20, top + BODY * BASELINE, "left")], BODY * LEADING
    count: int = 3
    per_column: int = -(-len(entries) // count)
    column_w: float = width / count
    placed: list[Placed] = []
    height: float = 0.0
    for column in range(count):
        dy: float = top
        for row in entries[column * per_column : (column + 1) * per_column]:
            left: float = x + column * column_w
            number, _ = _stack((Run(str(row.line), BOLD, BODY, TEAL),), left, 16.0, "right", dy, "final list")
            item, item_h = _stack(
                (Run(final_list_item(row), REGULAR, BODY, INK),),
                left + 20.0,
                column_w - 28.0,
                "left",
                dy,
                f"{CSV_LABEL} line {row.csv_line} (# {row.line}), final list",
            )
            placed.extend(number)
            placed.extend(item)
            dy += item_h + 1.5
        height = max(height, dy - top)
    return placed, height


def missing_block(missing: Missing) -> Block:
    """Lay out the parts and the tools that the purchase record does not cover.

    Args:
        missing: The parts and tools.

    Returns:
        The list's block.

    """
    texts: list[Placed] = []
    dy: float = 6.0
    label_w: float = 72.0
    for label, entries in ((PARTS_LABEL, missing.parts), (TOOLS_LABEL, missing.tools)):
        labels, label_h = _stack((Run(label, BOLD, BODY, INK),), MARGIN_X, label_w - 4.0, "left", dy, "final list")
        texts.extend(labels)
        placed, height = _entry_columns(entries, MARGIN_X + label_w, CONTENT_W - label_w, dy)
        texts.extend(placed)
        dy += max(height, label_h) + 4.0
    return Block(dy + 4.0, (Box(MARGIN_X, 1.0, CONTENT_W, 0.6, RULE),), tuple(texts))


class Pager:
    """Stack blocks down the pages, starting a new page when the next block does not fit."""

    def __init__(self) -> None:
        """Start with an empty first page."""
        self.pages: list[list[tuple[float, Block]]] = [[]]
        self.y: float = TOP

    def fits(self, height: float) -> bool:
        """Tell whether a block of a given height fits under the last one on the current page.

        Args:
            height: Block height in points.

        Returns:
            True when it fits above the bottom margin.

        """
        return self.y - height >= BOTTOM

    def place(self, block: Block) -> None:
        """Put a block under the last one on the current page.

        Args:
            block: Block to place.

        Raises:
            ValueError: If the block is taller than the space below the running head of an empty page.

        """
        if not self.fits(block.height):
            raise ValueError(f"A block {block.height:.1f} pt tall does not fit on a page: {block.texts[:1]}")
        self.pages[-1].append((self.y, block))
        self.y -= block.height

    def new_page(self) -> None:
        """Start a new page that begins with the running head."""
        self.pages.append([])
        self.y = TOP
        self.place(running_head_block())


def paginate(rows: Sequence[BomRow]) -> list[list[tuple[float, Block]]]:
    """Lay out every page: the title and key, the table and the final list.

    A section band is always followed by at least one row on its page, a row is never split, the column header
    starts the table on every page, and a section that continues on a new page repeats its band there.

    Args:
        rows: Validated rows, grouped by section.

    Returns:
        Per page, the blocks with the y of their top edges.

    Raises:
        ValueError: If a row or a block is taller than a page.

    """
    pager: Pager = Pager()
    pager.place(title_block())
    pager.place(key_block())
    header: Block = header_block()
    pager.y -= 6.0
    header_on_page: bool = False
    for section in SECTIONS:
        section_rows: list[BomRow] = [row for row in rows if row.section == section]
        if not section_rows:
            continue
        blocks: list[Block] = [row_block(row, shaded=index % 2 == 1) for index, row in enumerate(section_rows)]
        band: Block = band_block(section, continued=False)
        if not pager.fits((0.0 if header_on_page else header.height) + band.height + blocks[0].height):
            pager.new_page()
            header_on_page = False
        if not header_on_page:
            pager.place(header)
            header_on_page = True
        pager.place(band)
        for block in blocks:
            if not pager.fits(block.height):
                pager.new_page()
                pager.place(header)
                pager.place(band_block(section, continued=True))
            pager.place(block)

    heading: Block = missing_heading_block()
    block: Block = missing_block(missing_from_purchase_record(rows))
    pager.y -= 10.0
    if not pager.fits(heading.height + block.height):
        pager.new_page()
    pager.place(heading)
    pager.place(block)
    return pager.pages


def _draw_text(pdf: canvas.Canvas, top: float, text: Placed) -> None:
    """Draw one placed line of text.

    Args:
        pdf: Canvas.
        top: Page y of the top of its block.
        text: The line.

    """
    pdf.setFillColor(colors.HexColor(text.color))
    pdf.setFont(text.font, text.size)
    y: float = top - text.dy
    if text.align == "right":
        pdf.drawRightString(text.x, y, text.text)
    elif text.align == "centre":
        pdf.drawCentredString(text.x, y, text.text)
    else:
        pdf.drawString(text.x, y, text.text)


def _draw_footer(pdf: canvas.Canvas, page: int, pages: int) -> None:
    """Draw the footer rule, the PDF's name with the CSV it is generated from, and the page number.

    Args:
        pdf: Canvas.
        page: Page number from 1.
        pages: Number of pages.

    """
    pdf.setFillColor(colors.HexColor(RULE))
    pdf.rect(MARGIN_X, FOOTER_RULE_Y, CONTENT_W, 0.6, stroke=0, fill=1)
    pdf.setFillColor(colors.HexColor(SLATE))
    pdf.setFont(REGULAR, BODY)
    pdf.drawString(MARGIN_X, FOOTER_Y, f"ac-control | {PDF_LABEL}, generated from {CSV_LABEL}")
    pdf.drawRightString(MARGIN_X + CONTENT_W, FOOTER_Y, f"Page {page} of {pages}")


def draw_pages(pdf: canvas.Canvas, pages: Sequence[Sequence[tuple[float, Block]]]) -> None:
    """Draw laid-out pages onto a canvas.

    Args:
        pdf: Canvas.
        pages: Per page, the blocks with the y of their top edges.

    """
    for number, page in enumerate(pages, start=1):
        for top, block in page:
            for box in block.boxes:
                pdf.setFillColor(colors.HexColor(box.color))
                pdf.rect(box.x, top - box.dy - box.height, box.width, box.height, stroke=0, fill=1)
            for text in block.texts:
                _draw_text(pdf, top, text)
            if block.link is not None:
                rect: tuple[float, float, float, float] = (block.link.x0, top - block.height, block.link.x1, top)
                pdf.linkURL(block.link.url, rect, relative=0, thickness=0)
        _draw_footer(pdf, number, len(pages))
        pdf.showPage()


def generate_pdf(output_path: Path = PDF_PATH, csv_path: Path = CSV_PATH) -> Path:
    """Validate the bill of materials and write it as a PDF.

    Args:
        output_path: Destination `.pdf` file.
        csv_path: The bill of materials CSV.

    Returns:
        The `output_path` that was written.

    """
    pages: list[list[tuple[float, Block]]] = paginate(load_bom(csv_path))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Invariant mode fixes the embedded dates and document ID, so an unchanged CSV rebuilds identical bytes.
    pdf: canvas.Canvas = canvas.Canvas(str(output_path), pagesize=landscape(letter), invariant=1)
    pdf.setTitle("ac-control bill of materials")
    pdf.setAuthor("ac-control")
    draw_pages(pdf, pages)
    pdf.save()
    return output_path


if __name__ == "__main__":
    written: Path = generate_pdf()
    print(f"Generated bill of materials: {written} ({written.stat().st_size} bytes)")
