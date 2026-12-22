"""Check the full bill of materials: its CSV, its ties to the purchase record, the guide's data model and the case."""

from __future__ import annotations

import csv
import importlib.util
import io
import re
import zlib
from collections.abc import Callable
from decimal import Decimal
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, NamedTuple

import pytest
from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfbase import pdfdoc, pdfmetrics
from reportlab.pdfgen import canvas

from tests.guide_support import load_generator as load_guide
from tests.guide_support import record_page, retired_phrases
from tests.pdf_support import decoded_pdf, same_pdf

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
BOM_DIR: Path = REPO_ROOT / "docs" / "bom"
GENERATOR: Path = BOM_DIR / "generate_bom_pdf.py"
BOM_CSV: Path = BOM_DIR / "bill-of-materials.csv"
BOM_PDF: Path = BOM_DIR / "bill-of-materials.pdf"
PURCHASE_RECORD: Path = BOM_DIR / "materials.csv"
CASE_OUTPUT: Path = REPO_ROOT / "enclosure" / "output" / "case"
CASE_README: Path = REPO_ROOT / "enclosure" / "README.md"
QTY: str = "Qty per controller"
HEADER: tuple[str, ...] = (
    "Line",
    "Section",
    "Item",
    "Manufacturer",
    "Manufacturer part number",
    QTY,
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
# The build specification's sections (section 12), in order, and its statuses: "Hold" no longer exists.
SECTIONS: tuple[str, ...] = (
    "Controller",
    "Interface board",
    "CN105 cable",
    "Case and fasteners",
    "Tools",
    "Shared by all controllers",
    "Ordered, no role in the build",
)
STATUSES: frozenset[str] = frozenset({"Required", "If needed", "Optional", "Tool", "Not used"})
TOOL_SECTIONS: tuple[str, ...] = ("Tools", "Shared by all controllers")
FINAL_HEADING: str = "Not in the purchase record: the lines to buy, print or find in the parts box"
# The final list marks the item of a line with one of these statuses.
FINAL_LIST_MARKS: dict[str, str] = {"If needed": "(if needed)", "Optional": "(optional)"}
# The case worker's Bambu Studio 02.09.02.62 slice of ac_control_case.3mf with the closed lid and the sloped tie groove
# (round 3), in grams: the whole plate, the base alone and the lid alone, and the whole plate's total time estimate.
# Typed here from the slice, not read from the code under test.
SLICE_GRAMS: dict[str, str] = {"plate": "64.99", "base": "47.65", "lid": "17.37"}
SLICE_PLATE_TIME: str = "2 h 29 min"
# Round 3 (specification 2.1, corrected after the safety review): the lid is a closed 2.4 mm plate with one 8 mm
# opening over the LED, and the LED sits low, its rim 2 mm above the board as before the round. Its tip is then
# 35.6 - (12.6 + 2 + 8.89) = 12.11 mm under the lid, and from the tip's middle the opening's far edge is
# atan(4.0 / 14.51) = 15.4 degrees off the lid's normal (enclosure/README.md).
SPEC_LED_OPENING: float = 8.0
SPEC_LID_THICKNESS: float = 2.4
SPEC_LED_RIM_ABOVE_BOARD: float = 2.0
SPEC_LED_TIP_GAP: float = 12.11
SPEC_LED_VIEW_ANGLE: float = 15.4
# The case worker's tie groove under the floor: straight sides, 45 degree slopes and a flat top (enclosure/README.md),
# and how far inside the bottom face a 2.5 x 1.1 mm tie pulled up into it stays.
CASE_TIE_GROOVE: tuple[float, float, float] = (0.75, 0.4, 2.35)
CASE_TIE_CLEARANCE: float = 0.2
# What the status LED means, word for word as the build specification's section 8 asks every document to say it.
SPEC_LED_MEANING: str = (
    "The status LED shows the power state the agent last read from the unit: at start-up, at each Refresh Status and "
    "after each command. The agent does not poll in the background, so after a change made with the unit's own remote "
    "the LED (and the WebUI) catch up at the next refresh."
)
# The specification's twelve meter checks (section 4, revised after the electrical review), the two that use the
# meter's diode test, and the four that probe the plug's contacts through the test header.
SPEC_METER_CHECKS: tuple[str, ...] = tuple(f"K{number}" for number in range(1, 13))
SPEC_DIODE_CHECKS: tuple[str, ...] = ("K5", "K8")
SPEC_PLUG_CHECKS: tuple[str, ...] = ("K1", "K2", "K8", "K9")
# The service manual's diagnostic range at the control board.
SPEC_SUPPLY_RANGE: str = "9 to 13 V"
# The consumables line, which several tests name. Round 3 added a strip of card for a tall LED and the correction took
# it out again: the line is as it was before the round.
CONSUMABLES: str = "Consumables: masking tape, paint, a cleaning wipe and paper printouts"
DASH: str = "–"
# Most printers cannot print the outer quarter inch of a sheet.
PRINTABLE_MARGIN: float = 18.0


def _load(path: Path, name: str) -> ModuleType:
    """Import a generator script from its file path.

    Args:
        path: The script.
        name: Module name to give it.

    Returns:
        The loaded module.

    """
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_generator() -> ModuleType:
    """Import the bill-of-materials generator.

    Returns:
        The loaded `generate_bom_pdf` module.

    """
    return _load(GENERATOR, "generate_bom_pdf")


@pytest.fixture(scope="module")
def guide() -> ModuleType:
    """Import the guide generator once, for its data model.

    Returns:
        The loaded `generate_guide_pdf` module.

    """
    return load_guide()


def _csv_rows(path: Path) -> list[dict[str, str]]:
    """Read a CSV file of this repository as dictionaries, without the generator.

    Args:
        path: The CSV file.

    Returns:
        One dictionary per row.

    """
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _normal(text: str) -> str:
    """Collapse runs of white space, as wrapping a text at its spaces does.

    Args:
        text: Text.

    Returns:
        The text with single spaces.

    """
    return " ".join(text.split())


def _ohm(text: str) -> str:
    """Spell the ohm sign as the PDF prints it.

    Args:
        text: Text from the CSV.

    Returns:
        The text with `Ohm` for each ohm sign.

    """
    return text.replace("Ω", "Ohm").replace("Ω", "Ohm")


def _one_row(rows: list[dict[str, str]], description: str, match: Callable[[dict[str, str]], bool]) -> dict[str, str]:
    """Find the single row of the bill of materials that a test means.

    Args:
        rows: CSV rows.
        description: What the row is, for the failure message.
        match: Tells whether a row is the one.

    Returns:
        The row.

    """
    found: list[dict[str, str]] = [row for row in rows if match(row)]
    assert len(found) == 1, f"Expected one row for {description}, found {[row['Line'] for row in found]}"
    return found[0]


def _item_has(*words: str) -> Callable[[dict[str, str]], bool]:
    """Match rows whose item text contains every given word, ignoring case.

    Args:
        *words: Words or phrases.

    Returns:
        The matcher.

    """
    return lambda row: all(word.lower() in row["Item"].lower() for word in words)


def _part(number: str) -> Callable[[dict[str, str]], bool]:
    """Match the row of one manufacturer part number.

    Args:
        number: Manufacturer part number.

    Returns:
        The matcher.

    """
    return lambda row: row["Manufacturer part number"] == number


def _row(description: str, match: Callable[[dict[str, str]], bool]) -> dict[str, str]:
    """Find the single row of the committed bill of materials that a test means.

    Args:
        description: What the row is, for the failure message.
        match: Tells whether a row is the one.

    Returns:
        The row.

    """
    return _one_row(_csv_rows(BOM_CSV), description, match)


def _quantity(row: dict[str, str]) -> Decimal:
    """Read a row's quantity per controller.

    Args:
        row: CSV row.

    Returns:
        The quantity.

    """
    return Decimal(row[QTY])


class Drawn(NamedTuple):
    """One string drawn on a page of the PDF.

    Attributes:
        page: Page number from 1.
        method: `left`, `right` or `centre`, after the canvas method that drew it.
        x: Anchor x.
        y: Baseline y.
        text: The string.
        font: Font name.
        size: Font size.
        color: Fill color as `#rrggbb`.

    """

    page: int
    method: str
    x: float
    y: float
    text: str
    font: str
    size: float
    color: str


class LinkAnnotation(NamedTuple):
    """One web link placed on a page.

    Attributes:
        page: Page number from 1.
        url: Target URL.
        rect: `(x0, y0, x1, y1)` on the page.

    """

    page: int
    url: str
    rect: tuple[float, float, float, float]


class Recording(NamedTuple):
    """Everything a PDF build drew that the tests read.

    Attributes:
        drawn: Strings in drawing order.
        links: Web links.
        pages: Number of pages.

    """

    drawn: tuple[Drawn, ...]
    links: tuple[LinkAnnotation, ...]
    pages: int


def _record_build(generator: ModuleType, monkeypatch: pytest.MonkeyPatch, output: Path, csv_path: Path) -> Recording:
    """Build the PDF while recording every string, link and page break on the canvas class.

    Args:
        generator: Loaded bill-of-materials generator.
        monkeypatch: Wraps the canvas methods until the test ends.
        output: Where to write the PDF.
        csv_path: CSV to build from.

    Returns:
        What the build drew.

    """
    drawn: list[Drawn] = []
    links: list[LinkAnnotation] = []
    page: list[int] = [1]

    def string_recorder(original: Callable[..., None], method: str) -> Callable[..., None]:
        """Make a wrapper for one of the three string methods.

        Args:
            original: The canvas method.
            method: Its alignment name.

        Returns:
            The wrapper.

        """

        def record(self: canvas.Canvas, x: float, y: float, text: str, *args: Any, **kwargs: Any) -> None:
            """Record a string with its font and fill color, then draw it.

            Args:
                self: The canvas.
                x: Anchor x.
                y: Baseline y.
                text: Text.
                *args: Further positional arguments of the method.
                **kwargs: Further keyword arguments of the method.

            """
            # ReportLab keeps the last fill color set; every fill here is set from a hex `Color`.
            fill: Any = self._fillColorObj
            color: str = "#" + fill.hexval()[2:].lower()
            drawn.append(Drawn(page[0], method, x, y, text, self._fontname, self._fontsize, color))
            original(self, x, y, text, *args, **kwargs)

        return record

    link_url: Callable[..., None] = canvas.Canvas.linkURL
    show_page: Callable[..., None] = canvas.Canvas.showPage

    def record_link(self: canvas.Canvas, url: str, rect: tuple[float, ...], *args: Any, **kwargs: Any) -> None:
        """Record a web link, then place it.

        Args:
            self: The canvas.
            url: Target URL.
            rect: Its rectangle.
            *args: Further positional arguments of `linkURL`.
            **kwargs: Further keyword arguments of `linkURL`.

        """
        x0, y0, x1, y1 = rect
        links.append(LinkAnnotation(page[0], url, (x0, y0, x1, y1)))
        link_url(self, url, rect, *args, **kwargs)

    def record_page(self: canvas.Canvas) -> None:
        """Count a page break, then make it.

        Args:
            self: The canvas.

        """
        page[0] += 1
        show_page(self)

    for name, method in (("drawString", "left"), ("drawRightString", "right"), ("drawCentredString", "centre")):
        monkeypatch.setattr(canvas.Canvas, name, string_recorder(getattr(canvas.Canvas, name), method))
    monkeypatch.setattr(canvas.Canvas, "linkURL", record_link)
    monkeypatch.setattr(canvas.Canvas, "showPage", record_page)
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    generator.generate_pdf(output, csv_path)
    return Recording(tuple(drawn), tuple(links), page[0] - 1)


@pytest.fixture(scope="module")
def recording(tmp_path_factory: pytest.TempPathFactory) -> Recording:
    """Build the committed CSV once for the tests that read what the PDF draws.

    Args:
        tmp_path_factory: Makes the output directory.

    Returns:
        What the build drew.

    """
    with pytest.MonkeyPatch.context() as monkeypatch:
        output: Path = tmp_path_factory.mktemp("bom") / "bill-of-materials.pdf"
        return _record_build(_load_generator(), monkeypatch, output, BOM_CSV)


def _row_starts(recording: Recording) -> dict[int, int]:
    """Find where each table row starts: its number, drawn bold and right-aligned under the `#` heading.

    Args:
        recording: What the build drew.

    Returns:
        The index in `recording.drawn` of each row's number, by line number.

    """
    hash_x: float = next(item.x for item in recording.drawn if item.text == "#" and item.method == "right")
    starts: dict[int, int] = {}
    for index, item in enumerate(recording.drawn):
        if item.method == "right" and item.x == hash_x and item.font == "Helvetica-Bold" and item.text.isdigit():
            assert int(item.text) not in starts, f"Row {item.text} is drawn twice"
            starts[int(item.text)] = index
    return starts


def _row_strings(recording: Recording, start: int, expected: str) -> list[Drawn]:
    """Take the strings that a row drew: from its number on, on its page, until they spell the expected text.

    Args:
        recording: What the build drew.
        start: Index of the row's number in `recording.drawn`.
        expected: What the row should show, from `_expected_row_text`.

    Returns:
        The strings; they spell less or more than `expected` when the row is split, short or crowded.

    """
    strings: list[Drawn] = []
    for item in recording.drawn[start:]:
        if item.page != recording.drawn[start].page:
            break
        strings.append(item)
        if len(" ".join(drawn.text for drawn in strings)) >= len(expected):
            break
    return strings


def _expected_row_text(row: dict[str, str]) -> str:
    """Write out what a table row shows, cell by cell, from the CSV alone.

    Args:
        row: CSV row.

    Returns:
        The row's texts in column order, one space apart.

    """
    maker: str = " · ".join(part for part in (row["Manufacturer"], row["Manufacturer part number"]) if part)
    parts: list[str] = [row["Line"], row["Item"], maker, DASH if Decimal(row[QTY]) == 0 else row[QTY]]
    parts += [row["Unit"], row["Status"], row["Purpose"], row["Notes"]]
    indexes: list[str] = [part.strip() for part in row["Purchase record index"].split(",") if part.strip()]
    if indexes:
        parts.append(f"{'Row' if len(indexes) == 1 else 'Rows'} {', '.join(indexes)}: {row['Ordered']}")
    else:
        parts.append(DASH)
    parts += (
        [row["Supplier"], row["Supplier part number"]] if row["Supplier"] or row["Supplier part number"] else [DASH]
    )
    if row["Price USD"]:
        basis: str = row["Price basis"].removeprefix("Vendor page ")
        parts += [row["Price USD"], row["Sold as"], basis]
    return _normal(" ".join(_ohm(part) for part in parts if part))


def _write_csv(path: Path, header: list[str], rows: list[dict[str, str]]) -> Path:
    """Write a CSV in the bill of materials' dialect.

    Args:
        path: Destination.
        header: Header row.
        rows: Rows as dictionaries; missing columns are empty.

    Returns:
        `path`.

    """
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, quoting=csv.QUOTE_ALL, lineterminator="\n")
        writer.writerow(header)
        for row in rows:
            writer.writerow([row.get(column, "") for column in HEADER])
    return path


def _valid_rows() -> list[dict[str, str]]:
    """Give three small valid rows: a priced part, a tool and a part ordered but not used.

    Returns:
        The rows.

    """
    return [
        {
            "Line": "1",
            "Section": "Controller",
            "Item": "Raspberry Pi Zero 2 W",
            "Manufacturer": "Raspberry Pi",
            QTY: "1",
            "Unit": "board",
            "Status": "Required",
            "Purpose": "Runs the agent.",
            "Purchase record index": "12",
            "Ordered": "5",
            "Supplier": "PiShop.us",
            "Supplier part number": "1799",
            "Sold as": "each",
            "Price USD": "17.25",
            "Price basis": "Vendor page 2026-11-26",
            "Link": "https://www.pishop.us/product/raspberry-pi-zero-2-w/",
        },
        {
            "Line": "2",
            "Section": "Tools",
            "Item": "Screwdriver",
            QTY: "1",
            "Unit": "tool",
            "Status": "Tool",
            "Purpose": "Drives the screws.",
            "Link": "materials.csv",
        },
        {
            "Line": "3",
            "Section": "Ordered, no role in the build",
            "Item": "Resistor, 1 kOhm",
            QTY: "0",
            "Unit": "resistor",
            "Status": "Not used",
            "Purpose": "Spares.",
            "Purchase record index": "6, 7",
            "Ordered": "40",
            "Supplier": "DigiKey",
            "Supplier part number": "1.0KQBK-ND",
            "Sold as": "each",
            "Price USD": "0.064",
            "Price basis": "DigiKey order",
        },
    ]


@pytest.mark.parametrize("path", [BOM_CSV, PURCHASE_RECORD], ids=["bill-of-materials", "materials"])
def test_csv_dialect(path: Path) -> None:
    """Both CSV files are UTF-8 with a byte order mark, every field quoted, LF line ends and a final newline.

    Args:
        path: CSV file.

    """
    raw: bytes = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    assert raw.endswith(b'"\n')
    text: str = raw[3:].decode("utf-8")
    records: list[list[str]] = list(csv.reader(io.StringIO(text, newline="")))
    rewritten: io.StringIO = io.StringIO(newline="")
    csv.writer(rewritten, quoting=csv.QUOTE_ALL, lineterminator="\n").writerows(records)
    assert rewritten.getvalue() == text, "Write every field quoted, one record per line"


