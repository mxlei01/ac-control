"""Check that every page of the guide the Markdown documents and the bill of materials point to is the right one.

The documents type the guide's page numbers by hand, as `#page=N` links and as "guide page N". Each reference must
point at the page whose job the words around it name. The jobs are those of specification section 11, typed here as
words a reference to that page uses; the page numbers come from the guide's page table, so a reordered guide fails
here until the documents follow it.

How a reference is judged: a named link (`[Do the meter checks](...#page=9)`) by its own text; a link that only says
"Guide, page N", or a table cell with only the number, by its line and the heading above it; a reference in prose by
the six words on each side of it, then its sentence, then its line. At the first of these that names any page's job,
it must name this page's.

"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import pytest

from tests.guide_support import REPO_ROOT, load_generator

GUIDE_PDF: str = "ac-control-soldering-and-setup-guide.pdf"
# The words that name each page's job (specification section 11), by page key.
JOBS: dict[str, tuple[str, ...]] = {
    "overview": ("what you are building", "safety rule", "rules", "order of work", "proven"),
    "circuit": ("circuit", "schematic", "netlist", "differences from minisplitpi", "pin table"),
    "parts": ("parts", "tell them apart"),
    "pi-setup": ("on the desk", "set the pi up", "setting the pi up"),
    "board": (
        "where everything goes",
        "bare board",
        "real board",
        "bare interface board",
        "bare-board",
        "check the bare board",
        "outline and holes",
        "its holes",
        "every hole",
    ),
    "case-print": ("print and prepare", "printing and preparing", "prepare the case", "print the case", "tap"),
    "wire-prep": ("cut and tin", "link and pi wires"),
    "soldering": ("solder the parts", "joints 1 to 22"),
    "solder-wires": ("seven pi wires", "solder the seven", "joints 23 to 29"),
    "cable-measure": ("measure the run", "mark cavity 1", "cavity 1", "cable's run", "cable is measured"),
    "cable": ("crimp", "cn105 plug", "cable page"),
    "solder-cores": ("five cable cores", "solder the five", "joints 30 to 34", "strip lengths"),
    "meter-checks": ("meter check", r"\bk\d+\b"),
    "assembly": ("assembl", "posts"),
    "bench-supply": ("first bench test", "test the buck", "bench supply"),
    "bench-load": ("loaded bench test", "measure the pi load", "inrush"),
    "fuse": ("fit f1", "inline fuse", "verify and fit"),
    "fuse-check": ("f1 fitted", "verify the fused cable", "fused harness"),
    "install": (
        "plug in",
        "first power",
        "installing at the indoor unit",
        "open the indoor unit",
        "reach cn105",
        "cardboard box",
    ),
    # Round 3: the lid goes on last, on the commissioning page, no longer with the wires.
    "wires-on": ("wires onto the pi", "plug the wires", "header enlarged", "check three pins"),
    "commissioning": (
        "commission",
        "webui",
        "units.yaml",
        "with the pi running",
        "fix the case",
        "fixing the case",
        "close the lid",
        "screw the lid on",
        "lid goes on last",
    ),
    "troubleshooting": ("troubleshoot", "check log"),
}
# Markdown links, and the forms prose uses for a page of the guide.
LINK: re.Pattern[str] = re.compile(r"\[([^\]]*)\]\(([^)\s]*)\)")
PROSE: re.Pattern[str] = re.compile(
    r"\bguide(?:'s)?,? pages? (\d+)(?: (?:to|and) (\d+))?\b|\bpage (\d+) of the guide\b|\bthe guide prints [^.]*? on "
    r"page (\d+)\b",
    re.IGNORECASE,
)
WINDOW: int = 6


class Reference(NamedTuple):
    """One reference to a page of the guide.

    Attributes:
        where: File and line, for the message.
        page: The page it points at.
        contexts: The texts that judge it, nearest first.

    """

    where: str
    page: int
    contexts: tuple[str, ...]


def documents(root: Path = REPO_ROOT) -> list[Path]:
    """List the tracked Markdown documents and the bill of materials, leaving out the saved third-party code.

    The project notes (`AGENTS.md`, `CLAUDE.md`) are not tracked and not read. Nothing in `docs/references/` is read
    (its `code/` folder holds other people's code), and nothing in the private places (`in_private_place` in
    `tests/test_licence.py`), where someone may keep copies of web pages for their own reference.

    Args:
        root: The repository's top folder.

    Returns:
        The files.

    """
    skipped: tuple[str, ...] = (".venv", "node_modules", ".git", "dist", "build", ".pytest_cache", ".ruff_cache")
    found: list[Path] = []
    for path in sorted(root.rglob("*.md")):
        parts: tuple[str, ...] = path.relative_to(root).parts
        if (
            set(parts) & set(skipped)
            or parts[:2] in (("docs", "references"), ("docs", "datasheets"))
            or parts[-1] in ("AGENTS.md", "CLAUDE.md")
        ):
            continue
        found.append(path)
    return [*found, root / "docs" / "bom" / "bill-of-materials.csv"]


def units(path: Path) -> list[tuple[str, str, str]]:
    """Split a document into the lines (or CSV cells) its references are read in, each with the heading above it.

    Args:
        path: The document.

    Returns:
        `(where, heading, text)` for each line or cell.

    """
    if path.suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows: list[list[str]] = list(csv.reader(handle))
        return [
            (f"{path.name} row {number}", "", cell)
            for number, row in enumerate(rows, 1)
            for cell in row
            if "page" in cell.lower()
        ]
    heading: str = ""
    found: list[tuple[str, str, str]] = []
    for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
        found.append((f"{path.relative_to(REPO_ROOT)}:{number}", heading, line))
    return found


def names_page(text: str, key: str) -> bool:
    """Say whether a text names one page's job.

    Args:
        text: The text.
        key: The page's key.

    Returns:
        True when one of the page's words is in it.

    """
    lowered: str = text.lower()
    return any(re.search(word, lowered) if word.startswith("\\") else word in lowered for word in JOBS[key])


def sentence_around(text: str, start: int, end: int) -> str:
    """Give the sentence a span lies in.

    Args:
        text: The line.
        start: The span's start.
        end: Its end.

    Returns:
        The sentence.

    """
    left: int = max(text.rfind(". ", 0, start), text.rfind(": ", 0, start), text.rfind("|", 0, start))
    right_ends: list[int] = [index for index in (text.find(". ", end), text.find("|", end)) if index >= 0]
    return text[left + 1 : min(right_ends) if right_ends else len(text)]


def window(text: str, start: int, end: int) -> str:
    """Give the words next to a span: up to six on each side, within its sentence.

    Args:
        text: The line.
        start: The span's start.
        end: Its end.

    Returns:
        The words before, then the words after.

    """
    sentence: str = sentence_around(text, start, end)
    offset: int = text.find(sentence)
    before: list[str] = text[offset:start].split()[-WINDOW:]
    after: list[str] = text[end : offset + len(sentence)].split()[:WINDOW]
    return " ".join([*before, *after])


def references() -> list[Reference]:
    """Find every reference to a page of the guide in the documents.

    Returns:
        The references.

    """
    found: list[Reference] = []
    for path in documents():
        for where, heading, line in units(path):
            plain: str = LINK.sub(lambda match: match.group(1), line)
            guide_links: list[re.Match[str]] = [
                match for match in LINK.finditer(line) if match.group(2).split("#")[0].endswith(GUIDE_PDF)
            ]
            for match in guide_links:
                target: str = match.group(2)
                if "#page=" not in target:
                    continue
                page: int = int(target.split("#page=")[1])
                label: str = match.group(1)
                name: str = label.split(":", 1)[1] if ":" in label else label
                if re.fullmatch(r"\s*(?:guide,? page \d+|\d+)\s*", name, re.IGNORECASE):
                    found.append(Reference(where, page, (f"{heading} {plain}",)))
                else:
                    found.append(Reference(where, page, (name,)))
            # A guide link sometimes repeats its page in brackets later in its line: "(page 8)".
            for index, first in enumerate(guide_links):
                if "#page=" not in first.group(2):
                    continue
                following: int = guide_links[index + 1].start() if index + 1 < len(guide_links) else len(line)
                tail: str = line[first.end() : following]
                repeated: re.Match[str] | None = re.search(r"\(page (\d+)\)", tail)
                if repeated:
                    page = int(first.group(2).split("#page=")[1])
                    found.append(Reference(where, page, (f"page {repeated.group(1)}",)))
            # Prose outside the guide links: the link texts were replaced by their words, so skip those.
            link_texts: set[str] = {match.group(1) for match in guide_links}
            for match in PROSE.finditer(plain):
                if any(match.group(0) in text for text in link_texts):
                    continue
                first_page: int = int(next(group for group in match.groups() if group))
                if match.group(2):
                    last_page: int = int(match.group(2))
                    found.append(Reference(where, first_page, (f"range to {last_page}",)))
                    continue
                contexts: tuple[str, ...] = (
                    window(plain, match.start(), match.end()),
                    sentence_around(plain, match.start(), match.end()).replace(match.group(0), " "),
                    f"{heading} {plain.replace(match.group(0), ' ')}",
                )
                found.append(Reference(where, first_page, contexts))
    return found


def judge(generator: ModuleType, reference: Reference) -> str | None:
    """Judge one reference.

    Args:
        generator: Loaded guide generator.
        reference: The reference.

    Returns:
        Why it is wrong, or None when it points at the right page.

    """
    pages: dict[int, str] = {page.number: page.key for page in generator.GUIDE_PAGES}
    if reference.page not in pages:
        return f"page {reference.page} is not in the guide"
    (first,) = reference.contexts[:1]
    if first.startswith("range to "):
        last: int = int(first.split()[-1])
        return None if reference.page < last <= len(pages) else f"pages {reference.page} to {last}"
    if first.startswith("page ") and len(reference.contexts) == 1 and re.fullmatch(r"page \d+", first):
        repeated: int = int(first.split()[1])
        return None if repeated == reference.page else f"the link goes to page {reference.page}, the text says {first}"
    key: str = pages[reference.page]
    for context in reference.contexts:
        if names_page(context, key):
            return None
        others: list[str] = [other for other in JOBS if other != key and names_page(context, other)]
        if others:
            return f"page {reference.page} is {key}, but the words around it name {others}: {context.strip()!r}"
    return f"nothing around it names page {reference.page} ({key})"


def test_every_markdown_and_bill_of_materials_reference_points_at_the_page_its_words_name() -> None:
    """Each `#page=N` link and each "guide page N" goes to the page whose title or job its words name."""
    generator: ModuleType = load_generator()
    found: list[Reference] = references()
    assert len(found) >= 40, len(found)
    wrong: list[str] = [
        f"{reference.where}: {reason}" for reference in found if (reason := judge(generator, reference))
    ]
    assert wrong == []


def test_the_documents_read_are_the_projects_own_and_the_bill_of_materials(tmp_path: Path) -> None:
    """In a folder laid out like the repository, private copies, other projects' code and agent notes are not read.

    Args:
        tmp_path: Per-test temporary folder, which stands in for the repository's top folder.

    """
    for parts in (
        ("README.md",),
        ("AGENTS.md",),
        ("CLAUDE.md",),
        ("docs", "README.md"),
        ("docs", "hardware", "cn105-wiring.md"),
        ("docs", "datasheets", "notes.md"),
        ("docs", "references", "notes.md"),
        ("docs", "references", "code", "README.md"),
    ):
        path: Path = tmp_path.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("The guide, page 5, has the board drawing.\n", "utf-8")
    assert [path.relative_to(tmp_path).as_posix() for path in documents(tmp_path)] == [
        "README.md",
        "docs/README.md",
        "docs/hardware/cn105-wiring.md",
        "docs/bom/bill-of-materials.csv",
    ], "documents() must leave out the private places, other people's code and the agent notes."


@pytest.mark.parametrize(
    ("line", "page", "right"),
    [
        ("6. [Do the twelve meter checks](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=13).", 13, True),
        ("6. [Do the twelve meter checks](docs/hardware/ac-control-soldering-and-setup-guide.pdf#page=11).", 11, False),
        ("Assemble it once the cores are soldered and the meter checks on guide page 13 have passed.", 13, True),
        ("Assemble it once the cores are soldered and the meter checks on guide page 11 have passed.", 11, False),
        ("For a quick check, print page 5 of the guide and lay the bare board on its actual-size drawing.", 5, True),
        ("For a quick check, print page 6 of the guide and lay the bare board on its actual-size drawing.", 6, False),
        (
            "5. [Crimp the CN105 plug](x/ac-control-soldering-and-setup-guide.pdf#page=11) and seat it (page 13).",
            11,
            False,
        ),
        # Round 3: the lid goes on last, on the commissioning page, no longer with the wires on page 20.
        ("18. [Close the lid and screw it on](x/ac-control-soldering-and-setup-guide.pdf#page=20).", 20, False),
        ("19. [Close the lid and fix the case](x/ac-control-soldering-and-setup-guide.pdf#page=21).", 21, True),
        ("Screw the lid on with the breaker off, as guide page 20 shows.", 20, False),
        ("Screw the lid on with the breaker off, as guide page 21 shows.", 21, True),
        ("Push the seven wires on and check three pins (guide page 20, the header enlarged).", 20, True),
    ],
)
def test_the_judge_catches_a_page_that_does_not_match_its_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, page: int, right: bool
) -> None:
    """A swapped page number in a link, in prose or in a repeated "(page N)" is caught; the right one passes.

    Args:
        tmp_path: Per-test temporary directory.
        monkeypatch: Points the document list at a one-line document.
        line: The document's line.
        page: The page it refers to.
        right: Whether that page is the one its words name.

    """
    document: Path = tmp_path / "doc.md"
    document.write_text(f"# Build\n\n{line}\n", "utf-8")
    monkeypatch.setattr(f"{__name__}.documents", lambda: [document])
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)
    generator: ModuleType = load_generator()
    found: list[Reference] = references()
    assert found and all(reference.page == page for reference in found if not reference.contexts[0].startswith("page "))
    verdicts: list[str | None] = [judge(generator, reference) for reference in found]
    assert (all(verdict is None for verdict in verdicts)) == right, verdicts


def test_docs_index_lists_every_guide_page_with_its_title() -> None:
    """The page table in docs/README.md has one row per guide page, in order, each linked to its page with its title."""
    generator: ModuleType = load_generator()
    text: str = (REPO_ROOT / "docs" / "README.md").read_text("utf-8")
    rows: list[tuple[str, str, str]] = re.findall(
        r"^  \| \[(\d+)\]\(\./hardware/ac-control-soldering-and-setup-guide\.pdf#page=(\d+)\) \| ([^|]+) \|",
        text,
        re.MULTILINE,
    )
    assert rows == [(str(page.number), str(page.number), page.title) for page in generator.GUIDE_PAGES]
    assert "22 pages, one job each" in text
    # Round 3: what the two renamed pages are for. The lid stays off on page 20 and goes on on page 21.
    jobs: dict[str, str] = {
        number: job
        for number, job in re.findall(
            r"^  \| \[(\d+)\]\([^)]*\) \| [^|]+ \| ([^|]+) \|$",
            text,
            re.MULTILINE,
        )
    }
    assert "the lid stays off" in jobs[str(generator.page_number("wires-on"))]
    assert (
        "screwing the lid on (vents over the Pi, opening over the LED)"
        in jobs[str(generator.page_number("commissioning"))]
    )
    assert "closing the lid" not in " ".join(jobs.values())