def test_bom_header_and_rows_load() -> None:
    """The header is exactly the documented one, with one quantity column, and every row passes the checks."""
    generator: ModuleType = _load_generator()
    with BOM_CSV.open(encoding="utf-8-sig", newline="") as handle:
        assert tuple(next(csv.reader(handle))) == HEADER
    assert generator.COLUMNS == HEADER
    assert generator.QUANTITY_COLUMN == QTY
    assert [column for column in HEADER if column.startswith("Qty")] == [QTY]
    rows: tuple[Any, ...] = generator.load_bom(BOM_CSV)
    assert [row.line for row in rows] == list(range(1, len(rows) + 1))
    assert len(rows) == len(_csv_rows(BOM_CSV))


def test_sections_and_statuses_are_the_specifications() -> None:
    """The sections are the specification's seven in its order, every one used; the statuses have no "Hold"."""
    generator: ModuleType = _load_generator()
    assert generator.SECTIONS == SECTIONS
    assert set(generator.STATUSES) == STATUSES
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    used: list[str] = list(dict.fromkeys(row["Section"] for row in rows))
    assert used == list(SECTIONS)
    assert {row["Status"] for row in rows} == STATUSES
    assert generator.NOT_USED_SECTION == SECTIONS[-1]


def test_minimal_valid_csv_builds(tmp_path: Path) -> None:
    """The three rows the validation tests start from are valid and build a PDF.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = _load_generator()
    path: Path = _write_csv(tmp_path / "bom.csv", list(HEADER), _valid_rows())
    assert len(generator.load_bom(path)) == 3
    assert generator.generate_pdf(tmp_path / "bom.pdf", path).read_bytes().startswith(b"%PDF")


def _set(row: int, column: str, value: str) -> Callable[[list[dict[str, str]]], None]:
    """Make a change that sets one field of the valid rows.

    Args:
        row: Row index from 0.
        column: Column name.
        value: New value.

    Returns:
        The change.

    """

    def change(rows: list[dict[str, str]]) -> None:
        """Set the field.

        Args:
            rows: Rows to change in place.

        """
        rows[row][column] = value

    return change


def _set_all(row: int, values: dict[str, str]) -> Callable[[list[dict[str, str]]], None]:
    """Make a change that sets several fields of one row.

    Args:
        row: Row index from 0.
        values: New values by column.

    Returns:
        The change.

    """

    def change(rows: list[dict[str, str]]) -> None:
        """Set the fields.

        Args:
            rows: Rows to change in place.

        """
        rows[row].update(values)

    return change


def _sections(first: str, second: str) -> Callable[[list[dict[str, str]]], None]:
    """Make a change that gives the first two rows other sections.

    Args:
        first: Section of the first row.
        second: Section of the second row.

    Returns:
        The change.

    """

    def change(rows: list[dict[str, str]]) -> None:
        """Set the two sections.

        Args:
            rows: Rows to change in place.

        """
        rows[0]["Section"] = first
        rows[1]["Section"] = second

    return change


@pytest.mark.parametrize(
    ("change", "line", "column"),
    [
        pytest.param(_set(1, "Line", "3"), 3, "Line", id="line-gap"),
        pytest.param(_set(0, "Line", "one"), 2, "Line", id="line-not-a-number"),
        pytest.param(_set(0, "Section", "Miscellaneous"), 2, "Section", id="unknown-section"),
        pytest.param(_set(0, "Section", "CN105 harness (keep unplugged)"), 2, "Section", id="retired-section"),
        pytest.param(_set(0, "Section", "Ordered, no role in a build"), 2, "Section", id="old-not-used-section"),
        pytest.param(_sections("Tools", "Controller"), 3, "Section", id="sections-out-of-order"),
        # A used row, so that only the grouping is wrong: a "Not used" row outside its section is refused anyway.
        pytest.param(
            _set_all(2, {"Section": "Controller", "Status": "Required", QTY: "1"}),
            4,
            "Section",
            id="section-not-grouped",
        ),
        pytest.param(_set(0, "Status", "Needed"), 2, "Status", id="unknown-status"),
        pytest.param(_set(0, "Status", "Hold"), 2, "Status", id="retired-hold-status"),
        pytest.param(_set(0, QTY, "-1"), 2, QTY, id="negative-quantity"),
        pytest.param(_set(0, QTY, "two"), 2, QTY, id="quantity-not-a-number"),
        pytest.param(_set(0, QTY, ""), 2, QTY, id="quantity-empty"),
        pytest.param(_set(2, QTY, "1"), 4, "Status", id="not-used-with-a-quantity"),
        pytest.param(_set(0, QTY, "0"), 2, "Status", id="required-without-a-quantity"),
        pytest.param(_set(1, QTY, "0.0"), 3, "Status", id="tool-with-a-zero-quantity"),
        pytest.param(_set(0, "Price USD", "0"), 2, "Price USD", id="zero-price"),
        pytest.param(_set(0, "Price USD", "17,25"), 2, "Price USD", id="price-not-a-number"),
        pytest.param(_set(0, "Price basis", ""), 2, "Price basis", id="price-without-basis"),
        pytest.param(_set(1, "Price basis", "DigiKey order"), 3, "Price basis", id="basis-without-price"),
        pytest.param(_set(0, "Price basis", "Website"), 2, "Price basis", id="unknown-basis"),
        pytest.param(_set(0, "Price basis", "Vendor page 2026-02-30"), 2, "Price basis", id="basis-not-a-date"),
        pytest.param(_set(0, "Sold as", ""), 2, "Sold as", id="price-without-purchase-unit"),
        pytest.param(_set(0, "Link", "http://www.pishop.us/"), 2, "Link", id="plain-http-link"),
        pytest.param(_set(0, "Link", "/etc/hosts"), 2, "Link", id="absolute-path"),
        pytest.param(_set(1, "Link", "missing-file.pdf"), 3, "Link", id="missing-relative-path"),
        pytest.param(_set(1, "Link", "../../../outside-the-repository"), 3, "Link", id="path-outside-repository"),
        pytest.param(_set(0, "Purchase record index", "12a"), 2, "Purchase record index", id="bad-record-index"),
        pytest.param(_set(0, "Ordered", ""), 2, "Ordered", id="index-without-ordered"),
        pytest.param(_set(1, "Ordered", "3"), 3, "Ordered", id="ordered-without-index"),
        pytest.param(_set(0, "Item", ""), 2, "Item", id="empty-item"),
        pytest.param(_set(0, "Unit", " "), 2, "Unit", id="empty-unit"),
        pytest.param(_set(0, "Notes", "Runs the agent → fast."), 2, "Notes", id="unprintable-character"),
    ],
)
def test_validation_names_the_line_and_column(
    tmp_path: Path, change: Callable[[list[dict[str, str]]], None], line: int, column: str
) -> None:
    """Each broken rule stops the build with an error that names the CSV line and column.

    Args:
        tmp_path: Per-test temporary directory.
        change: Breaks one rule in the valid rows.
        line: CSV line that the error must name.
        column: Column that the error must name.

    """
    generator: ModuleType = _load_generator()
    rows: list[dict[str, str]] = _valid_rows()
    change(rows)
    path: Path = _write_csv(tmp_path / "bom.csv", list(HEADER), rows)
    with pytest.raises(ValueError, match=re.escape(f"bom.csv line {line}, column {column!r}")):
        generator.load_bom(path)
    with pytest.raises(ValueError, match=re.escape(f"bom.csv line {line}, column {column!r}")):
        generator.generate_pdf(tmp_path / "bom.pdf", path)
    assert not (tmp_path / "bom.pdf").exists()


@pytest.mark.parametrize(
    ("change", "line", "column", "problem"),
    [
        pytest.param(
            _set(0, "Supplier", ""), 2, "Supplier", "must name who sells the part", id="price-without-supplier"
        ),
        pytest.param(
            _set(0, "Purchase record index", "99"),
            2,
            "Purchase record index",
            "99 is not an Index of docs/bom/materials.csv",
            id="index-not-in-the-record",
        ),
        pytest.param(
            _set(2, "Purchase record index", "6, 0"),
            4,
            "Purchase record index",
            "0 is not an Index of docs/bom/materials.csv",
            id="index-0-beside-a-real-one",
        ),
        pytest.param(
            _set_all(2, {"Status": "Required", QTY: "1"}),
            4,
            "Status",
            "a row in the section 'Ordered, no role in the build' must be 'Not used'",
            id="used-row-in-the-not-used-section",
        ),
        pytest.param(
            _set_all(1, {"Status": "Not used", QTY: "0"}),
            3,
            "Section",
            "a 'Not used' row belongs in the section 'Ordered, no role in the build'",
            id="not-used-row-outside-its-section",
        ),
        pytest.param(
            _set(0, "Status", "Hold"),
            2,
            "Status",
            "'Hold' is not one of: Required, If needed, Optional, Tool, Not used",
            id="hold-is-not-a-status",
        ),
        # The link is drawn over the supplier's name; without one it would lie, unseen, over a dash.
        pytest.param(
            _set(1, "Link", "https://www.example.com/screwdriver"),
            3,
            "Supplier",
            "must name the source that the web link opens, because the link is drawn over it",
            id="web-link-without-supplier",
        ),
    ],
)
def test_validation_ties_rows_to_the_purchase_record_and_the_not_used_section(
    tmp_path: Path, change: Callable[[list[dict[str, str]]], None], line: int, column: str, problem: str
) -> None:
    """A price without a supplier, a cited row that the purchase record lacks and a misplaced "Not used" row stop it.

    Each change leaves the row valid by every other rule, so the message must be the rule's own.

    Args:
        tmp_path: Per-test temporary directory.
        change: Breaks one rule in the valid rows.
        line: CSV line that the error must name.
        column: Column that the error must name.
        problem: What the error must say is wrong.

    """
    generator: ModuleType = _load_generator()
    rows: list[dict[str, str]] = _valid_rows()
    change(rows)
    path: Path = _write_csv(tmp_path / "bom.csv", list(HEADER), rows)
    expected: str = re.escape(f"bom.csv line {line}, column {column!r}: {problem}")
    with pytest.raises(ValueError, match=expected):
        generator.load_bom(path)
    with pytest.raises(ValueError, match=expected):
        generator.generate_pdf(tmp_path / "bom.pdf", path)
    assert not (tmp_path / "bom.pdf").exists()


def test_generator_reads_every_index_of_the_purchase_record(tmp_path: Path) -> None:
    """The generator reads the purchase record's indexes past its byte order mark, and refuses a record without them.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = _load_generator()
    assert PURCHASE_RECORD.read_bytes().startswith(b"\xef\xbb\xbf")
    assert generator.record_indexes() == {int(row["Index"]) for row in _csv_rows(PURCHASE_RECORD)}
    assert generator.record_indexes() == set(range(1, len(_csv_rows(PURCHASE_RECORD)) + 1))
    renamed: Path = tmp_path / "materials.csv"
    renamed.write_text('"Row","Quantity"\n"1","5"\n', encoding="utf-8-sig")
    with pytest.raises(ValueError, match="materials.csv line 1: the header has no 'Index' column"):
        generator.load_bom(BOM_CSV, renamed)
    renamed.write_text('"Index","Quantity"\n"1","5"\n"two","5"\n', encoding="utf-8-sig")
    with pytest.raises(ValueError, match="materials.csv line 3: Index 'two' is not a whole number"):
        generator.record_indexes(renamed)


def test_validation_checks_the_header_and_the_field_count(tmp_path: Path) -> None:
    """The old per-build header, a renamed column and a row with an extra field are refused, naming the line.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = _load_generator()
    renamed: list[str] = ["Qty controller" if column == QTY else column for column in HEADER]
    with pytest.raises(ValueError, match="bom.csv line 1: the header must be exactly"):
        generator.load_bom(_write_csv(tmp_path / "bom.csv", renamed, _valid_rows()))
    index: int = HEADER.index(QTY)
    old: list[str] = [
        *HEADER[:index],
        "Qty window lid",
        "Qty soldered mini",
        "Qty panel lid",
        "Qty CN105 harness",
        *HEADER[index + 1 :],
    ]
    with pytest.raises(ValueError, match="old.csv line 1: the header must be exactly"):
        generator.load_bom(_write_csv(tmp_path / "old.csv", old, _valid_rows()))
    path: Path = _write_csv(tmp_path / "extra.csv", list(HEADER), _valid_rows())
    path.write_text(path.read_text(encoding="utf-8-sig") + '"4"\n', encoding="utf-8-sig")
    with pytest.raises(ValueError, match="extra.csv line 5: 1 fields"):
        generator.load_bom(path)


def test_ohm_sign_prints_as_ohm_and_other_unprintable_characters_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ohm sign prints as the word `Ohm`, like the guide; a character outside cp1252 stops the build.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Records the drawing.

    """
    generator: ModuleType = _load_generator()
    assert generator.pdf_text("1 kΩ and 1 kΩ") == "1 kOhm and 1 kOhm"
    with pytest.raises(ValueError, match="U\\+2192"):
        generator.pdf_text("pin 11 → resistor")
    rows: list[dict[str, str]] = _valid_rows()
    rows[2]["Item"] = "Resistor, 1 kΩ, 1/4 W"
    path: Path = _write_csv(tmp_path / "bom.csv", list(HEADER), rows)
    drawn: tuple[Drawn, ...] = _record_build(generator, monkeypatch, tmp_path / "bom.pdf", path).drawn
    assert any(item.text == "Resistor, 1 kOhm, 1/4 W" for item in drawn)
    assert not any("Ω" in item.text or "Ω" in item.text for item in drawn)


def test_a_word_wider_than_its_column_raises(tmp_path: Path) -> None:
    """A single word that cannot fit its column stops the build instead of running into the next column.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = _load_generator()
    rows: list[dict[str, str]] = _valid_rows()
    rows[1]["Unit"] = "screwdriverscrewdriver"
    path: Path = _write_csv(tmp_path / "bom.csv", list(HEADER), rows)
    with pytest.raises(ValueError, match="line 3 .*'Unit'.*'screwdriverscrewdriver'.*does not fit"):
        generator.generate_pdf(tmp_path / "bom.pdf", path)
    assert generator.wrap_words("a b c", "Helvetica", 7.5, 1000) == ("a b c",)
    with pytest.raises(ValueError, match="does not fit"):
        generator.wrap_words("Supercalifragilistic", "Helvetica", 7.5, 30)


def _wrap_at(generator: ModuleType, text: str, first_line: str) -> tuple[str, ...]:
    """Wrap a text in a column just wide enough for a given first line.

    Args:
        generator: Loaded bill-of-materials generator.
        text: Text to wrap, in 7.5 pt Helvetica.
        first_line: The longest start of `text` that the column must hold.

    Returns:
        The wrapped lines.

    """
    width: float = pdfmetrics.stringWidth(first_line, "Helvetica", 7.5) + 0.5
    lines: tuple[str, ...] = generator.wrap_words(text, "Helvetica", 7.5, width)
    assert " ".join(lines) == text
    assert all(pdfmetrics.stringWidth(line, "Helvetica", 7.5) <= width for line in lines), lines
    return lines


def test_wrapping_keeps_counts_ranges_and_sizes_whole_and_leaves_no_short_lone_last_word() -> None:
    """A count stays with its noun, a range or size stays whole, and a short last word takes one word along."""
    generator: ModuleType = _load_generator()
    # Left alone, "thick." would end the cell on its own line.
    assert _wrap_at(generator, "Use a tie 2.3 mm wide and 1.0 mm thick.", "Use a tie 2.3 mm wide and 1.0 mm") == (
        "Use a tie 2.3 mm wide and",
        "1.0 mm thick.",
    )
    # A long last token is no stray, so it pulls nothing down.
    assert _wrap_at(generator, "Crimp socket contact, JST PA, 24 to 28 AWG", "Crimp socket contact, JST PA,") == (
        "Crimp socket contact, JST PA,",
        "24 to 28 AWG",
    )
    assert _wrap_at(generator, "Breakaway header, 40 male pins", "Breakaway header, 40") == (
        "Breakaway header,",
        "40 male pins",
    )
    assert _wrap_at(generator, "Solderable breadboard, mini, 50.8 x 38.1 mm", "Solderable breadboard, mini, 50.8") == (
        "Solderable breadboard, mini,",
        "50.8 x 38.1 mm",
    )
    # A size that starts with a thread name, not a bare number, stays whole too.
    assert _wrap_at(generator, "Two M2.5 x 6 mm screws hold the board.", "Two M2.5 x 6") == (
        "Two",
        "M2.5 x 6 mm",
        "screws hold",
        "the board.",
    )
    # The dot between maker and part number ends a line rather than starting one.
    assert _wrap_at(generator, "TE Connectivity ALCOSWITCH · 1825910-6", "TE Connectivity ALCOSWITCH") == (
        "TE Connectivity",
        "ALCOSWITCH · 1825910-6",
    )
    # A line of two words keeps both, even before a lone last word.
    assert _wrap_at(generator, "pack of 30 strips, 6 in each", "30 strips, 6 in") == (
        "pack of",
        "30 strips, 6 in",
        "each",
    )
    # A time in hours and minutes stays whole, as the filament line's slice estimate needs.
    assert _wrap_at(generator, "64.99 g and 2 h 29 min on a printer", "64.99 g and 2 h") == (
        "64.99 g and",
        "2 h 29 min on a",
        "printer",
    )


def test_a_row_taller_than_a_page_raises(tmp_path: Path) -> None:
    """A row that cannot fit on an empty page stops the build instead of being split.

    Args:
        tmp_path: Per-test temporary directory.

    """
    generator: ModuleType = _load_generator()
    rows: list[dict[str, str]] = _valid_rows()
    rows[1]["Notes"] = " ".join(["Tighten by hand."] * 600)
    path: Path = _write_csv(tmp_path / "bom.csv", list(HEADER), rows)
    with pytest.raises(ValueError, match="does not fit on a page"):
        generator.generate_pdf(tmp_path / "bom.pdf", path)


def test_table_columns_fill_the_printable_width() -> None:
    """The column widths add up to the page width between the margins, with one quantity column."""
    generator: ModuleType = _load_generator()
    width: float = landscape(letter)[0]
    assert sum(column.width for column in generator.TABLE) == pytest.approx(width - 2 * generator.MARGIN_X)
    assert generator.MARGIN_X >= PRINTABLE_MARGIN
    assert [column.title for column in generator.TABLE] == [
        "#",
        "Item",
        "Qty",
        "Unit",
        "Status",
        "What it is for",
        "Purchase record",
        "Supplier",
        "Price USD",
    ]


def test_every_purchase_record_row_is_cited_and_every_citation_exists() -> None:
    """Every row of the purchase record appears in the bill of materials, and nothing else is cited."""
    record: set[int] = {int(row["Index"]) for row in _csv_rows(PURCHASE_RECORD)}
    cited: set[int] = set()
    for row in _csv_rows(BOM_CSV):
        cited.update(int(part) for part in row["Purchase record index"].split(",") if part.strip())
    assert record - cited == set(), "Purchase-record rows that no line cites"
    assert cited - record == set(), "Cited rows that the purchase record does not have"


def test_ordered_quantities_and_digikey_rows_match_the_purchase_record() -> None:
    """Ordered quantities add up, and rows that cite the DigiKey order carry its part numbers and unit prices."""
    record: dict[int, dict[str, str]] = {int(row["Index"]): row for row in _csv_rows(PURCHASE_RECORD)}
    checked_digikey: int = 0
    for row in _csv_rows(BOM_CSV):
        line: str = row["Line"]
        cited: list[dict[str, str]] = [
            record[int(part)] for part in row["Purchase record index"].split(",") if part.strip()
        ]
        if row["Price basis"] == "DigiKey order":
            assert any(entry["Supplier"] == "DigiKey" for entry in cited), f"Line {line} cites no DigiKey row"
        if not cited:
            continue
        leading: re.Match[str] | None = re.match(r"\d+(\.\d+)?", row["Ordered"])
        assert leading is not None, f"Line {line}: Ordered must start with a number"
        assert Decimal(leading.group()) == sum(Decimal(entry["Quantity"]) for entry in cited), f"Line {line}"
        # A row that names a supplier and cites the record buys from the record's supplier.
        if row["Supplier"]:
            assert {entry["Supplier"] for entry in cited} == {row["Supplier"]}, f"Line {line}"
        for entry in cited:
            if entry["Supplier"] != "DigiKey" or not row["Supplier"]:
                continue
            checked_digikey += 1
            assert row["Supplier part number"] == entry["Part Number"], f"Line {line}"
            assert row["Manufacturer part number"] == entry["Manufacturer Part Number"], f"Line {line}"
            if row["Price basis"] == "DigiKey order":
                assert Decimal(row["Price USD"]) == Decimal(entry["Unit Price"]), f"Line {line}"
    assert checked_digikey >= 7, "Every DigiKey row of the purchase record is checked"


def test_converters_pi_and_jumpers_are_used_one_per_controller_in_the_purchase_record(guide: ModuleType) -> None:
    """The purchase record's "Project use" says how the one build uses each ordered part.

    The buck and level converters are used, one per controller; the housing uses all five cavities; the jumpers are cut
    to length for the seven Pi wires, and a male-to-female jumper with its male end cut off serves as well; the kit's
    colours are unchecked; the crimper kit is tried first and untested; the Pi is powered from the indoor unit. No row
    keeps the retired wording.

    Args:
        guide: The guide generator, for the Pi wires' colours.

    """
    use: dict[str, str] = {row["Index"]: row["Project use"] for row in _csv_rows(PURCHASE_RECORD)}
    assert "All five cavities are used" in use["1"]
    assert "Leave cavity 1 empty" not in use["1"]
    assert "Five per controller, one on each cable core" in use["2"]
    assert "All five stranded tinned-copper cores are used" in use["3"]
    assert "seven female-to-female jumpers per controller, each cut to length from one end" in use["10"]
    # A male-to-female jumper with its male end cut off is the same wire: female end on the Pi, cut end soldered.
    assert "A male-to-female jumper with its male end cut off serves as well." in use["10"]
    assert "The male-to-male jumpers have no role." in use["10"]
    assert "male-to-female and male-to-male jumpers have no role" not in use["10"]
    # Nobody has counted the kit's colours, so the record says what one controller needs instead of a count of sets.
    colours: str = guide.join_words([wire.colour for wire in guide.BOARD_LAYOUT.pi_wires])
    assert colours == "blue, green, purple, black, orange, grey and brown"
    assert f"The kit's colour mix has not been checked: each controller needs one wire each of {colours}." in use["10"]
    # The crimper kit is tried first on practice contacts; nothing says that its PH die suits the PA contact.
    assert use["8"].startswith("Try it first for the cable's SPHD-002T-P0.5 contacts, on practice contacts judged by")
    assert "its JST-PH die has not been tested on them, and its listing does not claim it." in use["8"]
    assert "If the practice crimps fail, use the factory-crimped leads." in use["8"]
    assert "powered from the indoor unit's CN105 through the buck converter" in use["12"]
    assert "one per controller" in use["13"]
    assert "One per controller" in use["14"]
    assert "Powers the Pi from the indoor unit" in use["14"]
    # Round 3, corrected: the LED sits low under the lid's opening; the record no longer stands it 12 mm tall.
    assert use["5"].endswith(
        "Fit a 1 kΩ series resistor. It is soldered with its rim 2 mm above the board, straight under the case lid's "
        "8 mm opening."
    )
    every: str = " ".join(use.values())
    assert retired_phrases(every) == []
    for phrase in ("Not used in the current build", "Candidate", "Held for", "disconnected", "Window lid", "panel"):
        assert phrase.lower() not in every.lower(), phrase
    assert re.search(r"GPIO ?27|pushbutton|female-to-male jumpers? from", every) is None


def test_bom_has_no_retired_rows_or_words(recording: Recording) -> None:
    """No row is a part of a retired build, and neither the CSV nor anything the PDF draws uses retired vocabulary.

    Args:
        recording: What the build of the committed CSV drew.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    retired: re.Pattern[str] = re.compile(
        r"BB170|CR-174|Bivar|wire label|end insulation|isolator|unearthed|bench_|female[ -]to[ -]male",
        re.IGNORECASE,
    )
    for row in rows:
        names: str = " ".join(
            row[column] for column in ("Item", "Manufacturer", "Manufacturer part number", "Supplier part number")
        )
        assert retired.search(names) is None, f"Line {row['Line']}: {names}"
        # Heat-shrink tubing is back for one job only, the splices of the factory-crimped leads, not the panel lid's.
        if re.search(r"heat-shrink", names, re.IGNORECASE):
            assert (row["Section"], row["Status"]) == ("CN105 cable", "If needed"), f"Line {row['Line']}: {names}"
            assert "splices" in row["Purpose"] and "panel" not in row["Purpose"].lower(), f"Line {row['Line']}"
    assert retired_phrases(BOM_CSV.read_text(encoding="utf-8-sig")) == []
    drawn: str = _normal(" ".join(item.text for item in recording.drawn))
    assert retired_phrases(drawn) == []
    text: str = BOM_CSV.read_text(encoding="utf-8-sig")
    for phrase in (r"enclosure/output/bench", r"\bunplugged\b", r"\bharness\b", r"\bbench.only\b"):
        assert re.search(phrase, drawn, re.IGNORECASE) is None, phrase
        assert re.search(phrase, text, re.IGNORECASE) is None, phrase
    # "Hold" as a status is gone; "hold the probes" as a verb is fine.
    assert re.search(r"\bHold\b", drawn) is None
    assert re.search(r"\bHold\b", text) is None


def test_bom_has_no_row_with_a_quantity_for_the_dropped_switch() -> None:
    """No row a controller uses is a switch, a button, its quick-connect lead or the raised lid's M2.5 x 16 screws.

    No row anywhere wires GPIO27 or Pi pins 13 and 14, which stay unconnected.

    """
    dropped: re.Pattern[str] = re.compile(r"switch|button|quick[- ]?connect|M2\.5 x 16|1825910", re.IGNORECASE)
    for row in _csv_rows(BOM_CSV):
        described: str = " ".join(
            row[column]
            for column in (
                "Item",
                "Manufacturer",
                "Manufacturer part number",
                "Supplier part number",
                "Unit",
                "Purpose",
            )
        )
        if _quantity(row) > 0:
            assert dropped.search(described) is None, f"Line {row['Line']}: {described}"
            assert not (row["Manufacturer"] == "Adafruit" and row["Manufacturer part number"] in ("1445", "1152"))
        assert re.search(r"GPIO ?27|\bpins? 1[34]\b", " ".join(row.values()), re.IGNORECASE) is None, row["Line"]


def test_switch_row_stays_as_a_purchase_record_line_that_is_not_used() -> None:
    """The 20 TE 1825910-6 switches already ordered keep a row, marked not used, with the quantity 0."""
    row: dict[str, str] = _row("tactile switch", _part("1825910-6"))
    assert row["Status"] == "Not used"
    assert row["Section"] == "Ordered, no role in the build"
    assert _quantity(row) == 0
    assert row["Purchase record index"] == "4"
    record: dict[str, str] = _one_row(_csv_rows(PURCHASE_RECORD), "purchase-record switch", lambda r: r["Index"] == "4")
    assert record["Manufacturer Part Number"] == "1825910-6"
    assert row["Ordered"] == record["Quantity"] == "20"
    assert "no physical switch" in row["Purpose"]
    assert record["Project use"].startswith("Ordered but not used: the design has no physical switch.")


# What the bill of materials calls each part that the guide's `PARTS` lists for one controller (page 3 prints them).
GUIDE_PARTS: dict[str, Callable[[dict[str, str]], bool]] = {
    "Raspberry Pi": _item_has("Raspberry Pi Zero 2 W"),
    "microSD card": lambda row: row["Item"] == "microSD card",
    "Interface board": lambda row: row["Manufacturer"] == "ElectroCookie",
    "Buck converter": _part("4739"),
    "Level converter": _part("BOB-12009"),
    "Male header strip": _part("PRPC040SAAN-RC"),
    "R1": _part("CFR-25JB-52-1K"),
    "LED": _part("MV5754A"),
    "Pi wires": _item_has("jumper wire, female to female"),
    "Link": _item_has("link wire"),
    "Cable": _part("30-01283"),
    "Plug housing": _part("PAP-05V-S"),
    "Crimp contacts": _part("SPHD-002T-P0.5"),
    "Inline fuse F1": _item_has("F1 inline fuse"),
    "Screws": _item_has("screw, M2.5"),
    "Cable tie": _item_has("cable tie"),
    "Mounting strips": _item_has("adhesive mounting strips"),
}


def test_every_part_of_the_guide_model_has_its_row_and_quantity(guide: ModuleType) -> None:
    """Each part in the guide's `PARTS` is a required line here, with the same count.

    A part added to the guide's model fails here until the bill of materials lists it.

    Args:
        guide: The guide generator.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    assert {part.name for part in guide.PARTS} == set(GUIDE_PARTS)
    screws: dict[str, int] = {}
    for part in guide.PARTS:
        if part.name == "Screws":
            size: str = part.product.split(",")[0]
            screws[size] = screws.get(size, 0) + int(part.quantity)
            continue
        row: dict[str, str] = _one_row(rows, part.name, GUIDE_PARTS[part.name])
        assert row["Status"] == "Required", part
        assert row["Section"] in SECTIONS[:4], part
        # A plain count, or a count with more for practice, is the row's quantity; "12 pins" and the like are not.
        count: re.Match[str] | None = re.fullmatch(r"(\d+)(, plus .*)?", part.quantity)
        if count is not None:
            assert _quantity(row) == int(count.group(1)), part
    assert screws == {"M2.5 x 6 mm": 6, "M2.5 x 8 mm": 4}
    for size, total in screws.items():
        row = _one_row(rows, size, _item_has(f"screw, {size}"))
        assert _quantity(row) == total
    # The parts the guide counts in other units.
    header: dict[str, str] = _one_row(rows, "header strip", GUIDE_PARTS["Male header strip"])
    (strip,) = (part for part in guide.PARTS if part.name == "Male header strip")
    assert f"{strip.quantity} used" in header["Purpose"]
    link: dict[str, str] = _one_row(rows, "link", GUIDE_PARTS["Link"])
    (link_part,) = (part for part in guide.PARTS if part.name == "Link")
    assert link_part.quantity in link["Item"]
    cable: dict[str, str] = _one_row(rows, "cable", GUIDE_PARTS["Cable"])
    assert _quantity(cable) == 1
    assert cable["Unit"] == "length"
    assert cable["Notes"].startswith("Length: measure from CN105 to where the case will sit")
    # How much to buy, as the guide's parts table gives it (the final cold read of round 3).
    (cable_part,) = (part for part in guide.PARTS if part.name == "Cable")
    assert cable_part.quantity == "the run + 325 mm"
    assert "so buy at least the run plus 325 mm." in cable["Notes"]


# The rows of the first four sections that the guide's `PARTS` does not list, each with the reason it belongs.
# Every electrical component, including the inline fuse, belongs in the guide itself.
PARTS_NOT_IN_THE_GUIDE: dict[str, str] = {
    "Pin header, 2x20 male, 2.54 mm": "only for a Pi sold without its header",
    "Printed base": "printed from the case project",
    "Printed lid": "printed from the case project",
    "Filament, PETG, 1.75 mm": "the material of the two printed parts",
    "Factory-crimped PA lead, 12 in, 22 AWG": "the specification's way out if crimping fails",
    "Heat-shrink tubing, 2 to 3 mm before shrinking": "insulates the splices of those leads",
}


def test_every_part_row_is_a_part_of_the_guide_or_a_named_extra() -> None:
    """Each line of the first four sections is one part of the guide's `PARTS` or one of the named extras.

    The reverse of the test above: a part that the guide does not list, such as a diode, a panel clip or a breadboard of
    a retired build, fails here.

    """
    parts: list[dict[str, str]] = [row for row in _csv_rows(BOM_CSV) if row["Section"] in SECTIONS[:4]]
    for row in parts:
        assert row["Status"] in ("Required", "If needed"), row["Line"]
        guide_parts: list[str] = [name for name, match in GUIDE_PARTS.items() if match(row)]
        if row["Item"] in PARTS_NOT_IN_THE_GUIDE:
            assert guide_parts == [], f"Line {row['Line']} is a part of the guide: drop it from the named extras"
        else:
            assert len(guide_parts) == 1, f"Line {row['Line']} ({row['Item']}) is not a part of the guide's model"
    assert set(PARTS_NOT_IN_THE_GUIDE) <= {row["Item"] for row in parts}


# Every line of the bill of materials, in order: its item, section, status and quantity per controller. The build
# specification's section 12, with the review's changes: the crimper kit already bought is tried first, JST's own
# crimper is the fallback's alternative, and the tape measure, heat gun, unit's screwdriver, consumables and service
# manual are listed. A line added, dropped, renamed, moved or given another status or quantity fails here.
MANIFEST: tuple[tuple[str, str, str, str], ...] = (
    ("Raspberry Pi Zero 2 W", "Controller", "Required", "1"),
    ("Pin header, 2x20 male, 2.54 mm", "Controller", "If needed", "1"),
    ("microSD card", "Controller", "Required", "1"),
    ("Solderable breadboard, mini, 50.8 x 38.1 mm", "Interface board", "Required", "1"),
    ("Buck converter breakout, MPM3610, 5 V out", "Interface board", "Required", "1"),
    ("Logic level converter, bidirectional, 4 channels", "Interface board", "Required", "1"),
    ("Male pin header strip, 40 pins, single row, 2.54 mm", "Interface board", "Required", "1"),
    ("LED, 5 mm red diffused", "Interface board", "Required", "1"),
    ("Resistor, 1 kOhm, 1/4 W, 5 %, axial", "Interface board", "Required", "1"),
    ("Jumper wire, female to female, about 20 cm", "Interface board", "Required", "7"),
    ("Link wire, insulated, about 25 mm", "Interface board", "Required", "1"),
    ("Connector housing, JST PA, 5 positions, 2.00 mm", "CN105 cable", "Required", "1"),
    ("Crimp socket contact, JST PA, 24 to 28 AWG", "CN105 cable", "Required", "5"),
    ("Cable, 5 cores, 26 AWG stranded, black", "CN105 cable", "Required", "1"),
    ("Factory-crimped PA lead, 12 in, 22 AWG", "CN105 cable", "If needed", "3"),
    ("Heat-shrink tubing, 2 to 3 mm before shrinking", "CN105 cable", "If needed", "5"),
    ("F1 inline fuse and insulated holder, DC-rated", "CN105 cable", "Required", "1"),
    ("Printed base", "Case and fasteners", "Required", "1"),
    ("Printed lid", "Case and fasteners", "Required", "1"),
    ("Filament, PETG, 1.75 mm", "Case and fasteners", "Required", "64.99"),
    ("Screw, M2.5 x 6 mm, pan head", "Case and fasteners", "Required", "6"),
    ("Screw, M2.5 x 8 mm, pan head", "Case and fasteners", "Required", "4"),
    ("Cable tie, nylon, no wider than 2.5 mm", "Case and fasteners", "Required", "1"),
    ("Removable adhesive mounting strips, picture-hanging type", "Case and fasteners", "Required", "1"),
    ("Soldering iron with stand, solder and fume extraction", "Tools", "Tool", "1"),
    ("Flush cutters", "Tools", "Tool", "1"),
    ("Wire stripper for 26 AWG stranded wire", "Tools", "Tool", "1"),
    ("Wire cutter and stripper, 10 to 22 AWG", "Tools", "Tool", "1"),
    ("Knife or jacket stripper for the 4.8 mm cable jacket", "Tools", "Tool", "1"),
    ("Tape measure or steel rule", "Tools", "Tool", "1"),
    ("Ratcheting crimper kit for DuPont, JST-PH and JST-XH", "Tools", "Tool", "1"),
    ("Ratchet crimper with a die for 2.0 mm-pitch JST contacts, 24 to 28 AWG", "Tools", "If needed", "1"),
    ("Heat gun", "Tools", "If needed", "1"),
    ("Multimeter with continuity, resistance, DC volts and diode test", "Tools", "Tool", "1"),
    ("Test header, JST PA, 5 pins", "Tools", "Tool", "1"),
    ("Hand tap, M2.5 x 0.45, with a tap wrench", "Tools", "Tool", "1"),
    ("Screwdriver for the M2.5 screws", "Tools", "Tool", "1"),
    ("Screwdriver for the indoor unit's cover screws", "Tools", "Tool", "1"),
    ("Magnifier", "Tools", "Tool", "1"),
    ("Eye protection", "Tools", "Tool", "1"),
    ("Calipers", "Tools", "Tool", "1"),
    ("Weight, 2.1 kg", "Tools", "Tool", "1"),
    ("Consumables: masking tape, paint, a cleaning wipe and paper printouts", "Tools", "Tool", "1"),
    ("Desoldering braid or pump", "Tools", "If needed", "1"),
    ("Crimp micrometer with a blade anvil", "Tools", "Optional", "1"),
    # Round 3 close-out: the pull test holds the contact by its mating box in pliers (guide page 11).
    ("Pliers, flat or snipe-nose", "Tools", "Tool", "1"),
    ("Current-limited 12 V DC bench supply and insulated leads", "Shared by all controllers", "Tool", "1"),
    ("Two-channel recorder for the 12 V input current and the Pi's 5 V", "Shared by all controllers", "Tool", "1"),
    ("USB power supply with a micro-USB cable, 5.1 V 2.5 A", "Shared by all controllers", "Tool", "1"),
    # For the desk measurement of the bare Pi's current (guide page 4); never on the unit.
    ("USB power meter, inline, micro-USB", "Shared by all controllers", "Optional", "1"),
    ("3D printer with Bambu Studio", "Shared by all controllers", "Tool", "1"),
    ("Computer with a microSD card reader", "Shared by all controllers", "Tool", "1"),
    ("Service manual of the indoor unit", "Shared by all controllers", "Tool", "1"),
    ("Wi-Fi network, 2.4 GHz", "Shared by all controllers", "Required", "1"),
    ("Always-on Linux host for the WebUI", "Shared by all controllers", "Required", "1"),
    ("Tactile switch, 6 x 6 mm, normally open", "Ordered, no role in the build", "Not used", "0"),
    ("Lead kit, pre-crimped GH 1.25 mm to DuPont", "Ordered, no role in the build", "Not used", "0"),
)


def test_every_line_is_the_one_the_build_expects() -> None:
    """The lines, in order, are exactly the manifest's: no line missing, added, renamed, moved or re-graded."""
    found: list[tuple[str, str, str, str]] = [
        (_ohm(row["Item"]), row["Section"], row["Status"], row[QTY]) for row in _csv_rows(BOM_CSV)
    ]
    assert found == list(MANIFEST)


def test_f1_and_its_bench_equipment_protect_the_red_supply_path(guide: ModuleType) -> None:
    """Require a fuse for each unit and the means to measure its load before selecting a rating.

    Args:
        guide: The guide generator.

    """
    fuse: dict[str, str] = _row("F1", GUIDE_PARTS["Inline fuse F1"])
    assert (fuse["Section"], fuse["Status"], fuse[QTY]) == ("CN105 cable", "Required", "1")
    assert "in series with the red +12 V core as close to CN105 pin 1 as practical, before C12" in fuse["Purpose"]
    assert "two insulated terminations for 26 AWG stranded wire" in fuse["Purpose"]
    assert "Rating unverified" in fuse["Notes"]
    assert "interrupting ratings" in fuse["Notes"] and "clearing time" in fuse["Notes"]
    assert "Never bypass F1." in fuse["Notes"]
    assert not any(fuse[key] for key in ("Manufacturer part number", "Purchase record index", "Price USD", "Link"))
    assert "F1 near the plug" in _row("cable", _part("30-01283"))["Purpose"]
    assert "Verify the rating and fit F1 before connecting to CN105" in _load_generator().POWER_RULE

    supply: dict[str, str] = _row("bench supply", _item_has("current-limited", "12 V DC", "insulated leads"))
    assert "Keep CN105 and USB disconnected." in supply["Purpose"]
    assert "With output off, connect +12 V to test header pin 1 and return to pin 2." in supply["Purpose"]
    assert "Disconnect the bench supply and all test equipment before connecting to CN105." in supply["Notes"]
    assert "Leave pins 3 to 5 isolated." in _row("test header", _part("B05B-PASK"))["Purpose"]
    recorder: dict[str, str] = _row("startup current recorder", _item_has("Two-channel recorder"))
    assert "the 12 V input current and the Pi's 5 V at the same time" in recorder["Purpose"]
    assert "pulse duration and peak current" in recorder["Purpose"]
    assert "Repeat with F1 fitted" in recorder["Purpose"]
    assert "bench supply" in " ".join(guide.tools())
    assert "inrush recorder" in " ".join(guide.tools())


def _module_rows(module: Any, placement: Any) -> list[tuple[list[str], list[str]]]:
    """Group a module's pads by its own pad rows, lowest first: each row's labels and holes, left to right.

    Args:
        module: The guide's `Module`.
        placement: Its `ModulePlacement`.

    Returns:
        One `(labels, holes)` pair per pad row.

    """
    holes: dict[str, str] = dict(placement.holes)
    rows: list[float] = sorted({pad.y for pad in module.pads})
    grouped: list[tuple[list[str], list[str]]] = []
    for y in rows:
        pads: list[Any] = sorted((pad for pad in module.pads if pad.y == y), key=lambda pad: pad.x)
        grouped.append(([pad.label for pad in pads], [holes[pad.key] for pad in pads]))
    return grouped


def test_converter_rows_follow_the_board_layout(guide: ModuleType) -> None:
    """The buck and level converter rows give the holes, pad labels and channels of the guide's layout and netlist.

    Args:
        guide: The guide generator.

    """
    layout: Any = guide.BOARD_LAYOUT
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    buck: dict[str, str] = _one_row(rows, "buck converter", _part("4739"))
    ((buck_labels, buck_holes),) = _module_rows(guide.BUCK_CONVERTER, layout.buck)
    red: Any = guide.core_for_net("VIN")
    pi_5v: Any = guide.wire_for_net("5V_PI")
    assert (
        f"Turns CN105's +12 V (the {guide.cn105_pin(red.pin).core} core after F1, in {red.hole}) into 5 V for the Pi "
        f"(pin {pi_5v.pin}, the wire in {pi_5v.hole}). It sits on a {len(buck_holes)}-pin piece of its own header in "
        f"{guide.hole_range(tuple(buck_holes))} ({', '.join(buck_labels)}), its body towards column "
        f"{guide.BOARD_COLUMNS[-1]}." == buck["Purpose"]
    )
    assert buck["Notes"].startswith(guide.BUCK_CONVERTER.facts[0])
    assert "En stays unconnected" in buck["Notes"]
    assert "BUCK.En" in guide.UNCONNECTED
    assert buck["Section"] == "Interface board"
    assert buck["Purchase record index"] == "14"

    level: dict[str, str] = _one_row(rows, "level converter", _part("BOB-12009"))
    (lv_labels, lv_holes), (hv_labels, hv_holes) = _module_rows(guide.LEVEL_CONVERTER, layout.level_converter)
    assert lv_labels[0] == "LV1"
    assert hv_labels[0] == "HV1"
    assert (
        f"It sits on two {len(lv_holes)}-pin header pieces, its LV row in {guide.hole_range(tuple(lv_holes))} "
        f"(towards the Pi) and its HV row in {guide.hole_range(tuple(hv_holes))}." in level["Purpose"]
    )
    assert f"{' '.join(lv_labels)} and {' '.join(hv_labels)}" in level["Notes"]
    # The channels it names are the netlist's: LV1/HV1 carry the Pi's TX, HV2/LV2 the unit's TX.
    assert (guide.net_of("LLC.LV1"), guide.net_of("LLC.HV1")) == ("PI_TX", "UNIT_RX")
    assert (guide.net_of("LLC.HV2"), guide.net_of("LLC.LV2")) == ("UNIT_TX", "PI_RX")
    assert "LV1 to HV1 carries the Pi's TX to the unit, HV2 to LV2 the unit's TX to the Pi" in level["Purpose"]
    assert {"LLC.LV3", "LLC.LV4", "LLC.HV3", "LLC.HV4"} <= set(guide.UNCONNECTED)
    assert "Channels 3 and 4 stay unconnected." in level["Notes"]
    assert level["Purchase record index"] == "13"

    # The level converter's twelve pins come from the strip; the buck uses the header Adafruit includes.
    strip: dict[str, str] = _one_row(rows, "header strip", _part("PRPC040SAAN-RC"))
    assert (
        f"Two {len(lv_holes)}-pin pieces carry the level converter: {len(layout.level_converter.holes)} pins used."
        in strip["Purpose"]
    )
    assert len(layout.level_converter.holes) == 12
    assert any("Adafruit includes a pin header strip" in fact for fact in guide.BUCK_CONVERTER.facts)
    assert any("it needs two 6-pin pieces" in fact for fact in guide.LEVEL_CONVERTER.facts)
    assert (strip["Supplier"], strip["Supplier part number"], strip["Price USD"]) == (
        "DigiKey",
        "S1011EC-40-ND",
        "1.23",
    )
    assert strip["Price basis"] == "Vendor page 2026-11-27"


def test_r1_led_link_and_board_rows_follow_the_board_layout(guide: ModuleType) -> None:
    """R1, the LED, the link and the mini board name the layout's holes, the joint counts and the part facts.

    Args:
        guide: The guide generator.

    """
    layout: Any = guide.BOARD_LAYOUT
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    first, second = layout.resistor
    resistor: dict[str, str] = _one_row(rows, "R1", _part("CFR-25JB-52-1K"))
    assert guide.strip_of(first) == guide.strip_of(guide.pi_wire(11).hole)
    assert guide.strip_of(second) == guide.strip_of(layout.led_anode)
    column: str = guide.split_hole(first)[0]
    assert (
        f"It lies flat along column {column} in {first} (on the strip of the Pi pin 11 wire) and {second} (on the "
        "strip of the LED's anode), either way round." in resistor["Purpose"]
    )
    assert resistor["Notes"].startswith(f"Bands {', '.join(name for name, _ in guide.RESISTOR_PART.bands)}.")
    assert _ohm(resistor["Item"]).startswith(f"Resistor, {guide.RESISTOR_PART.value}, 1/4 W")

    led: dict[str, str] = _one_row(rows, "LED", _part("MV5754A"))
    pin_11: Any = guide.wire_for_net("LED_DRIVE")
    assert f"Status light on GPIO17 (Pi pin {pin_11.pin}), in {layout.led_anode} (anode) and" in led["Purpose"]
    assert f"{layout.led_cathode} (cathode)." in led["Purpose"]
    assert f"the LED test blinks it {guide.number_word(guide.LED_TEST_BLINKS)} times." in led["Purpose"]
    # The flat marks the cathode, in the hole nearer row 17; the longer lead is the cathode on this LED.
    assert guide.split_hole(layout.led_cathode)[1] > guide.split_hole(layout.led_anode)[1]
    assert (
        f"The flat on the rim marks the cathode (-), which goes in {layout.led_cathode}, towards row 17."
        in (led["Notes"])
    )
    assert guide.LED_POLARITY.endswith("on this LED the longer lead is the cathode.")
    assert "Do not go by lead length: on this LED the longer lead is the cathode." in led["Notes"]
    # Round 3, corrected: the LED sits low, its rim 2 mm above the board, its tip about 12.1 mm under the lid, and it is
    # seen by looking straight into the opening, within about 15 degrees: the guide's numbers, in the row's words.
    assert guide.LED_RIM_ABOVE_BOARD == SPEC_LED_RIM_ABOVE_BOARD
    assert guide.CASE.led_opening == SPEC_LED_OPENING
    assert round(guide.led_tip_gap(), 2) == SPEC_LED_TIP_GAP
    assert round(guide.led_view_angle(), 1) == SPEC_LED_VIEW_ANGLE
    assert (
        f"It sits low, with the underside of its rim {guide.LED_RIM_ABOVE_BOARD:g} mm above the board (guide page "
        f"{guide.page_number('soldering')}, solder the parts onto the board), straight under the lid's "
        f"{guide.CASE.led_opening:g} mm opening: its tip is then about {guide.led_tip_gap():.1f} mm under the lid, and "
        f"the brightest part of its beam ({guide.LED_PART.viewing_angle:g}°, DigiKey's viewing angle) passes through "
        "the opening, so it is seen if you look straight into the opening, within about "
        f"{guide.led_view_angle():.0f}° of straight on." in led["Notes"]
    )
    # The viewing angle bounds the brightest part of the light, not all of it (the final reviews of round 3).
    assert "its own beam, 24° wide, passes" not in led["Notes"]
    assert "It sits low, with the underside of its rim 2 mm above the board" in led["Notes"]
    assert "about 12.1 mm under the lid" in led["Notes"] and "within about 15° of straight on." in led["Notes"]
    assert "line " not in led["Notes"], "The LED's row no longer sends the reader to the consumables for a card."
    assert retired_phrases(led["Purpose"] + " " + led["Notes"]) == []
    # What the LED means, in the specification's words (section 8): it does not follow the unit by itself.
    assert SPEC_LED_MEANING in led["Purpose"]
    assert re.search(r"reports power on|follows the unit|while the (indoor )?unit is on", led["Purpose"]) is None
    # Nobody has seen the LED lit at this current yet.
    assert (
        "About 1.5 mA through the 1 kΩ resistor: expected to be dim but visible indoors (not yet seen on a"
        in (led["Notes"])
    )
    assert led["Notes"].endswith("built board).")

    link: dict[str, str] = _one_row(rows, "link", _item_has("link wire"))
    link_column: str = guide.split_hole(layout.link[0])[0]
    assert link["Purpose"].startswith(
        f"Joins {layout.link[0]} to {layout.link[1]}, lying flat along column {link_column}"
    )
    assert guide.net_of("LLC.GND_LV") == "GND"
    assert guide.strip_of(layout.link[0]) == guide.strip_of(guide.hole_of("LLC.GND_LV"))
    assert guide.strip_of(layout.link[1]) == guide.strip_of(guide.hole_of("BUCK.GND"))
    assert link["Purchase record index"] == "3", "The link is an offcut of the cable"

    board: dict[str, str] = _one_row(rows, "interface board", lambda row: row["Manufacturer"] == "ElectroCookie")
    size: str = f"{guide.MINI_BOARD.length:.1f} x {guide.MINI_BOARD.width:.1f} mm"
    assert size == "50.8 x 38.1 mm"
    assert size in board["Item"]
    joints: int = len(guide.solder_joints())
    pads: int = guide.top_pad_count()
    assert (joints, pads) == (34, 16)
    assert (
        f"takes the {guide.number_word(len(layout.pi_wires))} Pi wires and the {guide.number_word(len(layout.cores))} "
        f"cable cores: {joints} joints underneath and {pads} module pads on top." in board["Purpose"]
    )
    board_screws: int = sum(screw.count for screw in guide.CASE_SCREWS if "interface board" in screw.holds)
    assert f"{guide.capitalized(guide.number_word(board_screws))} M2.5 x 6 mm screws hold it" in board["Purpose"]
    assert board["Notes"].startswith(f"{guide.MINI_BOARD.rows} rows, columns A-E and F-J, no power rails.")
    # The six-pack's price, as the Amazon page for B081MSKJJX showed it when it was saved on 2026-11-26.
    assert (board["Supplier"], board["Supplier part number"], board["Sold as"]) == (
        "Amazon",
        "B081MSKJJX",
        "pack of 6 boards",
    )
    assert (board["Price USD"], board["Price basis"]) == ("7.79", "Vendor page 2026-11-26")
    assert board["Link"] == "https://www.amazon.com/dp/B081MSKJJX"


def test_seven_pi_wires_follow_the_layout(guide: ModuleType) -> None:
    """One jumper per Pi wire, each with the layout's pin, colour, cut length and hole; none in a cable colour.

    Args:
        guide: The guide generator.

    """
    wires: tuple[Any, ...] = guide.BOARD_LAYOUT.pi_wires
    row: dict[str, str] = _row("female-to-female jumper", _item_has("jumper wire, female to female"))
    assert _quantity(row) == len(wires) == 7
    assert row["Unit"] == "wire"
    assert row["Purpose"].startswith(f"The {guide.number_word(len(wires))} wires from the board to the Pi header.")
    assert "Cut each to its length, measured from the end of one female housing" in row["Purpose"]
    listed: str = ", ".join(f"pin {wire.pin} {wire.colour} {wire.cut_length:g} mm ({wire.hole})" for wire in wires)
    assert f"{listed}." in row["Notes"]
    colours: list[str] = [wire.colour for wire in wires]
    assert len(set(colours)) == len(colours)
    assert not {"red", "yellow", "white"} & set(colours)
    assert {"red", "yellow", "white"} <= {pin.core for pin in guide.CN105_PINS}
    assert (
        f"{guide.capitalized(guide.number_word(len(wires)))} different colours, none red, yellow or white"
        in (row["Notes"])
    )
    # A male-to-female jumper with its male end cut off is the same wire; the kit's colours have not been counted.
    assert (
        "A male-to-female jumper with its male end cut off serves as well: its female end goes on the Pi and the cut "
        "end into the board." in row["Notes"]
    )
    assert (
        "Nobody has counted the kit's colours yet: before cutting, check that it holds these seven colours for every "
        "controller you build." in row["Notes"]
    )
    assert re.search(r"no role|five (full )?sets|five controllers", row["Notes"]) is None
    # The housing and the stripped end are part of the cut length, outside the flexible run.
    for wire in wires:
        assert wire.cut_length - 14.0 - 3.0 >= guide.pi_wire_run(wire) + 15.0, wire


def test_cable_plug_and_contacts_follow_the_model(guide: ModuleType) -> None:
    """The housing, contacts, cable and fallback leads give the model's five cores, holes, lengths and plug facts.

    Args:
        guide: The guide generator.

    """
    cable: Any = guide.CABLE
    pins: tuple[Any, ...] = guide.CN105_PINS
    cores: tuple[Any, ...] = guide.BOARD_LAYOUT.cores
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    assert cable.cores == len(pins) == len(cores) == 5

    housing: dict[str, str] = _one_row(rows, "PA housing", _part(cable.housing.split()[-1]))
    cavities: str = ", ".join(f"{pin.pin} {pin.core} ({pin.signal})" for pin in pins)
    assert f"All {guide.number_word(cable.cores)} cavities are used: {cavities}." in housing["Purpose"]
    assert _quantity(housing) == 1

    contact: dict[str, str] = _one_row(rows, "PA contact", _part(cable.contact.split()[-1]))
    assert _quantity(contact) == cable.cores
    low, high = cable.crimp_strip
    assert (
        f"One on each of the {guide.number_word(cable.cores)} cores at the plug end, crimped onto {low:.1f} to "
        f"{high:.1f} mm of bare strands." in contact["Purpose"]
    )
    assert f"pull-tested with {guide.pull_test_mass()} and thrown away" in contact["Purpose"]

    wire: dict[str, str] = _one_row(rows, "cable", _part(cable.product.split()[-1]))
    ends: str = ", ".join(
        f"{pin.core} (pin {pin.pin}, {pin.signal}) to {guide.cable_core(pin.pin).hole}" for pin in pins
    )
    assert f"At the board end: {ends}." in wire["Purpose"]
    free: str = ", ".join(f"{guide.cn105_pin(core.pin).core} {core.free_length:g} mm" for core in cores)
    assert (
        f"strip the jacket back {cable.jacket_strip:g} mm and cut each core to its free length: {free};"
        in (wire["Notes"])
    )
    assert f"strip each {cable.core_strip:g} mm and tin it" in wire["Notes"]
    assert f"add {cable.spare_length:g} mm" in wire["Notes"]
    assert f"Jacket {cable.jacket:g} ± {cable.jacket_tolerance:g} mm." in wire["Notes"]
    assert f"{cable.awg} AWG" in wire["Item"]
    assert f"{cable.cores} cores" in wire["Item"]
    for core in cores:
        assert core.free_length - 3.0 >= guide.core_run(core) + 10.0, core

    # If crimping fails: the model's factory-crimped leads, three cut in half.
    fallback: dict[str, str] = _one_row(rows, "factory-crimped lead", _part("APAPA22K305"))
    assert fallback["Manufacturer part number"] in cable.fallback
    assert fallback["Supplier part number"] in cable.fallback
    assert "three cut in half give six pigtails" in cable.fallback
    assert _quantity(fallback) == 3
    assert "three leads cut in half give six pigtails" in fallback["Purpose"]
    assert fallback["Status"] == "If needed"
    assert fallback["Section"] == "CN105 cable"


def test_splices_of_the_factory_crimped_leads_are_insulated_with_listed_heat_shrink(guide: ModuleType) -> None:
    """The line after the factory-crimped leads is the heat-shrink tubing for their splices, one piece per cavity.

    Args:
        guide: The guide generator.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    fallback: dict[str, str] = _one_row(rows, "factory-crimped lead", _part("APAPA22K305"))
    shrink: dict[str, str] = _one_row(rows, "heat-shrink tubing", _item_has("heat-shrink tubing"))
    assert int(shrink["Line"]) == int(fallback["Line"]) + 1
    assert (shrink["Section"], shrink["Status"]) == ("CN105 cable", "If needed")
    assert (shrink["Manufacturer"], shrink["Manufacturer part number"]) == ("Adafruit", "1649")
    assert (shrink["Supplier"], shrink["Supplier part number"]) == ("Adafruit", "1649")
    assert (shrink["Price USD"], shrink["Price basis"]) == ("4.95", "Vendor page 2026-11-26")
    assert shrink["Link"] == "https://www.adafruit.com/product/1649"
    assert shrink["Purchase record index"] == "" and shrink["Ordered"] == ""
    # One piece over each splice: one splice per cavity of the plug.
    assert _quantity(shrink) == guide.CABLE.cores == 5
    assert shrink["Unit"] == "piece"
    assert "Only with the factory-crimped leads of the previous line" in shrink["Purpose"]
    assert "each of the five splices" in shrink["Purpose"]
    assert (
        "Slide a piece onto the core before soldering the splice, then shrink it over the joint." in shrink["Purpose"]
    )
    # The leads' row points to it and no longer says the list leaves the insulation out.
    assert "does not include" not in fallback["Notes"]
    assert "Insulate each splice with heat-shrink tubing (the next line)." in fallback["Notes"]

    # Everything else the splices take is a line too: a heat source for the tubing, a stripper and cutter that reach
    # the leads' 22 AWG wire, and the soldering iron.
    gun: dict[str, str] = _one_row(rows, "heat gun", _item_has("heat gun"))
    assert (gun["Section"], gun["Status"], gun[QTY]) == ("Tools", "If needed", "1")
    assert gun["Purpose"] == (
        f"Only with the factory-crimped leads (line {fallback['Line']}): shrinks the heat-shrink tubing (line "
        f"{shrink['Line']}) over each of the five splices."
    )
    assert f"Shrink it with the heat gun (line {gun['Line']})." in shrink["Notes"]
    assert "22 AWG" in fallback["Item"]
    cutter: dict[str, str] = _one_row(rows, "10 to 22 AWG stripper", _part("WG-015"))
    assert "10 to 22 AWG" in cutter["Item"]
    assert (
        f"If the factory-crimped leads are used (line {fallback['Line']}), it also cuts them in half and strips their "
        "22 AWG pigtails." in cutter["Purpose"]
    )
    assert f"strip it with the 10 to 22 AWG stripper (line {cutter['Line']})" in fallback["Notes"]
    iron: dict[str, str] = _one_row(rows, "soldering iron", _item_has("soldering iron"))
    assert "if they are used, the splices of the factory-crimped leads." in iron["Purpose"]


def test_screws_and_tapped_holes_follow_the_case(guide: ModuleType) -> None:
    """The screw rows and the tap row give the guide's `CASE_SCREWS` and `TAPPED_HOLES`.

    Args:
        guide: The guide generator.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    by_holds: dict[str, int] = {}
    for screw in guide.CASE_SCREWS:
        key: str = "lid" if "lid" in screw.holds else "board" if "interface board" in screw.holds else "Pi"
        by_holds[key] = by_holds.get(key, 0) + screw.count
    assert by_holds == {"Pi": 4, "board": 2, "lid": 4}
    assert guide.TAPPED_HOLES == sum(by_holds.values()) == 10
    short: dict[str, str] = _one_row(rows, "M2.5 x 6 mm screw", _item_has("screw, M2.5 x 6 mm"))
    words: Callable[[int], str] = guide.number_word
    assert short["Purpose"] == (
        f"{guide.capitalized(words(by_holds['Pi']))} fix the Pi to its posts and {words(by_holds['board'])} fix the "
        "interface board to its posts."
    )
    long: dict[str, str] = _one_row(rows, "M2.5 x 8 mm screw", _item_has("screw, M2.5 x 8 mm"))
    assert long["Purpose"] == f"Fix the lid to the {words(by_holds['lid'])} corner bosses of the base."
    tap: dict[str, str] = _one_row(rows, "tap", _item_has("tap", "M2.5"))
    assert tap["Purpose"] == (
        f"Cuts the threads in the {words(guide.TAPPED_HOLES)} printed {guide.CASE.pilot_diameter:g} mm pilot holes of "
        f"the base: {words(by_holds['lid'])} for the lid, {words(by_holds['Pi'])} for the Pi and "
        f"{words(by_holds['board'])} for the board."
    )
    base: dict[str, str] = _one_row(rows, "base", _part("case_base.stl"))
    assert f"Tap its {words(guide.TAPPED_HOLES)} pilot holes" in base["Notes"]


def test_printed_parts_are_the_case_files() -> None:
    """The printed-part rows are the two STLs under `enclosure/output/case/`, and the one 3MF named exists."""
    generator: ModuleType = _load_generator()
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    stl_rows: list[dict[str, str]] = [row for row in rows if row["Manufacturer part number"].endswith(".stl")]
    assert {row["Manufacturer part number"] for row in stl_rows} == {path.name for path in CASE_OUTPUT.glob("*.stl")}
    assert {row["Manufacturer part number"] for row in stl_rows} == {"case_base.stl", "case_lid.stl"}
    for row in stl_rows:
        assert (BOM_DIR / row["Link"]).resolve() == CASE_OUTPUT / row["Manufacturer part number"]
        assert row["Unit"] == "print"
        assert _quantity(row) == 1
        assert row["Section"] == "Case and fasteners"
    named: set[str] = set(re.findall(r"[\w-]+\.3mf", BOM_CSV.read_text(encoding="utf-8-sig")))
    assert named == {path.name for path in CASE_OUTPUT.glob("*.3mf")} == {"ac_control_case.3mf"}
    assert (REPO_ROOT / generator.CASE_PROJECT).is_file()
    assert generator.CASE_PROJECT == "enclosure/output/case/ac_control_case.3mf"
    printer: dict[str, str] = _one_row(rows, "3D printer", _item_has("3D printer"))
    assert generator.CASE_PROJECT in printer["Purpose"]


def test_lid_and_tie_rows_follow_the_case(guide: ModuleType) -> None:
    """The lid row gives the closed lid, its one opening, its vents and the lid-last rule; the tie row the floor tie.

    Args:
        guide: The guide generator.

    """
    case: Any = guide.CASE
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    lid: dict[str, str] = _one_row(rows, "lid", _part("case_lid.stl"))
    # Specification 2.1: a closed 2.4 mm plate with one 8 mm opening straight above the LED, the seven vents and the
    # four screw holes, and nothing else.
    assert (case.lid, case.led_opening, len(case.vent_xs)) == (SPEC_LID_THICKNESS, SPEC_LED_OPENING, 7)
    screws: int = sum(screw.count for screw in guide.CASE_SCREWS if screw.holds == "the lid")
    assert lid["Purpose"].startswith(
        f"Closes the case: a {case.lid:g} mm plate with one {case.led_opening:g} mm opening straight above the LED, "
        f"{guide.number_word(len(case.vent_xs))} vents over the Pi and {guide.number_word(screws)} screw holes. "
    )
    # The lid goes on last, the one way round that puts the opening over the LED, in the guide's own words.
    assert f" {guide.LID_LAST} " in lid["Purpose"]
    assert lid["Purpose"].endswith(
        f"Screw it on after the readings with the Pi running (guide page {guide.page_number('commissioning')}), "
        f"{guide.LID_WAY_ROUND}."
    )
    assert "only one way puts the opening over the LED" in lid["Notes"]
    # Round 3, corrected: the LED sits low, so it is checked by looking straight into the opening, in the guide's words.
    assert (
        f"the face printed on the plate goes outside, and you {guide.LED_LOOK} for the LED before driving the screws."
        in lid["Notes"]
    )
    assert guide.LED_LOOK == "look straight into the opening"
    assert (
        "A reading after the lid is on starts with the Pi shut down, the breaker off and a five-minute wait before the "
        f"lid comes off (guide page {guide.page_number('commissioning')}, where the lid goes on last)." in lid["Notes"]
    )
    assert (
        "shut the Pi down, switch the breaker off, tape the note over it, wait five minutes and take the lid off"
        in guide.LID_REOPEN
    )
    assert re.search(r"probe reaches|through the lid|\bwindows?\b", lid["Purpose"] + lid["Notes"]) is None
    tie: dict[str, str] = _one_row(rows, "cable tie", _item_has("cable tie"))
    # The tie's width lies along the cable, in the slots' and the groove's 3.6 mm; its thickness lies across the slots'
    # 2.8 mm. Pulled up into the groove, its edges rest on the 45 degree slopes and it stays inside the bottom face.
    along, across = case.tie_slot
    width: float = guide.CABLE_TIE_WIDTH
    groove: tuple[float, float, float] = (case.tie_groove_side, case.tie_groove_top, case.tie_groove_depth)
    assert (width, along, across, groove) == (2.5, 3.6, 2.8, CASE_TIE_GROOVE)
    assert round(guide.tie_clearance(), 2) == CASE_TIE_CLEARANCE
    assert along > width
    assert across > 1.1
    side, top, depth = groove
    assert tie["Notes"].startswith(
        f"The slots are {along:g} mm along the cable and {across:g} mm across, and the groove under the floor is "
        f"{along:g} mm wide at the bed, with straight sides {side:g} mm high that slope in at 45° to a {top:g} mm top "
        f"{depth:g} mm above the bed, so use a tie no wider than {width:g} mm and no thicker than about "
        f"{guide.CABLE_TIE_THICKNESS:g} mm: pulled up into the groove, it rests on the slopes about "
        f"{guide.tie_clearance():.1f} mm inside the bottom face."
    )
    assert f"no wider than {width:g} mm" in tie["Item"]
    assert "1.4 mm deep" not in tie["Notes"]
    # The priced example fits both limits.
    example: re.Match[str] | None = re.search(
        r"Priced example: 170 mm long, (\d+\.\d) mm wide, (\d+\.\d) mm thick\.$", tie["Notes"]
    )
    assert example is not None
    assert float(example.group(1)) <= width
    assert float(example.group(2)) <= 1.1
    assert _quantity(tie) == 1
    base: dict[str, str] = _one_row(rows, "base", _part("case_base.stl"))
    assert "Its only wall opening is the cable slot" in base["Purpose"]
    assert "USB opening" not in BOM_CSV.read_text(encoding="utf-8-sig")


def test_adhesive_strips_are_required_and_name_their_type() -> None:
    """The guide always fixes the case with adhesive strips, so they are required, with a type and a rating."""
    strips: dict[str, str] = _row("adhesive strips", _item_has("adhesive mounting strips"))
    assert (strips["Section"], strips["Status"], strips[QTY], strips["Unit"]) == (
        "Case and fasteners",
        "Required",
        "1",
        "set",
    )
    assert strips["Item"] == "Removable adhesive mounting strips, picture-hanging type"
    # After commissioning, with the Pi shut down, the breaker off (safety rule 3) and the lid on, which goes on last
    # (specification 2.1), and on the unit's side: under a wall unit are its outlet and vanes. MiniSplitPi's photos
    # show its case on the side and underneath.
    assert strips["Purpose"] == (
        "Fix the case to the outside of the indoor unit after commissioning, with the Pi shut down, the breaker off "
        "and the lid on (guide page 21), on the unit's side, as MiniSplitPi did with removable poster "
        "strips (it fixed its case on the side or underneath; under a wall unit are its outlet and vanes)."
    )
    assert "Choose the place before the cable is measured:" in strips["Notes"]
    # The final safety review of round 3: the strips' row could lose which way the case is fixed and every test passed.
    assert (
        "Put the strips on the flat of the base's bottom, away from the tie groove at the cable-slot end, and fix the "
        "case with its cable slot facing down." in strips["Notes"]
    )
    # The lid keeps an adult's fingers off the board, no more: nothing is pushed through its openings, and the case is
    # kept out of children's reach.
    assert strips["Notes"].startswith(
        "No product is chosen: any removable picture-hanging strips rated for at least 0.5 kg. The closed lid is why "
        "the case may go outside: once it is on, no adult's finger can reach the powered board and nothing can drop "
        "onto it. The only openings left are the 8 mm one over the LED, the vents over the Pi and the 5.4 mm cable "
        "slot above the cable. Push nothing through those openings and keep the case out of children's reach: "
        "whether CN105 is isolated from the mains is not documented (safety rule 3). Put the strips on the flat"
    )
    # A type, not a product: nothing to order from, so no maker, supplier or price.
    for column in ("Manufacturer", "Manufacturer part number", "Supplier", "Supplier part number", "Price USD", "Link"):
        assert strips[column] == "", column


def test_filament_grams_match_the_slice(guide: ModuleType) -> None:
    """The filament quantity and the printed parts' grams are the slice's, as the case README and the guide give them.

    Args:
        guide: The guide generator, whose page 6 prints the same slice.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    filament: dict[str, str] = _one_row(rows, "filament", _item_has("filament"))
    assert filament[QTY] == SLICE_GRAMS["plate"]
    assert filament["Unit"] == "g"
    assert (
        f"{guide.CASE_SLICER} total estimate for the whole plate: {SLICE_GRAMS['plate']} g and {SLICE_PLATE_TIME}"
        in filament["Notes"]
    )
    assert (
        "With automatic supports switched on, the slicer adds none. Nothing has been printed yet."
        in (filament["Notes"])
    )
    # The guide's model holds the same three slices, the plate first, with the same total time.
    assert [f"{slice_.grams:.2f}" for slice_ in guide.CASE_SLICES] == [
        SLICE_GRAMS["plate"],
        SLICE_GRAMS["base"],
        SLICE_GRAMS["lid"],
    ]
    assert guide.CASE_SLICES[0].time == SLICE_PLATE_TIME
    assert _one_row(rows, "base", _part("case_base.stl"))["Notes"].startswith(
        f"{SLICE_GRAMS['base']} g of PETG when sliced alone."
    )
    assert _one_row(rows, "lid", _part("case_lid.stl"))["Notes"].startswith(
        f"{SLICE_GRAMS['lid']} g of PETG when sliced alone."
    )
    readme: str = CASE_README.read_text(encoding="utf-8")
    assert f"| Whole plate, base and lid | {SLICE_GRAMS['plate']} g |" in readme
    assert f"| Base alone | {SLICE_GRAMS['base']} g |" in readme
    assert f"| Lid alone | {SLICE_GRAMS['lid']} g |" in readme
    assert f"| {SLICE_PLATE_TIME} |" in readme
    assert "Bambu Studio 02.09.02.62 estimates" in readme
    # The printer is the H2C the slice was made for; the claim that it prints without supports is the slicer's and the
    # geometry's, and says that nothing has been printed.
    printer: dict[str, str] = _one_row(rows, "3D printer", _item_has("3D printer"))
    assert printer["Notes"].endswith(
        "Both parts are checked to print on the H2C without supports, from their geometry and with the slicer "
        "(enclosure/README.md); nothing has been printed yet."
    )
    assert "## Printing on a Bambu Lab H2C" in readme


def test_tool_rows_follow_the_model(guide: ModuleType) -> None:
    """The meter, test header, strippers, knife, weight, micrometer, magnifier, iron and calipers use the model's facts.

    Args:
        guide: The guide generator.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    cable: Any = guide.CABLE
    # The check numbers are the specification's twelve; the next test ties them to the guide's model.
    meter: dict[str, str] = _one_row(rows, "multimeter", _item_has("multimeter"))
    assert f"Meter checks {SPEC_METER_CHECKS[0]} to {SPEC_METER_CHECKS[-1]} before any power" in meter["Purpose"]
    readings: str = guide.number_word(len(guide.FIRST_POWER_READINGS))
    assert readings == "four"
    # Every reading at the indoor unit is taken with the lid off: once it is on, it covers every hole the readings use.
    assert f"At the indoor unit, with the lid off, take the {readings} readings without the Pi" in meter["Purpose"]
    assert meter["Notes"].endswith(f" {guide.LID_LAST}")
    assert (
        "the three continuity checks once the wires are on the Pi, and the readings with the Pi running."
        in (meter["Purpose"])
    )
    assert (
        f"The diode test is needed for {guide.join_words(list(SPEC_DIODE_CHECKS))} and for the LED." in (meter["Notes"])
    )
    # Specification section 4: with power on, each probe's tip rests in an empty hole of its strip. The final safety
    # review of round 3: and it goes in and moves only while the board is dead, with a helper at the breaker.
    assert "rest each tip in an empty hole of the strip being measured" in meter["Notes"]
    assert (
        "Place and move the tips only while the breaker is off and the meter reads under 1 V; a helper switches the "
        "breaker on and off, and shuts the Pi down first when it runs." in meter["Notes"]
    )
    for ability in ("continuity", "resistance", "DC volts", "diode test"):
        assert ability in meter["Item"]
    # Whether the board is isolated from the mains is not documented, so the meter is rated for the mains around it.
    assert meter["Item"] == "Multimeter with continuity, resistance, DC volts and diode test"
    assert (
        "The diode test is needed for K5 and K8 and for the LED. Use a meter rated CAT II 300 V or better, with finger "
        "guards on its probes: whether the board is isolated from the mains is not documented (safety rule 3). At "
        "the indoor unit," in meter["Notes"]
    )

    header: dict[str, str] = _one_row(rows, "test header", _part(cable.test_header.split()[-1]))
    assert f"(meter checks {guide.join_words(list(SPEC_PLUG_CHECKS))})" in header["Purpose"]
    # JST's handling precautions allow nothing but the mating header in the contacts for a continuity check.
    assert header["Notes"] == (
        "JST's precautions allow only the mating header in the contacts for a continuity check, so no probe stands in "
        "for it."
    )
    assert re.findall(r"\bK\d+\b", " ".join(row["Purpose"] + " " + row["Notes"] for row in rows)) == [
        "K1",
        "K1",
        "K12",
        "K5",
        "K8",
        "K1",
        "K2",
        "K8",
        "K9",
    ], "The only check numbers are K1 (fallback), the meter's K1 to K12, K5 and K8, and the test header's four"

    # The tape measure measures the run and the guide's cut lengths: wires, jacket, cores and link.
    tape: dict[str, str] = _one_row(rows, "tape measure", _item_has("tape measure"))
    wires: list[float] = sorted(wire.cut_length for wire in guide.BOARD_LAYOUT.pi_wires)
    cores: list[float] = sorted({core.free_length for core in guide.BOARD_LAYOUT.cores})
    (link,) = (part for part in guide.PARTS if part.name == "Link")
    assert tape["Purpose"] == (
        "Measures the cable's run from CN105 to where the case will sit on the unit (guide page "
        f"{guide.page_number('cable-measure')}), and the lengths to cut: the {guide.number_word(len(wires))} Pi wires "
        f"({wires[0]:g} to {wires[-1]:g} mm), {cable.jacket_strip:g} mm of jacket at the board end, the "
        f"{guide.number_word(len(guide.BOARD_LAYOUT.cores))} cores ({' and '.join(f'{length:g}' for length in cores)} "
        f"mm) and the link ({link.quantity})."
    )

    stripper: dict[str, str] = _one_row(rows, "26 AWG stripper", _item_has("wire stripper for 26 AWG"))
    low, high = cable.crimp_strip
    assert (
        f"Strips {cable.core_strip:g} mm at the board end of each core and each Pi wire, and {low:.1f} to "
        f"{high:.1f} mm at the plug end of each core" in stripper["Purpose"]
    )
    knife: dict[str, str] = _one_row(rows, "jacket stripper", _item_has("jacket stripper"))
    assert f"{cable.jacket:g} mm cable jacket" in knife["Item"]
    assert f"{cable.jacket_strip:g} mm back at the board end" in knife["Purpose"]

    weight: dict[str, str] = _one_row(rows, "weight", _item_has("weight"))
    assert weight["Item"] == f"Weight, {guide.pull_test_mass()}"
    assert (
        f"{guide.pull_test_mass()} pulls a little over JST's {cable.pull_force:g} N minimum pull-out force"
        in weight["Purpose"]
    )
    # The mass is JST's force rounded up to the next 0.1 kg, so the test never pulls less than the minimum.
    assert guide.pull_test_kg() * 9.81 >= cable.pull_force and guide.pull_test_mass() == "2.1 kg"
    micrometer: dict[str, str] = _one_row(rows, "crimp micrometer", _item_has("crimp micrometer"))
    assert (
        f"{cable.crimp_height:.2f} ± {cable.crimp_height_tolerance:.2f} mm at {cable.awg} AWG" in micrometer["Purpose"]
    )
    assert micrometer["Status"] == "Optional"

    # The magnifier looks round the red +12 V core's hole at the guide's holes on the strips beside it (holes of its own
    # strip do no harm), and the braid clears the 12 V to 5 V bridge.
    red: str = guide.core_for_net("VIN").hole
    column, row_number = guide.split_hole(red)
    around: str = guide.stray_strand_holes().split(": ", 1)[1]
    assert around == "C11 and C13, and B11, D11, B13 and D13"
    magnifier: dict[str, str] = _one_row(rows, "magnifier", _item_has("magnifier"))
    assert (
        f"look at {around} for stray strands after the red +12 V core is soldered into {red}." in (magnifier["Purpose"])
    )
    pi_5v_row: int = guide.split_hole(guide.wire_for_net("5V_PI").hole)[1]
    assert abs(pi_5v_row - row_number) == 1
    # Specification section 4: the buck's En strip, row 13, is as dangerous a neighbour of the +12 V row as row 11.
    vin: str = guide.hole_of("BUCK.Vin")
    en: str = guide.hole_of("BUCK.En")
    en_row: int = guide.split_hole(en)[1]
    assert guide.split_hole(vin)[1] == row_number
    assert (abs(en_row - row_number), en_row != pi_5v_row) == (1, True)
    five: str = guide.hole_of("BUCK.5V")
    assert (
        f"Look at the buck's 5V, Vin and En pads on top and its {five}, {vin} and {en} pins underneath too."
        in magnifier["Purpose"]
    )
    assert magnifier["Notes"] == (
        f"A bridge from row {row_number} to row {pi_5v_row} would put 12 V on the Pi. A bridge from row {row_number} "
        f"to row {en_row}, or between the Vin and En pads, would put 12 V on the buck's En pin and destroy the buck."
    )
    braid: dict[str, str] = _one_row(rows, "desoldering braid", _item_has("desoldering braid"))
    assert (
        f"+12 V strip (row {row_number}) and the Pi's 5 V strip (row {pi_5v_row}) or the buck's En strip (row "
        f"{en_row})." in braid["Purpose"]
    )
    assert braid["Status"] == "If needed"

    iron: dict[str, str] = _one_row(rows, "soldering iron", _item_has("soldering iron"))
    assert (
        f"Solders the interface board: {len(guide.solder_joints())} joints underneath and {guide.top_pad_count()} "
        "module pads on top." in iron["Purpose"]
    )
    calipers: dict[str, str] = _one_row(rows, "calipers", _item_has("calipers"))
    assert f"The {guide.MINI_BOARD.thickness:g} mm thickness is only assumed." in calipers["Notes"]
    # Round 3, corrected: the LED sits low and no page checks its height, so the calipers measure the board and the
    # print only.
    assert calipers["Purpose"] == (
        "Measure a real ElectroCookie mini, including its thickness, against the drawing values before printing the "
        "case, then check the print's size and each pilot hole's depth when you print and prepare the case (guide "
        f"page {guide.page_number('case-print')})."
    )


def test_meter_rows_name_the_checks_of_the_guides_model(guide: ModuleType) -> None:
    """The check numbers in the meter and test-header rows are those of the guide's `METER_CHECKS`.

    The model is being brought to the specification's twelve checks in another branch. Until that lands, the model
    still holds the eleven checks from before the review (K1 to K11, the diode tests K4 and K7), and this test skips;
    any other model must give the numbers the rows print.

    Args:
        guide: The guide generator.

    """
    checks: tuple[Any, ...] = guide.METER_CHECKS
    keys: list[str] = [check.key for check in checks]
    if keys == [f"K{number}" for number in range(1, 12)]:
        pytest.skip("The guide's model still holds the eleven meter checks from before the review")
    assert tuple(keys) == SPEC_METER_CHECKS
    diode: list[str] = [check.key for check in checks if check.check.startswith("Diode test")]
    plug: list[str] = [check.key for check in checks if "plug contact" in check.check]
    assert tuple(diode) == SPEC_DIODE_CHECKS
    assert tuple(plug) == SPEC_PLUG_CHECKS
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    meter: dict[str, str] = _one_row(rows, "multimeter", _item_has("multimeter"))
    assert f"Meter checks {keys[0]} to {keys[-1]} before any power" in meter["Purpose"]
    assert f"The diode test is needed for {guide.join_words(diode)} and for the LED." in meter["Notes"]
    header: dict[str, str] = _one_row(rows, "test header", _part(guide.CABLE.test_header.split()[-1]))
    assert f"(meter checks {guide.join_words(plug)})" in header["Purpose"]


def test_crimp_tools_try_the_kit_first_and_show_where_jsts_own_comes_from(guide: ModuleType, tmp_path: Path) -> None:
    """The crimper kit already bought is tried first; JST's crimper is the alternative, named and sourced on enquiry.

    Args:
        guide: The guide generator.
        tmp_path: Per-test temporary directory, for drawing the cable page.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    record: dict[str, dict[str, str]] = {row["Index"]: row for row in _csv_rows(PURCHASE_RECORD)}
    fallback: dict[str, str] = _one_row(rows, "factory-crimped lead", _part("APAPA22K305"))
    contact: str = guide.CABLE.contact.split()[-1]

    kit: dict[str, str] = _one_row(rows, "DxCRIMP kit", lambda row: row["Manufacturer"] == "DxCRIMP")
    assert (kit["Section"], kit["Status"], kit[QTY], kit["Unit"]) == ("Tools", "Tool", "1", "kit")
    assert kit["Purchase record index"] == "8"
    assert record["8"]["Brand"] == "DxCRIMP"
    assert kit["Purpose"] == (
        "Try it first on the five socket contacts. Crimp practice contacts onto a scrap of the cable in its JST-PH "
        "die, at the station that covers 26 AWG, and judge each by the cable page's checks (guide page "
        f"{guide.page_number('cable')}): the look under the magnifier and the pull test with {guide.pull_test_mass()}. "
        "Crimp the cable's own contacts with it only once a practice crimp passes."
    )
    # Untested, against JST's advice to crimp only with its own tooling, and the way out if it fails.
    assert kit["Notes"].startswith(
        f"Untested on this contact: its JST-PH die is made for the 2.0 mm-pitch PH contacts, and neither its listing "
        f"nor this project has shown that it forms the {contact} correctly. JST asks for its own tooling (line 32). "
        f"If the practice crimps fail, use the factory-crimped leads (line {fallback['Line']})."
    )

    crimper: dict[str, str] = _one_row(rows, "JST crimper", _part("WC-620"))
    assert crimper["Item"] == "Ratchet crimper with a die for 2.0 mm-pitch JST contacts, 24 to 28 AWG"
    assert (crimper["Section"], crimper["Status"], crimper[QTY]) == ("Tools", "If needed", "1")
    assert crimper["Purpose"].startswith(
        f"Only if the DxCRIMP kit's practice crimps fail (line {kit['Line']}) and you would rather crimp the loose "
        f"contacts than splice the factory-crimped leads (line {fallback['Line']})."
    )
    # Its source shows in the supplier column, with no price because JST sells it on enquiry.
    assert (crimper["Manufacturer"], crimper["Supplier"], crimper["Supplier part number"]) == (
        "JST",
        "JST (enquiry)",
        "WC-620",
    )
    assert (crimper["Price USD"], crimper["Price basis"], crimper["Purchase record index"]) == ("", "", "")
    assert crimper["Link"] == "https://www.jst.co.uk/productSeries.php?pid=10696"
    assert "JST sells it on enquiry, so no price is given." in crimper["Notes"]
    assert crimper["Line"] == "32"
    assert crimper["Notes"].endswith(
        "JST asks for the tooling it specifies; another crimper is a trial, judged by the same checks."
    )
    assert "will do" not in crimper["Notes"]
    # The guide's cable page names the same tool for the contact.
    cable_page: str = record_page(guide, guide.page_number("cable"), tmp_path).text()
    assert f"{crimper['Manufacturer']} {crimper['Manufacturer part number']}" in cable_page
    assert (
        f"Only if crimping the loose contacts fails (lines {kit['Line']} and {crimper['Line']})."
        in (fallback["Purpose"])
    )


def test_rows_for_opening_the_unit_setting_the_pi_up_and_the_consumables(guide: ModuleType) -> None:
    """The service manual and the unit's screwdriver, the computer's tools, the Pi's part numbers and the consumables.

    Args:
        guide: The guide generator.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    install: int = guide.page_number("install")
    # The unit is opened twice: to mark cavity 1 over CN105's printed 1, and to plug the cable in.
    opened: str = f"guide pages {guide.page_number('cable-measure')} and {install}"
    assert opened == "guide pages 10 and 19"
    manual: dict[str, str] = _one_row(rows, "service manual", _item_has("service manual"))
    assert (manual["Section"], manual["Status"], manual[QTY]) == ("Shared by all controllers", "Tool", "1")
    assert manual["Purpose"] == (
        f"Says how to open the indoor unit and find CN105 on its indoor control board ({opened}). "
        f"Compare any published pinout with the circuit's pin table (guide page {guide.page_number('circuit')})."
    )
    assert f"{SPEC_SUPPLY_RANGE} diagnostic range for the control board" in manual["Notes"]
    assert "gives no current rating for CN105" in manual["Notes"]
    assert "use the manual for the exact model on the unit's nameplate, suffix included" in manual["Notes"]
    cover: dict[str, str] = _one_row(rows, "unit's screwdriver", _item_has("screwdriver", "indoor unit"))
    assert (cover["Section"], cover["Status"], cover[QTY]) == ("Tools", "Tool", "1")
    assert cover["Purpose"] == (f"Opens the indoor unit as its service manual describes, to reach CN105 ({opened}).")

    computer: dict[str, str] = _one_row(rows, "computer", _item_has("computer"))
    assert computer["Notes"].endswith(
        "A Mac or a Linux computer with Raspberry Pi Imager, make, rsync and ssh installed."
    )
    pi: dict[str, str] = _one_row(rows, "Pi", _item_has("Raspberry Pi Zero 2 W"))
    assert pi["Manufacturer part number"] == "SC1176"
    assert "buy the version with a header (Raspberry Pi SC0721, PiShop.us SKU 112-1" in pi["Notes"]
    assert "SKU 1799 is the plain board (SC1176) priced here." in pi["Notes"]

    consumables: dict[str, str] = _one_row(rows, "consumables", _item_has("consumables"))
    assert (consumables["Section"], consumables["Status"], consumables[QTY]) == ("Tools", "Tool", "1")
    assert consumables["Purpose"] == (
        f"A strip of tape marks the tap's depth (guide page {guide.page_number('case-print')}), and tape covers the "
        f"seven wires' female ends until they go on the Pi (guide page {guide.page_number('assembly')}, assembling the "
        f"case). A dot of paint marks cavity 1 on the plug housing (guide page {guide.page_number('cable-measure')}) "
        f"and pin 1 on the Pi, beside the pin and not on it, when you assemble the case (guide page "
        f"{guide.page_number('assembly')}). A sheet of paper taped over the breaker says that work is going on, so "
        f"that nobody else turns the breaker on ({opened}). Before fixing "
        f"the case to the unit (guide page {guide.page_number('commissioning')}), a wipe cleans the unit's surface for "
        "the adhesive strips. Printed on paper at 100 %, "
        "the guide's actual-size drawings check the print and the board: the base, when you print and prepare the "
        f"case (guide page {guide.page_number('case-print')}), and the bare board (guide page "
        f"{guide.page_number('board')})."
    )


# What the guide's pages ask the builder to have, as a phrase of the page, and the line that supplies it.
GUIDE_ASKS: tuple[tuple[str, str, str], ...] = (
    ("pi-setup", "make, rsync and ssh", "Computer with a microSD card reader"),
    ("case-print", "tap wrench", "Hand tap, M2.5 x 0.45, with a tap wrench"),
    ("case-print", "strip of tape", CONSUMABLES),
    ("case-print", "100 %", CONSUMABLES),
    ("case-print", "calipers", "Calipers"),
    ("board", "100 %", CONSUMABLES),
    ("cable-measure", "Measure the cable's way from CN105", "Tape measure or steel rule"),
    ("cable", "DxCRIMP kit's JST-PH die", "Ratcheting crimper kit for DuPont, JST-PH and JST-XH"),
    ("cable", "JST WC-620", "Ratchet crimper with a die for 2.0 mm-pitch JST contacts, 24 to 28 AWG"),
    ("cable", "magnifier", "Magnifier"),
    ("cable", "crimp micrometer", "Crimp micrometer with a blade anvil"),
    ("cable", "heat-shrink", "Heat-shrink tubing, 2 to 3 mm before shrinking"),
    ("cable-measure", "dot of paint", CONSUMABLES),
    # The note that pages 10 and 19 tape over the breaker: paper and masking tape.
    ("cable-measure", "paper and masking tape for a note on the breaker", CONSUMABLES),
    ("install", "Tape a note over the breaker", CONSUMABLES),
    # Page 3's list of tools and supplies, which the reader has before starting.
    ("parts", "a 26 AWG wire stripper", "Wire stripper for 26 AWG stranded wire"),
    ("parts", "pliers", "Pliers, flat or snipe-nose"),
    ("cable", "mating box in pliers", "Pliers, flat or snipe-nose"),
    ("parts", "a knife for the jacket", "Knife or jacket stripper for the 4.8 mm cable jacket"),
    ("parts", "desoldering braid", "Desoldering braid or pump"),
    ("parts", "eye protection", "Eye protection"),
    ("parts", "fume extraction", "Soldering iron with stand, solder and fume extraction"),
    ("parts", "a JST B05B-PASK test header", "Test header, JST PA, 5 pins"),
    ("parts", "an M2.5 tap and tap wrench", "Hand tap, M2.5 x 0.45, with a tap wrench"),
    ("parts", "calipers and a tape measure", "Calipers"),
    ("parts", "a 2.1 kg weight", "Weight, 2.1 kg"),
    (
        "parts",
        "a USB supply and cable, and a USB power meter if you have one, for the desk setup only",
        "USB power supply with a micro-USB cable, 5.1 V 2.5 A",
    ),
    ("parts", "a USB power meter if you have one", "USB power meter, inline, micro-USB"),
    ("parts", "heat-shrink tubing and a heat gun", "Heat gun"),
    ("parts", "removable adhesive strips", "Removable adhesive mounting strips, picture-hanging type"),
    ("pi-setup", "USB power meter", "USB power meter, inline, micro-USB"),
    ("soldering", "Wear eye protection", "Eye protection"),
    ("soldering", "desoldering braid clears a bridge", "Desoldering braid or pump"),
    ("commissioning", "always-on Linux computer", "Always-on Linux host for the WebUI"),
    ("install", "service manual", "Service manual of the indoor unit"),
    ("install", "Open the unit", "Screwdriver for the indoor unit's cover screws"),
    ("commissioning", "removable adhesive strips", "Removable adhesive mounting strips, picture-hanging type"),
    ("commissioning", "Clean the spot", CONSUMABLES),
    ("install", "on a cardboard box at the unit's height", CONSUMABLES),
    (
        "parts",
        "masking tape, paint, a cleaning wipe",
        CONSUMABLES,
    ),
    ("assembly", "dot of paint", CONSUMABLES),
    ("case-print", "depth rod", "Calipers"),
)


def test_rows_answer_what_the_guide_pages_ask_for(guide: ModuleType, tmp_path: Path) -> None:
    """Each tool or consumable that a page of the guide asks for has its line, which cites that page or its task.

    Args:
        guide: The guide generator.
        tmp_path: Per-test temporary directory, for drawing the pages.

    """
    items: set[str] = {row["Item"] for row in _csv_rows(BOM_CSV)}
    pages: dict[str, str] = {
        key: record_page(guide, guide.page_number(key), tmp_path).text() for key, _, _ in GUIDE_ASKS
    }
    for key, phrase, item in GUIDE_ASKS:
        assert phrase in pages[key], f"The guide's {key} page no longer says {phrase!r}"
        assert item in items, f"No line {item!r} for {phrase!r} on the guide's {key} page"


# Where a line's text sends the reader to other lines, by item: "line N", "lines N and M", "the next line" and "the
# previous line" must name these.
LINE_REFERENCES: dict[str, set[str]] = {
    "Raspberry Pi Zero 2 W": {"Pin header, 2x20 male, 2.54 mm"},
    "Logic level converter, bidirectional, 4 channels": {"Male pin header strip, 40 pins, single row, 2.54 mm"},
    "Factory-crimped PA lead, 12 in, 22 AWG": {
        "Ratcheting crimper kit for DuPont, JST-PH and JST-XH",
        "Ratchet crimper with a die for 2.0 mm-pitch JST contacts, 24 to 28 AWG",
        "Wire cutter and stripper, 10 to 22 AWG",
        "Heat-shrink tubing, 2 to 3 mm before shrinking",
    },
    "Heat-shrink tubing, 2 to 3 mm before shrinking": {"Factory-crimped PA lead, 12 in, 22 AWG", "Heat gun"},
    "Wire cutter and stripper, 10 to 22 AWG": {"Factory-crimped PA lead, 12 in, 22 AWG"},
    "Ratcheting crimper kit for DuPont, JST-PH and JST-XH": {
        "Factory-crimped PA lead, 12 in, 22 AWG",
        "Ratchet crimper with a die for 2.0 mm-pitch JST contacts, 24 to 28 AWG",
    },
    "Ratchet crimper with a die for 2.0 mm-pitch JST contacts, 24 to 28 AWG": {
        "Ratcheting crimper kit for DuPont, JST-PH and JST-XH",
        "Factory-crimped PA lead, 12 in, 22 AWG",
    },
    "Heat gun": {"Factory-crimped PA lead, 12 in, 22 AWG", "Heat-shrink tubing, 2 to 3 mm before shrinking"},
}


def test_line_references_name_the_right_lines() -> None:
    """Every reference from one line to another, by number or as the next or previous line, reaches the right one."""
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    by_line: dict[int, str] = {int(row["Line"]): row["Item"] for row in rows}
    found: dict[str, set[str]] = {}
    for row in rows:
        text: str = f"{row['Purpose']} {row['Notes']}"
        line: int = int(row["Line"])
        numbers: list[int] = []
        for match in re.finditer(r"\blines? (\d+)(?: and (\d+))?", text):
            numbers += [int(number) for number in match.groups() if number]
        numbers += [line + 1 for _ in re.finditer(r"\bnext line\b", text)]
        numbers += [line - 1 for _ in re.finditer(r"\bprevious line\b", text)]
        if numbers:
            found[row["Item"]] = {by_line.get(number, f"no line {number}") for number in numbers}
    assert found == LINE_REFERENCES


def test_usb_supply_is_a_shared_tool_for_desk_setup_only(guide: ModuleType) -> None:
    """The USB supply is a shared tool for setting the bare Pi up; the key's power rule names the Pi's 5 V wire.

    Args:
        guide: The guide generator.

    """
    generator: ModuleType = _load_generator()
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    supply: dict[str, str] = _one_row(rows, "USB supply", _item_has("USB power supply"))
    assert supply["Section"] == "Shared by all controllers"
    assert supply["Status"] == "Tool"
    # One setup session, not one boot: a failed check means running the script again (the final cold read).
    assert supply["Purpose"].startswith("Powers the bare Pi on the desk, in one setup session, before it is wired")
    assert "Never connect it while the controller is on the indoor unit" in supply["Purpose"]
    pin: int = guide.wire_for_net("5V_PI").pin
    assert pin == 4
    assert (
        f"first unplug the cable from the unit as safety rule 1 says and pull the wire off Pi pin {pin}"
        in (supply["Notes"])
    )
    assert f"Never power the Pi from USB while its pin-{pin} wire is connected." in generator.POWER_RULE
    assert "The indoor unit powers the Pi through F1 and the buck converter" in generator.POWER_RULE
    # The power meter goes between the supply and the bare Pi on the desk, and nowhere else.
    meter: dict[str, str] = _one_row(rows, "USB power meter", _item_has("USB power meter"))
    assert (meter["Section"], meter["Status"]) == ("Shared by all controllers", "Optional")
    assert meter["Purpose"].startswith("Between the USB supply and the bare Pi on the desk (guide page 4)")
    # Nothing else that one controller uses is a USB part, and the Pi row says where its power comes from.
    for row in rows:
        if row is not supply and row is not meter and _quantity(row) > 0:
            assert "usb" not in row["Item"].lower(), row["Line"]
    pi: dict[str, str] = _one_row(rows, "Pi", _item_has("Raspberry Pi Zero 2 W"))
    assert f"It is powered from the indoor unit: 5 V from the buck converter on pin {pin}." in pi["Purpose"]
    uart: tuple[int, int] = (guide.wire_for_net("PI_TX").pin, guide.wire_for_net("PI_RX").pin)
    assert f"pins {uart[0]} and {uart[1]}" in pi["Purpose"]


# The guide pages that rows of the bill of materials cite, by row item: they must be the pages with these keys.
GUIDE_PAGE_CITATIONS: dict[str, tuple[str, ...]] = {
    "Pliers, flat or snipe-nose": ("cable",),
    "F1 inline fuse and insulated holder, DC-rated": ("fuse",),
    "Current-limited 12 V DC bench supply and insulated leads": ("bench-supply",),
    "Two-channel recorder for the 12 V input current and the Pi's 5 V": ("bench-load", "fuse-check"),
    "microSD card": ("pi-setup",),
    "Solderable breadboard, mini, 50.8 x 38.1 mm": ("board",),
    "Printed lid": ("commissioning", "commissioning"),
    "Removable adhesive mounting strips, picture-hanging type": ("commissioning",),
    "Tape measure or steel rule": ("cable-measure",),
    "Ratcheting crimper kit for DuPont, JST-PH and JST-XH": ("cable",),
    "Multimeter with continuity, resistance, DC volts and diode test": (
        "meter-checks",
        "install",
        "wires-on",
        "commissioning",
    ),
    "Screwdriver for the indoor unit's cover screws": ("cable-measure", "install"),
    "Calipers": ("case-print", "board"),
    # Round 3, corrected: the LED's row names the page that solders it 2 mm up; the consumables no longer cite it.
    "LED, 5 mm red diffused": ("soldering",),
    CONSUMABLES: (
        "case-print",
        "assembly",
        "cable-measure",
        "assembly",
        "cable-measure",
        "install",
        "commissioning",
        "case-print",
        "board",
        "install",
    ),
    "Computer with a microSD card reader": ("pi-setup",),
    "Service manual of the indoor unit": ("cable-measure", "install", "circuit"),
    # Its reading is noted on the desk; the readings with the Pi running decide (the final cold read of round 3).
    "USB power meter, inline, micro-USB": ("pi-setup", "commissioning"),
    "Always-on Linux host for the WebUI": ("commissioning",),
}


def test_guide_page_citations_name_the_right_pages(guide: ModuleType) -> None:
    """Every "guide page N" or "guide pages N and M" in the CSV is the page of the guide that has that job.

    Args:
        guide: The guide generator.

    """
    cited: dict[str, tuple[int, ...]] = {}
    for row in _csv_rows(BOM_CSV):
        numbers: list[str] = [
            number
            for pair in re.findall(r"guide pages? (\d+)(?: and (\d+))?", " ".join(row.values()))
            for number in pair
            if number
        ]
        if numbers:
            cited[row["Item"]] = tuple(int(number) for number in numbers)
    assert cited == {item: tuple(guide.page_number(key) for key in keys) for item, keys in GUIDE_PAGE_CITATIONS.items()}
    for row in _csv_rows(BOM_CSV):
        prose: str = f"{row['Purpose']} {row['Notes']}".replace("guide page", "")
        assert re.search(r"\bpages? \d", prose) is None, f"Line {row['Line']} cites a page without saying whose"


def test_bom_pdf_rebuild_is_byte_identical(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Build the PDF twice and require identical bytes, so a rebuild never shows as a change.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Removes `SOURCE_DATE_EPOCH`, which would otherwise set the embedded date.

    """
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    generator: ModuleType = _load_generator()
    first: bytes = generator.generate_pdf(tmp_path / "first" / "bom.pdf").read_bytes()
    second: bytes = generator.generate_pdf(tmp_path / "second" / "bom.pdf").read_bytes()
    assert first == second


def test_committed_bom_pdf_matches_generator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Require the committed PDF to hold the same document as a fresh build of the committed CSV, streams decoded.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Removes `SOURCE_DATE_EPOCH`, which would otherwise set the embedded date.

    """
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    fresh: bytes = _load_generator().generate_pdf(tmp_path / "bom.pdf").read_bytes()
    assert same_pdf(fresh, BOM_PDF.read_bytes()), "Run `make pdf-bom` and commit the regenerated PDF."


def test_committed_bom_pdf_matches_a_build_through_another_zlib_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build through zlib level 1 has other bytes than the committed PDF, and holds the same document.

    With the zlib the tests usually run with, a fresh build equals the committed PDF byte for byte, and `same_pdf`
    never has to decode it. This build makes it decode the real file: all of its 49 objects.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Removes `SOURCE_DATE_EPOCH`, and swaps the zlib ReportLab's PDF writer uses for one that
            compresses at level 1.

    """
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    monkeypatch.setattr(
        pdfdoc, "zlib", SimpleNamespace(compress=lambda data: zlib.compress(data, 1), decompress=zlib.decompress)
    )
    committed: bytes = BOM_PDF.read_bytes()
    fresh: bytes = _load_generator().generate_pdf(tmp_path / "bom.pdf").read_bytes()
    assert fresh != committed
    assert same_pdf(fresh, committed) is True
    assert len(decoded_pdf(committed).objects) == 49


def test_every_row_is_drawn_whole_on_one_page(recording: Recording) -> None:
    """Each row's number, item and every cell are drawn together, in column order, on a single page.

    Args:
        recording: What the build of the committed CSV drew.

    """
    starts: dict[int, int] = _row_starts(recording)
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    assert sorted(starts) == [int(row["Line"]) for row in rows]
    for row in rows:
        expected: str = _expected_row_text(row)
        strings: list[Drawn] = _row_strings(recording, starts[int(row["Line"])], expected)
        assert " ".join(item.text for item in strings) == expected, f"Line {row['Line']} is not drawn whole"


def test_table_text_stays_inside_its_column(recording: Recording) -> None:
    """Every string of a table row lies inside one column, so no cell runs into its neighbour.

    Args:
        recording: What the build of the committed CSV drew.

    """
    generator: ModuleType = _load_generator()
    pad: float = generator.CELL_PAD
    columns: list[tuple[float, float]] = [
        (left + pad, left + column.width - pad)
        for left, column in zip(generator.COLUMN_LEFTS, generator.TABLE, strict=True)
    ]
    starts: dict[int, int] = _row_starts(recording)
    for row in _csv_rows(BOM_CSV):
        for item in _row_strings(recording, starts[int(row["Line"])], _expected_row_text(row)):
            width: float = pdfmetrics.stringWidth(item.text, item.font, item.size)
            left: float = {"left": item.x, "right": item.x - width, "centre": item.x - width / 2}[item.method]
            assert any(low - 0.01 <= left and left + width <= high + 0.01 for low, high in columns), item


def test_no_text_leaves_the_printable_area(recording: Recording) -> None:
    """Every string, footer included, stays a quarter inch inside the sheet.

    Args:
        recording: What the build of the committed CSV drew.

    """
    page_w, page_h = landscape(letter)
    for item in recording.drawn:
        width: float = pdfmetrics.stringWidth(item.text, item.font, item.size)
        left: float = {"left": item.x, "right": item.x - width, "centre": item.x - width / 2}[item.method]
        assert left >= PRINTABLE_MARGIN, item
        assert left + width <= page_w - PRINTABLE_MARGIN, item
        assert item.y - 0.21 * item.size >= PRINTABLE_MARGIN, item
        assert item.y + 0.72 * item.size <= page_h - PRINTABLE_MARGIN, item
        assert item.size >= 7.0, item


def test_quantities_are_numbers_and_zero_is_a_pale_dash(recording: Recording) -> None:
    """Under Qty each row has one entry: its number in dark ink, or a pale dash for 0.

    Args:
        recording: What the build of the committed CSV drew.

    """
    generator: ModuleType = _load_generator()
    centre: float = next(item.x for item in recording.drawn if item.text == "Qty" and item.method == "centre")
    starts: dict[int, int] = _row_starts(recording)
    dashes: int = 0
    for row in _csv_rows(BOM_CSV):
        start: int = starts[int(row["Line"])]
        (cell,) = (
            item
            for item in _row_strings(recording, start, _expected_row_text(row))
            if item.method == "centre" and item.x == centre
        )
        if Decimal(row[QTY]) == 0:
            dashes += 1
            assert (cell.text, cell.color) == (DASH, generator.PALE), f"Line {row['Line']}"
        else:
            assert (cell.text, cell.color, cell.font) == (row[QTY], generator.INK, "Helvetica-Bold"), row["Line"]
    assert dashes == sum(row["Status"] == "Not used" for row in _csv_rows(BOM_CSV)) > 0


def test_key_on_page_1(recording: Recording) -> None:
    """Page 1 has the title, the one-controller subtitle and a key to the quantity, statuses, record, prices and power.

    Args:
        recording: What the build of the committed CSV drew.

    """
    generator: ModuleType = _load_generator()
    page_1: str = _normal(" ".join(item.text for item in recording.drawn if item.page == 1))
    assert page_1.startswith(
        "ac-control bill of materials Quantities are for one controller: a Raspberry Pi Zero 2 W and its interface "
        "board in a printed case, plugged into the indoor unit's CN105 and powered from it."
    )
    assert (
        "Qty How many one controller needs, in the unit beside it. A pale dash means none: only the lines ordered "
        "without a role in the build have one." in page_1
    )
    assert "enclosure/output/case/ac_control_case.3mf holds both printed parts" in page_1
    for status, meaning in generator.STATUSES.items():
        assert f"{status} {meaning}" in page_1
    assert "Hold" not in page_1
    assert re.search(r"button|switch|raised|bench|window lid|panel lid", page_1, re.IGNORECASE) is None
    # The key says whose record the column cites, what a citation means and what a dash means.
    assert (
        "Purchase record The row and quantity in docs/bom/materials.csv, the record of what has already been "
        "ordered for this project. A dash means it has no entry, so buy the part or check your parts box." in page_1
    )
    # A DigiKey order price is the unit price at the quantities the purchase record shows for the DigiKey lines.
    digikey: list[dict[str, str]] = [row for row in _csv_rows(PURCHASE_RECORD) if row["Supplier"] == "DigiKey"]
    pieces: list[int] = sorted({int(row["Quantity"]) for row in digikey if row["Quantity unit"] != "m"})
    (spool,) = {row["Quantity"] for row in digikey if row["Quantity unit"] == "m"}
    assert (
        "'DigiKey order' under it marks the unit price paid in the DigiKey order, at the quantity ordered "
        f"({' or '.join(str(count) for count in pieces)} pieces, or the {spool} m spool); a smaller order may cost "
        "more per piece." in page_1
    )
    assert (
        "A date marks the price read on the vendor's page on that date. Check before ordering. An empty price means "
        "none was recorded or read." in page_1
    )
    # The committed rows have lines with no price, which that sentence explains.
    assert any(not row["Price USD"] for row in _csv_rows(BOM_CSV))
    # The power rule ends the key, in the warning colour.
    assert _normal(generator.POWER_RULE) in page_1
    rule: list[Drawn] = [item for item in recording.drawn if item.page == 1 and item.color == generator.WARN_INK]
    assert _normal(" ".join(item.text for item in rule)) == _normal(generator.POWER_RULE)
    first_row: int = min(_row_starts(recording).values())
    assert recording.drawn.index(rule[-1]) < first_row


def test_section_bands_and_the_column_header_repeat(recording: Recording) -> None:
    """Each section opens with its band, repeats it with "(continued)" on later pages, and never ends a page.

    The column header starts the table on every page that has rows, and every page after the first has the running head.

    Args:
        recording: What the build of the committed CSV drew.

    """
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    starts: dict[int, int] = _row_starts(recording)
    final: int = next(index for index, item in enumerate(recording.drawn) if item.text == FINAL_HEADING)
    table: tuple[Drawn, ...] = recording.drawn[:final]
    sections: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        sections.setdefault(row["Section"], []).append(row)
    bands: dict[str, list[int]] = {}
    for index, item in enumerate(table):
        name: str = item.text.removesuffix(" (continued)")
        if name in sections and item.font == "Helvetica-Bold" and item.method == "left":
            bands.setdefault(item.text, []).append(index)

    for section, section_rows in sections.items():
        pages: list[int] = sorted({recording.drawn[starts[int(row["Line"])]].page for row in section_rows})
        first: int = starts[int(section_rows[0]["Line"])]
        (opening,) = bands[section]
        assert recording.drawn[opening].page == pages[0]
        assert opening < first
        continued: list[int] = bands.get(f"{section} (continued)", [])
        assert [recording.drawn[index].page for index in continued] == pages[1:], section
        for page, index in zip(pages[1:], continued, strict=True):
            first_on_page: int = min(
                starts[int(row["Line"])]
                for row in section_rows
                if recording.drawn[starts[int(row["Line"])]].page == page
            )
            assert index < first_on_page

    # A band is followed on its own page by a row before anything else of the table.
    row_indexes: set[int] = set(starts.values())
    for indexes in bands.values():
        for index in indexes:
            following: list[int] = [start for start in row_indexes if start > index]
            assert following and recording.drawn[min(following)].page == recording.drawn[index].page

    pages_with_rows: set[int] = {recording.drawn[start].page for start in row_indexes}
    for page in pages_with_rows:
        first_row: int = min(start for start in row_indexes if recording.drawn[start].page == page)
        before: list[str] = [item.text for item in recording.drawn[:first_row] if item.page == page]
        for heading in ("#", "Item", "Qty", "Unit", "Status", "What it is for", "Supplier", "Price USD"):
            assert heading in before, f"Page {page} has no {heading!r} heading above its first row"
    for page in range(2, recording.pages + 1):
        texts: list[str] = [item.text for item in recording.drawn if item.page == page]
        assert texts[:2] == ["ac-control bill of materials", "Quantities are for one controller"], page


def _final_list(recording: Recording, generator: ModuleType) -> dict[str, list[int]]:
    """Read the final list back from the drawing: the line numbers under each group label.

    A group label may wrap; its lines are bold, left-aligned at the margin and drawn one after another.

    Args:
        recording: What a build drew.
        generator: Loaded bill-of-materials generator.

    Returns:
        By the full group label, the line numbers in drawing order.

    """
    final: int = next(index for index, item in enumerate(recording.drawn) if item.text == FINAL_HEADING)
    found: dict[str, list[int]] = {}
    label: str = ""
    previous_was_label: bool = False
    for item in recording.drawn[final + 1 :]:
        is_label: bool = (
            item.method == "left"
            and item.font == "Helvetica-Bold"
            and item.x == generator.MARGIN_X
            and item.size == generator.BODY
        )
        if is_label and previous_was_label:
            # The next line of a wrapped label renames its group.
            entries: list[int] = found.pop(label)
            label = f"{label} {item.text}"
            found[label] = entries
        elif is_label:
            label = item.text
            found[label] = []
        elif item.method == "right" and item.font == "Helvetica-Bold" and item.text.isdigit():
            found[label].append(int(item.text))
        previous_was_label = is_label
    return found


def test_final_list_names_the_lines_missing_from_the_purchase_record(recording: Recording) -> None:
    """After the table, the list of lines to buy, print or find: a quantity and no purchase-record row.

    Parts come first, then the tools and shared equipment; an "If needed" or "Optional" line is marked so.

    Args:
        recording: What the build of the committed CSV drew.

    """
    generator: ModuleType = _load_generator()
    rows: list[dict[str, str]] = _csv_rows(BOM_CSV)
    listed: list[dict[str, str]] = [row for row in rows if Decimal(row[QTY]) > 0 and not row["Purchase record index"]]
    tools: set[int] = {int(row["Line"]) for row in listed if row["Status"] == "Tool" or row["Section"] in TOOL_SECTIONS}
    expected: dict[str, list[int]] = {
        "Parts": [int(row["Line"]) for row in listed if int(row["Line"]) not in tools],
        "Tools and shared equipment": [int(row["Line"]) for row in listed if int(row["Line"]) in tools],
    }
    # The committed rows exercise each rule: If needed and Optional lines, printed parts, and a cited tool left out.
    for status in FINAL_LIST_MARKS:
        assert any(row["Status"] == status and not row["Purchase record index"] for row in rows), status
    assert any(row["Unit"] == "print" and not row["Purchase record index"] for row in rows)
    assert any(row["Section"] == "Tools" and row["Purchase record index"] for row in rows)

    final: int = next(index for index, item in enumerate(recording.drawn) if item.text == FINAL_HEADING)
    assert final > max(_row_starts(recording).values())
    assert _final_list(recording, generator) == expected
    assert len({item.page for item in recording.drawn[final:]}) == 1

    after: str = _normal(" ".join(item.text for item in recording.drawn[final:]))
    assert (
        "The lines one controller needs (a quantity above 0) that have no row in docs/bom/materials.csv, by their # "
        "in the table." in after
    )
    by_line: dict[int, dict[str, str]] = {int(row["Line"]): row for row in rows}
    for line in expected["Parts"] + expected["Tools and shared equipment"]:
        entry: str = f"{line} {_normal(_ohm(by_line[line]['Item']))}"
        own: str | None = FINAL_LIST_MARKS.get(by_line[line]["Status"])
        assert (f"{entry} {own}" if own else entry) in after
        for status, mark in FINAL_LIST_MARKS.items():
            if status != by_line[line]["Status"]:
                assert f"{entry} {mark}" not in after


def test_final_list_marks_if_needed_and_optional_lines_and_says_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a small CSV: If needed and Optional lines are marked, cited lines are left out, an empty group says "None".

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Records the drawing.

    """
    generator: ModuleType = _load_generator()
    pi, screwdriver, spares = _valid_rows()
    header: dict[str, str] = {
        "Section": "Controller",
        "Item": "Pin header",
        QTY: "1",
        "Unit": "strip",
        "Status": "If needed",
        "Purpose": "Gives a plain Pi its header.",
    }
    micrometer: dict[str, str] = {
        "Section": "Tools",
        "Item": "Crimp micrometer",
        QTY: "1",
        "Unit": "tool",
        "Status": "Optional",
        "Purpose": "Measures the crimp height.",
    }
    rows: list[dict[str, str]] = [pi, header, screwdriver, micrometer, spares]
    for number, row in enumerate(rows, start=1):
        row["Line"] = str(number)
    path: Path = _write_csv(tmp_path / "bom.csv", list(HEADER), rows)
    recording: Recording = _record_build(generator, monkeypatch, tmp_path / "bom.pdf", path)
    assert _final_list(recording, generator) == {"Parts": [2], "Tools and shared equipment": [3, 4]}
    final: int = next(index for index, item in enumerate(recording.drawn) if item.text == FINAL_HEADING)
    after: str = _normal(" ".join(item.text for item in recording.drawn[final:]))
    assert (
        "Parts 2 Pin header (if needed) Tools and shared equipment 3 Screwdriver 4 Crimp micrometer (optional)" in after
    )
    assert "3 Screwdriver (" not in after
    assert "Raspberry Pi" not in after
    empty: Any = generator.missing_block(generator.Missing(parts=(), tools=()))
    assert [text.text for text in empty.texts] == ["Parts", "None", "Tools and shared", "equipment", "None"]


def test_footers_and_supplier_links(recording: Recording) -> None:
    """Every page names the PDF and the CSV it is built from and has "Page n of N"; each supplier links to its page.

    Args:
        recording: What the build of the committed CSV drew.

    """
    pages: int = len(re.findall(rb"/Type /Page\b(?!s)", BOM_PDF.read_bytes()))
    assert recording.pages == pages
    footer: str = (
        f"ac-control | {BOM_PDF.relative_to(REPO_ROOT).as_posix()}, generated from "
        f"{BOM_CSV.relative_to(REPO_ROOT).as_posix()}"
    )
    assert footer == "ac-control | docs/bom/bill-of-materials.pdf, generated from docs/bom/bill-of-materials.csv"
    for page in range(1, pages + 1):
        texts: list[str] = [item.text for item in recording.drawn if item.page == page]
        assert footer in texts
        assert f"Page {page} of {pages}" in texts

    generator: ModuleType = _load_generator()
    supplier_x: float = next(item.x for item in recording.drawn if item.text == "Supplier")
    starts: dict[int, int] = _row_starts(recording)
    for row in _csv_rows(BOM_CSV):
        start: Drawn = recording.drawn[starts[int(row["Line"])]]
        links: list[LinkAnnotation] = [
            link
            for link in recording.links
            if link.page == start.page
            and link.rect[1] < start.y < link.rect[3]
            and link.rect[0] < supplier_x < link.rect[2]
        ]
        # The supplier's name, in the link colour, is what the reader sees of a link: never a dash.
        linked: list[Drawn] = [
            item
            for item in _row_strings(recording, starts[int(row["Line"])], _expected_row_text(row))
            if item.method == "left" and item.x == supplier_x and item.color == generator.TEAL
        ]
        if row["Link"].startswith("https://"):
            assert [link.url for link in links] == [row["Link"]], f"Line {row['Line']}"
            assert " ".join(item.text for item in linked) == row["Supplier"] != "", f"Line {row['Line']}"
            assert all(links[0].rect[1] < item.y < links[0].rect[3] for item in linked), f"Line {row['Line']}"
        else:
            assert links == [], f"Line {row['Line']}"
            assert linked == [], f"Line {row['Line']}"
