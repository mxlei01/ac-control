"""Check that other people's web pages are linked, never kept in the repository, and that each address has one spelling.

The build draws on three community pages (two write-ups and a forum thread) and on the product pages and datasheets
of six parts. The repository keeps no copy of any of them. `.gitignore` keeps the copies that someone saves for their
own reference out of `docs/datasheets/` and out of `docs/references/` (everything in it but `code/`), and the
documents link the live pages and, for the community pages, DigiKey's pages and the LED's datasheet, an archived copy
where the Internet Archive has one.
These tests hold that in place:

1. What git tracks: no printout, nothing in `docs/references/` outside `code/`, no PDF but the guide and the bill of
   materials, none of the files taken out of the tree and nothing in a top-level `LICENSES/` (only in a git work
   tree).
2. What lies on disk, leaving the two private places out: the same two PDFs.
3. Every relative link of the Markdown documents and every relative path in the two CSV files resolves to a file or
   folder of the repository that is outside the private places and outside what `.gitignore` keeps out (as this
   file reads `.gitignore`; git itself judges the same probe paths alike, given only a copy of `.gitignore`).
4. No text file names a path in a private place or keeps the wording that described the printouts, and no Python file
   lists the private places or asks whether they, or a path in them, exist.
5. Every address on the community pages' sites and on the web archives, and every address on any of DigiKey's sites that
   names one of the six parts, is spelt exactly as below.
6. A document that links MiniSplitPi's or CasualHacker's page links its archived copy too.
7. The "Sources" section of `docs/README.md` holds every address below.
8. The purchase record's product references are addresses; the DigiKey ones are those the bill of materials links.

Every address is typed here as a literal; none is read from the documents under test. No test lists the two private
places or asks whether a path in them exists, so every test gives the same result whether or not copies lie there on
disk. The tree is walked with the licence tests' walker, which leaves out environments, caches, build output and
agent notes.

"""

from __future__ import annotations

import ast
import csv
import io
import os
import posixpath
import re
import shutil
import subprocess
import tokenize
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from urllib.parse import SplitResult, unquote, urlsplit

import pytest

from tests.test_licence import REPO_ROOT, in_private_place, repository_files, text_files

THIS_FILE: Path = Path(__file__).resolve()
GUIDE_PDF: str = "docs/hardware/ac-control-soldering-and-setup-guide.pdf"
BOM_PDF: str = "docs/bom/bill-of-materials.pdf"
# The only PDFs of the repository, in sorted order: both are generated from its own sources.
GENERATED_PDFS: list[str] = [BOM_PDF, GUIDE_PDF]
BOM_CSV: str = "docs/bom/bill-of-materials.csv"
MATERIALS_CSV: str = "docs/bom/materials.csv"
CSV_FILES: tuple[str, ...] = (BOM_CSV, MATERIALS_CSV)
DOCS_README: Path = REPO_ROOT / "docs" / "README.md"
# Files taken out of the tree that a working folder may still hold, untracked: the AGPL text's old place (it lies
# beside the case's files now), the starter's `.sops.yaml`, and the four files the superseded shell generator writes,
# which `.gitignore` now keeps out. Git must track none of them.
TAKEN_OUT_OF_THE_TREE: tuple[str, ...] = (
    "LICENSES/AGPL-3.0.txt",
    "examples/ac-control-home/.sops.yaml",
    "enclosure/output/ac_control_base.stl",
    "enclosure/output/ac_control_lid.stl",
    "enclosure/output/ac_control_assembly.stl",
    "enclosure/output/ac_control_shell.blend",
)
# Other projects' files saved unchanged: their own READMEs and addresses are theirs, so they are left out.
THIRD_PARTY_COPIES: tuple[str, ...] = ("docs/references/code/MQMitsi/", "docs/references/code/MiniSplitPi/")

# The three community pages, live and archived. The forum thread has no archived copy.
MINISPLITPI: str = "https://www.zakon.org/robert/projects/MiniSplitPi/"
MINISPLITPI_ARCHIVED: str = (
    "https://web.archive.org/web/20251001223937/https://www.zakon.org/robert/projects/MiniSplitPi/"
)
CASUALHACKER: str = "https://casualhacker.net/post/2017-10-24-CN105_Connector/"
CASUALHACKER_ARCHIVED: str = (
    "https://web.archive.org/web/20260112172819/https://casualhacker.net/post/2017-10-24-CN105_Connector/"
)
P093_THREAD: str = "https://www.letscontrolit.com/forum/viewtopic.php?t=7678"
P093_POST_9: str = "https://www.letscontrolit.com/forum/viewtopic.php?p=44432#p44432"
P093_POST_10: str = "https://www.letscontrolit.com/forum/viewtopic.php?p=44538#p44538"
NO_ARCHIVED_THREAD: str = "The Internet Archive has no copy of this thread (checked on 2026-12-10)."
WRITE_UP_ADDRESSES: tuple[str, ...] = (
    MINISPLITPI,
    MINISPLITPI_ARCHIVED,
    CASUALHACKER,
    CASUALHACKER_ARCHIVED,
    P093_THREAD,
    P093_POST_9,
    P093_POST_10,
)
# The archived copy of Hadley Rich's post, which the notices cite for the protocol.
NICEGEAR_ARCHIVED: str = "https://web.archive.org/web/20171007190023/https://nicegear.co.nz/blog/hacking-a-mitsubishi-heat-pump-air-conditioner/"
# Mitsubishi's service manual OBH732D, the copy the wiring reference links, and the Internet Archive's copy of the
# address Mitsubishi's Canadian site gave it, which no longer answers. On 2026-12-10 the two were the same revision
# ("REVISED EDITION-D"), 54 pages each, with the same text on every page.
SERVICE_MANUAL: str = "https://resource.bakerdist.com/is/content/Watscocom/Gemaire/mitsubishi_msz-gl06na-u1_article_1458549065594_en_sm.pdf"
SERVICE_MANUAL_ARCHIVED: str = (
    "https://web.archive.org/web/20250827140752/"
    "http://www.mitsubishitechinfo.ca/sites/default/files/SH_MS%28Y%29%28Z%29-GL09_24NA_OBH732D.pdf"
)
# Every address of the service manual in the wiring reference, in its order: the archived copy beside the first.
WIRING_SERVICE_MANUAL_LINKS: tuple[str, ...] = (
    f"{SERVICE_MANUAL}#page=23",
    SERVICE_MANUAL_ARCHIVED,
    f"{SERVICE_MANUAL}#page=2",
    f"{SERVICE_MANUAL}#page=39",
    f"{SERVICE_MANUAL}#page=10",
    f"{SERVICE_MANUAL}#page=39",
    f"{SERVICE_MANUAL}#page=32",
    f"{SERVICE_MANUAL}#page=10",
    f"{SERVICE_MANUAL}#page=39",
)
# JST's own precautions for crimping and for handling connectors, which the wiring reference's crimping steps cite:
# page 1 of the crimping precautions asks for JST's own tooling, page 2 gives the crimp height and the crimped look.
# JST's handling manual for the PA family is given out only through a download form, so it is named, not linked.
JST_CRIMP_TOOLING: str = "https://www.jst-mfg.com/precaution/eP-Crimp.pdf#page=1"
JST_CRIMP_PRECAUTIONS: str = "https://www.jst-mfg.com/precaution/eP-Crimp.pdf#page=2"
JST_HANDLING_PRECAUTIONS: str = "https://www.jst-mfg.com/precaution/eP-Handling.pdf#page=3"
# The installation manual of Mitsubishi's own CN105 interface, the Wireless Interface 2. The paragraph after the six
# safety rules cites its page 2 (users should not install even that interface themselves) and its page 5 (Mitsubishi
# Electric is not responsible for a fault of, or loss or damage to, any system or product that arises from connecting
# or using a third-party wireless interface with its equipment); the wiring reference also links the manual whole,
# under rule 1 and beside the power Mitsubishi's interfaces draw.
WIRELESS_INTERFACE_MANUAL: str = (
    "https://s3.amazonaws.com/enter.mehvac.com/DAMRoot/Original/10006/PAC-USWHS002-WF-2_Install_Manual.pdf"
)
WIRELESS_INTERFACE_NO_SELF_INSTALL: str = f"{WIRELESS_INTERFACE_MANUAL}#page=2"
WIRELESS_INTERFACE_EARTH: str = f"{WIRELESS_INTERFACE_MANUAL}#page=3"
WIRELESS_INTERFACE_NOT_RESPONSIBLE: str = f"{WIRELESS_INTERFACE_MANUAL}#page=5"
# What marks an address as that manual's: its file name, compared in lower case.
WIRELESS_INTERFACE_MARK: str = "pac-uswhs002-wf-2_install_manual.pdf"
# Every address of that manual, by file and in each file's order.
WIRELESS_INTERFACE_LINKS: dict[str, list[str]] = {
    "README.md": [WIRELESS_INTERFACE_NO_SELF_INSTALL, WIRELESS_INTERFACE_NOT_RESPONSIBLE],
    "docs/hardware/cn105-wiring.md": [
        WIRELESS_INTERFACE_NO_SELF_INSTALL,
        WIRELESS_INTERFACE_NOT_RESPONSIBLE,
        WIRELESS_INTERFACE_MANUAL,
        WIRELESS_INTERFACE_EARTH,
        WIRELESS_INTERFACE_MANUAL,
    ],
}
# Hosts that no longer serve the documents once linked on them: Mitsubishi's Canadian technical site (the service
# manual's old address, linked now only inside the Internet Archive's address) and a third-party document dump.
DEAD_HOSTS: tuple[str, ...] = ("mitsubishitechinfo.ca", "dianziwendang.com")
# A dead host written without its scheme ("www.mitsubishitechinfo.ca/..."), but not inside another address: the
# Internet Archive's address of the old copy has it after `//`.
DEAD_HOST_WITHOUT_SCHEME: re.Pattern[str] = re.compile(
    r"(?<![\w./:-])(?:www\.)?(mitsubishitechinfo\.ca|dianziwendang\.com)\b", re.IGNORECASE
)
# What marks an address as one of the service manual's: the host of the copy that answers, or the manual's number.
SERVICE_MANUAL_MARKS: tuple[str, ...] = ("resource.bakerdist.com", "obh732")


@dataclass(frozen=True)
class Part:
    """One of the six parts whose pages the documents cite.

    Attributes:
        number: The maker's part number, as the sources table writes it in backticks.
        token: What a DigiKey address of the part holds (DigiKey writes `SPHD-002T-P0-5`).
        digikey: DigiKey's live product page, or None where none is to be linked.
        archived: The Internet Archive's copy of a DigiKey page of the part, or None where none exists.
        maker: The maker's document a reader can open to check the part's facts.
        maker_archived: The Internet Archive's copy of that document, where the documents link one.

    """

    number: str
    token: str
    digikey: str | None
    archived: str | None
    maker: str
    maker_archived: str | None = None


JST_DRAWING: str = "https://www.jst.com/wp-content/uploads/2021/01/ePA-F-1.pdf#page=5"
PAP: Part = Part(
    "PAP-05V-S",
    "PAP-05V-S",
    "https://www.digikey.com/en/products/detail/jst-sales-america-inc/PAP-05V-S/759977",
    "https://web.archive.org/web/20240615000813/https://www.digikey.com/en/products/detail/jst-sales-america-inc/PAP-05V-S/759977",
    JST_DRAWING,
)
SPHD: Part = Part(
    "SPHD-002T-P0.5",
    "SPHD-002T-P0",
    "https://www.digikey.com/en/products/detail/jst-sales-america-inc/SPHD-002T-P0-5/26741592",
    "https://web.archive.org/web/20240124042134/https://www.digikey.com/en/products/detail/jst-sales-america-inc/SPHD-002T-P0-5/608754",
    JST_DRAWING,
)
LED: Part = Part(
    "MV5754A",
    "MV5754A",
    "https://www.digikey.com/en/products/detail/everlight-electronics-co-ltd/MV5754A/2675612",
    "https://web.archive.org/web/20190822174700/https://www.digikey.com/product-detail/en/everlight-electronics-co-ltd/MV5754A/1080-1121-ND/2675612",
    "https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/2654/MVxx53%2C4A%2C_MV6x53%280%29%281%2CA%29.pdf",
    "https://web.archive.org/web/20250813030907/https://mm.digikey.com/Volume0/opasdata/d220001/medias/docus/2654/"
    "MVxx53%2C4A%2C_MV6x53%280%29%281%2CA%29.pdf",
)
RESISTOR: Part = Part(
    "CFR-25JB-52-1K",
    "CFR-25JB-52-1K",
    "https://www.digikey.com/en/products/detail/yageo/CFR-25JB-52-1K/96",
    "https://web.archive.org/web/20240519202104/https://www.digikey.com/en/products/detail/yageo/CFR-25JB-52-1K/96",
    "https://yageogroup.com/content/datasheet/asset/file/YAGEO-CFR_DATASHEET",
)
SWITCH: Part = Part(
    "1825910-6",
    "1825910-6",
    "https://www.digikey.com/en/products/detail/te-connectivity-alcoswitch-switches/1825910-6/1632536",
    "https://web.archive.org/web/20240419024402/https://www.digikey.com/en/products/detail/te-connectivity-alcoswitch-switches/1825910-6/1632536",
    "https://www.te.com/en/product-1825910-6.html",
)
# CasualHacker's cable: DigiKey no longer sells it and no archived copy of its page exists, so neither is linked.
CABLE: Part = Part(
    "30-00394", "30-00394", None, None, "https://tensility.s3.us-west-2.amazonaws.com/uploads/pdffiles/30-00394.pdf"
)
PARTS: tuple[Part, ...] = (PAP, SPHD, LED, RESISTOR, SWITCH, CABLE)

# The one spelling of every address on the community pages' sites and on the Internet Archive.
ONE_SPELLING: frozenset[str] = frozenset(
    (
        *WRITE_UP_ADDRESSES,
        NICEGEAR_ARCHIVED,
        SERVICE_MANUAL_ARCHIVED,
        *(part.archived for part in PARTS if part.archived is not None),
        *(part.maker_archived for part in PARTS if part.maker_archived is not None),
    )
)
# The community pages' sites and the web archives. Hosts are compared in lower case.
WATCHED_HOSTS: tuple[str, ...] = (
    "zakon.org",
    "casualhacker.net",
    "letscontrolit.com",
    "web.archive.org",
    "archive.ph",
    "archive.today",
)
# DigiKey's sites, in any country: digikey.com, www.digikey.de, mm.digikey.com, digikey.co.uk.
DIGIKEY_HOST: re.Pattern[str] = re.compile(r"(?:[\w-]+\.)*digikey(?:\.[a-z]{2,3}){1,2}")

# The purchase record's rows of DigiKey parts, by index: the part and the live page its product reference names.
DIGIKEY_ROWS: dict[str, Part] = {"1": PAP, "2": SPHD, "4": SWITCH, "5": LED, "6": RESISTOR, "7": RESISTOR}

# The file names the three community pages' printouts had. No text file may name them, plain or URL-encoded.
WRITE_UP_PRINTOUTS: tuple[str, ...] = (
    "MiniSplitPi — The Mini-Split Raspberry Pi Web Controller.pdf",
    "Connecting to Mitsubishi Heat Pump CN105 _ casualhacker.net.pdf",
    "P093 - Mitsubishi Heat Pump plugin - Let's Control It.pdf",
)
# Wording that described the printouts or cited their pages, compared in lower case with whitespace folded, as whole
# words: a letter, a digit or a hyphen may not touch either end, so "unsaved page" is not "saved page". "Saved copy"
# and "saved page" count only in the forms the printouts were cited in, since a sentence may well speak of the saved
# copy of other projects' code or of a page a form saves: a link labelled "[Saved copy", "saved copy, page", "of the
# saved copy" (as in "page 4 of the saved copy"), "no saved page" and "the saved page has".
RETIRED_PHRASES: tuple[str, ...] = (
    "saved copy, page",
    "[Saved copy",
    "no saved page",
    "no saved pages",
    "the saved page has",
    "saved listing",
    "saved DigiKey",
    "saved LED page",
    "saved MV5754A page",
    "saved write-up",
    "Saved copies of the three",
    "a copy is in docs/references",
    "of the saved copy",
    "printed on 2026-11-18",
    "Everlight's datasheet",
    "MiniSplitPi page 4",
    "Saved reports",
    "saved MiniSplitPi",
    "saved as PDF",
)
PRINTOUT_FOLDER_FINDING: str = "a path in docs/datasheets/"
REFERENCES_FINDING: str = "a path in docs/references/ outside code/"
CASUALHACKER_FINDING: str = "CasualHacker's address without its trailing slash"
# A finding that names a printout's path, which `.gitignore` and the tests that guard the two places may hold.
PRINTOUT_PATH_FINDINGS: frozenset[str] = frozenset((PRINTOUT_FOLDER_FINDING, REFERENCES_FINDING, *WRITE_UP_PRINTOUTS))
MAY_NAME_THE_PRINTOUTS: frozenset[str] = frozenset(
    {".gitignore", "deploy/tests/test_deploy_and_ci.py", "tests/test_licence.py"}
)
# A path into docs/datasheets/: `datasheets/` outside a web address (SparkFun keeps its datasheets under that name),
# or the folder named without its slash. Case does not count.
PRINTOUT_FOLDER: re.Pattern[str] = re.compile(r"datasheets/|\bdocs/datasheets\b", re.IGNORECASE)
# A path to a file or folder directly in docs/references/ other than `code`: `references/` and then a name that is
# not `code` on its own. The folder alone (`docs/references/`) and anything in `code/` are not such paths.
# It counts after `docs/`, after `./` or `../`, or where a path starts, so another site's `.../references/...` does
# not. The name may start with any character but white space, a slash and what closes a code span, a link, a
# quotation or a sentence (a full stop counts as one unless a name goes on after it). Case does not count.
REFERENCES_ENTRY: re.Pattern[str] = re.compile(
    r"(?:(?<![\w.%/-])|(?<=docs/)|(?<=\./))references/(?!code(?![\w.%-]))(?!\.(?![\w.-]))[^\s/`'\")\]>}|,;:!?]",
    re.IGNORECASE,
)
# A private place in Python source: `docs/datasheets` or a path in it, `docs/references` itself, or a path in
# `docs/references` outside `code`. It is written as one string or as strings joined with `/` or `,` (as in
# `REPO_ROOT / "docs" / "datasheets"` and `os.path.join(REPO_ROOT, "docs", "references")`), and further parts may
# follow it. Neither `docs/references/code` nor a path in it is a private place.
_JOINED: str = r"""(?:/|["']\s*[/,]\s*["'])"""
_MORE_PARTS: str = r"""(?:\s*[/,]\s*["'][^"'\n]*["'])*"""
PRIVATE_PLACE_IN_SOURCE: str = (
    r"""["']docs""" + _JOINED + r"""(?:datasheets(?:/[^"'\n]*)?["']"""
    r"""|references/(?!code["'/])[^"'\n]+["']"""
    r"""|references/?["'](?!\s*[/,]\s*["']code["'/]))""" + _MORE_PARTS
)
# A Python expression that lists one of the private places or asks whether it, or a path in it, exists: the place,
# then `.glob(`, `.rglob(`, `.iterdir(`, `.exists(`, `.is_dir(` or `.is_file(`; `os.listdir`, `os.scandir` or
# `os.walk` on the place; or a glob whose pattern starts in a private place. `docs/references/code` and the paths in
# it are not private and may be listed.
LISTS_A_PRIVATE_PLACE: re.Pattern[str] = re.compile(
    PRIVATE_PLACE_IN_SOURCE + r"""(?:\s*\))*\s*\.\s*(?:r?glob|iterdir|exists|is_dir|is_file)\s*\("""
    r"""|\bos\s*\.\s*(?:listdir|scandir|walk)\s*\([^"'()]*(?:\([^"'()]*)?""" + PRIVATE_PLACE_IN_SOURCE + r"""|"""
    r"""\.\s*r?glob\s*\(\s*["']docs/(?:datasheets\b|references/(?!code["'/]))"""
)
CASUALHACKER_WITHOUT_SLASH: re.Pattern[str] = re.compile(r"casualhacker\.net/post/2017-10-24-CN105_Connector(?!/)")

# A web address, and an address on a watched site written without its scheme. Neither runs past a quotation mark,
# a bracket, a parenthesis or white space; punctuation that ends a sentence is taken off afterwards.
# Both ignore case.
WEB_ADDRESS: re.Pattern[str] = re.compile(r"https?://[^\s<>\"'`()\[\]{}|\\^]+", re.IGNORECASE)
BARE_ADDRESS: re.Pattern[str] = re.compile(
    r"(?<![\w./:-])(?:www\.)?"
    r"(?:zakon\.org|casualhacker\.net|letscontrolit\.com|web\.archive\.org|archive\.ph|archive\.today)/"
    r"[^\s<>\"'`()\[\]{}|\\^]*",
    re.IGNORECASE,
)
SENTENCE_END: str = ".,;:!?*"

# Markdown: fenced code blocks, HTML comments and code spans are not links; a link's destination follows `](`; a
# reference definition starts a line, and its destination may follow on the next line; an HTML link or image gives
# its target in `href` or `src`; a destination with a scheme or only a fragment is not a relative link.
FENCE: re.Pattern[str] = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?^ {0,3}\1[`~]*[ \t]*$", re.DOTALL | re.MULTILINE)
HTML_COMMENT: re.Pattern[str] = re.compile(r"<!--.*?-->", re.DOTALL)
CODE_SPAN: re.Pattern[str] = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
REFERENCE_DEFINITION: re.Pattern[str] = re.compile(r"^ {0,3}\[[^\]\n]+\]:[ \t]*\n?[ \t]*(<[^>\n]*>|\S+)", re.MULTILINE)
HTML_TARGET: re.Pattern[str] = re.compile(r"""\b(?:href|src)[ \t]*=[ \t]*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
SCHEME: re.Pattern[str] = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# A CSV cell that is a relative path: it starts with `./`, `../` or `/`, or it holds a `/` and ends in an extension.
PATHLIKE_CELL: re.Pattern[str] = re.compile(r"^[^\s:]*/[^\s:]*\.[A-Za-z0-9]{1,8}$")

# Floors, so that no test passes by finding nothing (on 2026-12-04 the tree had 12 Markdown documents outside the
# third-party copies, 183 relative links in them and 2 relative paths in the CSV files).
DOCUMENTS_AT_LEAST: int = 10
LINKS_AT_LEAST: int = 170
CSV_PATHS_AT_LEAST: int = 2
# The documents that link each write-up's live page today, at least.
LINK_MINISPLITPI: frozenset[str] = frozenset(
    {
        "README.md",
        "THIRD-PARTY-NOTICES.md",
        "docs/README.md",
        "docs/hardware/cn105-wiring.md",
        "docs/references/code/README.md",
        "enclosure/README.md",
    }
)
LINK_CASUALHACKER: frozenset[str] = frozenset(
    {"THIRD-PARTY-NOTICES.md", "docs/README.md", "docs/hardware/cn105-wiring.md"}
)

# Paths of files and whether `.gitignore` keeps them out. Each is checked against git, given a folder that holds only
# a copy of `.gitignore`, and against this file's own reading of `.gitignore`: the two agree on these probes.
IGNORE_PROBES: tuple[tuple[str, bool], ...] = (
    ("docs/datasheets/MV5754A.pdf", True),
    ("docs/datasheets/notes.txt", True),
    ("docs/references/MiniSplitPi — The Mini-Split Raspberry Pi Web Controller.pdf", True),
    ("docs/references/Connecting to Mitsubishi Heat Pump CN105 _ casualhacker.net.pdf", True),
    ("docs/references/P093 - Mitsubishi Heat Pump plugin - Let's Control It.pdf", True),
    ("docs/references/Notes.pdf", True),
    ("docs/references/Notes.PDF", True),
    ("docs/references/MiniSplitPi.webarchive", True),
    ("docs/references/MiniSplitPi.html", True),
    ("docs/references/MiniSplitPi_files/schematics.jpg", True),
    ("docs/references/schematic.png", True),
    ("docs/references/sub/notes.pdf", True),
    ("docs/references/code.pdf", True),
    ("docs/references/notes.md", True),
    ("docs/references/MiniSplitPi.mhtml", True),
    ("docs/references/notes.txt", True),
    ("docs/references/MiniSplitPi.htm", True),
    ("docs/references/code/README.md", False),
    ("docs/references/code/MiniSplitPi/LICENSE", False),
    ("docs/references/code/MQMitsi/mitsi.py", False),
    ("docs/references/code/notes.pdf", False),
    (".env.example", False),
    ("deploy/.env.local", True),
    ("src/ac_control/__pycache__/cli.cpython-314.pyc", True),
    ("logs/agent.log", True),
    ("result.json", True),
    ("enclosure/output/case/case.blend", False),
    ("enclosure/output/case/case.blend1", True),
    ("ac-control-home/units.yaml", True),
    ("examples/ac-control-home/units.yaml", False),
    ("README.md", False),
    ("AGENTS.md", True),
    ("CLAUDE.md", True),
)


@dataclass(frozen=True)
class IgnoreRule:
    """One pattern line of `.gitignore`.

    Attributes:
        parts: The pattern's parts between slashes, without a leading or trailing slash.
        negated: The pattern starts with `!` and takes a path back in.
        anchored: The pattern holds a slash before its end, so it matches from the top folder only.
        folders_only: The pattern ends with a slash, so it matches folders only.

    """

    parts: tuple[str, ...]
    negated: bool
    anchored: bool
    folders_only: bool


def ignore_rules(text: str) -> list[IgnoreRule]:
    """Read the patterns of a `.gitignore` text, in order.

    This is a small reading of the format, enough for the repository's own top-level `.gitignore`: `*`, `?`, `[...]`,
    a leading `!`, a leading or inner `/` and a trailing `/`. It does not read `**` (`.gitignore` uses none, which a
    test checks) or the `.gitignore` files of sub-folders.

    Args:
        text: The file's text.

    Returns:
        One rule for each line that is not blank or a comment.

    """
    rules: list[IgnoreRule] = []
    for line in text.splitlines():
        pattern: str = line.strip()
        if not pattern or pattern.startswith("#"):
            continue
        negated: bool = pattern.startswith("!")
        pattern = pattern.removeprefix("!")
        folders_only: bool = pattern.endswith("/")
        pattern = pattern.rstrip("/")
        rules.append(IgnoreRule(tuple(pattern.lstrip("/").split("/")), negated, "/" in pattern, folders_only))
    return rules


def _last_rule_ignores(parts: tuple[str, ...], rules: list[IgnoreRule], folder: bool) -> bool:
    """Say whether the last pattern that matches one path, as a whole, keeps it out.

    Args:
        parts: The path's parts from the top folder.
        rules: The patterns of `.gitignore`.
        folder: Whether the path is a folder.

    Returns:
        True when the last matching pattern is not negated; False when it is, or when none matches.

    """
    ignored: bool = False
    for rule in rules:
        if rule.folders_only and not folder:
            continue
        if rule.anchored:
            matches: bool = len(parts) == len(rule.parts) and all(map(fnmatchcase, parts, rule.parts))
        else:
            matches = fnmatchcase(parts[-1], rule.parts[0])
        if matches:
            ignored = not rule.negated
    return ignored


def is_ignored(path: str, rules: list[IgnoreRule], folder: bool = False) -> bool:
    """Say whether `.gitignore` keeps a path out, as git judges it, folder by folder from the top.

    The last pattern that matches decides. A folder that is kept out keeps out everything in it, and nothing in it can
    be taken back in. `*` and `?` never match a slash; case counts.

    Args:
        path: A path relative to the repository's top folder.
        rules: The patterns of `.gitignore`.
        folder: Whether the path itself is a folder (patterns that end with `/` match folders only).

    Returns:
        True when the path, or a folder it lies in, is kept out.

    """
    parts: tuple[str, ...] = PurePosixPath(path).parts
    return any(_last_rule_ignores(parts[:end], rules, folder or end < len(parts)) for end in range(1, len(parts) + 1))


def gitignore_rules() -> list[IgnoreRule]:
    """Read the repository's `.gitignore`.

    Returns:
        Its patterns, in order.

    """
    return ignore_rules((REPO_ROOT / ".gitignore").read_text("utf-8"))


def relative_name(path: Path) -> str:
    """Name a file of the repository by its path from the top folder, with forward slashes.

    Args:
        path: The file.

    Returns:
        Its relative path.

    """
    return path.relative_to(REPO_ROOT).as_posix()


def public_tree() -> tuple[frozenset[str], frozenset[str]]:
    """List the repository's files and folders as the licence tests' walker sees them, without the private places.

    Returns:
        The files, and the folders that hold them (the top folder as `.`).

    """
    files: frozenset[str] = frozenset(
        name for name in map(relative_name, repository_files()) if not in_private_place(name)
    )
    folders: set[str] = {"."}
    for name in files:
        folder: str = posixpath.dirname(name)
        while folder:
            folders.add(folder)
            folder = posixpath.dirname(folder)
    return files, frozenset(folders)


def public_text_files() -> list[tuple[str, Path, str]]:
    """List the repository's text files outside the private places, with their text.

    Returns:
        Each file's relative path, its path and its text, in the walker's order.

    """
    return [
        (relative_name(path), path, text) for path, text in text_files() if not in_private_place(relative_name(path))
    ]


def markdown_documents() -> list[tuple[str, str]]:
    """List the repository's own Markdown documents, outside the private places and the third-party copies.

    Returns:
        Each document's relative path and its text.

    """
    return [
        (name, text)
        for name, path, text in public_text_files()
        if path.suffix == ".md" and not name.startswith(THIRD_PARTY_COPIES)
    ]


def _blank(text: str, pattern: re.Pattern[str]) -> str:
    """Replace each match of a pattern with spaces, keeping its line breaks.

    Args:
        text: The text.
        pattern: What to blank.

    Returns:
        The text with every match blanked.

    """
    return pattern.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)


def _destination(prose: str, start: int) -> str | None:
    """Read a link destination that starts right after `](`, with an optional title and the closing parenthesis.

    Args:
        prose: The Markdown text, code and comments blanked.
        start: Where the destination starts.

    Returns:
        The destination without `<>` or title, or None when no closing parenthesis follows.

    """
    index: int = start
    while index < len(prose) and prose[index] in " \t\n":
        index += 1
    if prose.startswith("<", index):
        close: int = prose.find(">", index)
        if close < 0 or "\n" in prose[index:close]:
            return None
        destination: str = prose[index + 1 : close]
        index = close + 1
    else:
        depth: int = 0
        begin: int = index
        while index < len(prose) and prose[index] not in " \t\n" and (prose[index] != ")" or depth > 0):
            depth += {"(": 1, ")": -1}.get(prose[index], 0)
            index += 1
        destination = prose[begin:index]
    title: re.Match[str] | None = re.compile(r"\s*(?:\"[^\"]*\"|'[^']*'|\([^)]*\))?\s*\)").match(prose, index)
    return destination if title is not None else None


def relative_link_targets(markdown: str) -> list[str]:
    """List the relative link targets of a Markdown text: links, images, reference definitions and HTML links.

    Fenced code blocks, HTML comments and code spans are left out. A target with a scheme (`https:`, `mailto:`) or
    that is only a `#fragment` is not relative.

    Args:
        markdown: The text.

    Returns:
        Each relative target as written, in order: inline links first, then reference definitions, then the `href`
        and `src` of HTML links and images.

    """
    prose: str = _blank(_blank(_blank(markdown, FENCE), HTML_COMMENT), CODE_SPAN)
    targets: list[str] = []
    for match in re.finditer(r"\]\(", prose):
        destination: str | None = _destination(prose, match.end())
        if destination is not None:
            targets.append(destination)
    for match in REFERENCE_DEFINITION.finditer(prose):
        targets.append(match.group(1).removeprefix("<").removesuffix(">"))
    for match in HTML_TARGET.finditer(prose):
        targets.append(match.group(1) if match.group(1) is not None else match.group(2))
    return [target for target in targets if target and not SCHEME.match(target) and not target.startswith("#")]


def csv_relative_paths(text: str) -> list[str]:
    """List the cells of a CSV text that are relative paths.

    Args:
        text: The CSV file's text.

    Returns:
        Each such cell, in order.

    """
    paths: list[str] = []
    for row in csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline="")):
        for cell in (value.strip() for value in row):
            if not cell or SCHEME.match(cell) or " " in cell:
                continue
            if cell.startswith(("./", "../", "/")) or PATHLIKE_CELL.match(cell):
                paths.append(cell)
    return paths


def resolve(folder: str, target: str) -> str | None:
    """Resolve a relative target, written in a file of a folder, to a path from the repository's top folder.

    The `#fragment` and `?query` are dropped and the rest is URL-decoded; a leading `/` means the top folder.

    Args:
        folder: The linking file's folder, relative to the top folder (empty for the top folder).
        target: The target as written.

    Returns:
        The normalised path, or None when the target is only a fragment.

    """
    path: str = unquote(target.split("#", 1)[0].split("?", 1)[0])
    if not path:
        return None
    if path.startswith("/"):
        return posixpath.normpath(path.lstrip("/"))
    return posixpath.normpath(posixpath.join(folder, path))


def unresolved_reason(path: str, tree: tuple[frozenset[str], frozenset[str]], rules: list[IgnoreRule]) -> str | None:
    """Say why a resolved link target is not a place of the repository a reader can open, if it is not.

    The private places are judged by the path alone, before anything is looked up, so a printout on disk changes
    nothing.

    Args:
        path: The resolved path.
        tree: The repository's files and folders, from `public_tree`.
        rules: The patterns of `.gitignore`.

    Returns:
        The reason, or None when the target is a file or folder of the repository.

    """
    files, folders = tree
    if path == ".." or path.startswith("../"):
        return "outside the repository"
    if in_private_place(path):
        return "where only private printouts are kept"
    if is_ignored(path, rules, folder=path in folders):
        return "in a place .gitignore keeps out"
    if path not in files and path not in folders:
        return "not a file or folder of the repository"
    return None


def _whole_words(phrase: str) -> re.Pattern[str]:
    """Make the search for a retired phrase, in lower case, that no letter, digit or hyphen touches at either end.

    Args:
        phrase: The phrase.

    Returns:
        The pattern.

    """
    return re.compile(r"(?<![\w-])" + re.escape(phrase.lower()) + r"(?![\w-])")


def retired_findings(text: str) -> list[str]:
    """Find paths in the private places, the retired wording and CasualHacker's address without its slash in a text.

    Whitespace is folded, so a phrase wrapped over two lines is found; phrases and file names are compared in lower
    case, the file names also after URL-decoding. Paths are looked for outside web addresses.

    Args:
        text: The text.

    Returns:
        The retired phrases found, in their order, then the printouts' names, then the path findings, then the short
        address.

    """
    folded: str = " ".join(text.split())
    lowered: str = folded.lower()
    decoded: str = unquote(folded).lower()
    outside_addresses: str = WEB_ADDRESS.sub(" ", folded)
    found: list[str] = [phrase for phrase in RETIRED_PHRASES if _whole_words(phrase).search(lowered)]
    found += [name for name in WRITE_UP_PRINTOUTS if name.lower() in decoded]
    if PRINTOUT_FOLDER.search(outside_addresses):
        found.append(PRINTOUT_FOLDER_FINDING)
    if REFERENCES_ENTRY.search(outside_addresses):
        found.append(REFERENCES_FINDING)
    if CASUALHACKER_WITHOUT_SLASH.search(folded):
        found.append(CASUALHACKER_FINDING)
    return found


def python_text(source: str) -> str:
    """Return the string constants and comments of a Python source, so that an address split over lines is whole.

    Implicitly joined string literals are one constant. A source that does not parse is returned as it is.

    Args:
        source: The Python source.

    Returns:
        Its string constants and comments, one per line.

    """
    try:
        tree: ast.Module = ast.parse(source)
    except SyntaxError:
        return source
    strings: list[str] = [
        node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    comments: list[str] = [
        token.string
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    ]
    return "\n".join(strings + comments)


def file_findings(path: Path, text: str) -> list[str]:
    r"""Find the retired paths and wording in a file: in its text and, in a Python file, in its strings and comments.

    Python writes an apostrophe inside a quoted string as `\'` and joins string literals that stand side by side, so
    there a phrase can be whole only in the strings' values.

    Args:
        path: The file.
        text: Its text.

    Returns:
        The findings in the text, then those that only the strings and comments of a Python file show.

    """
    findings: list[str] = retired_findings(text)
    if path.suffix == ".py":
        findings += [finding for finding in retired_findings(python_text(text)) if finding not in findings]
    return findings


def web_addresses(text: str) -> list[str]:
    """List the web addresses of a text, with sentence punctuation taken off their ends.

    Args:
        text: The text.

    Returns:
        Each address, in order.

    """
    return [match.group(0).rstrip(SENTENCE_END) for match in WEB_ADDRESS.finditer(text)]


def watched_addresses(text: str) -> list[str]:
    """List the addresses of a text on the community pages' sites and on the web archives, in any case.

    An address written without its scheme is given `https://`.

    Args:
        text: The text.

    Returns:
        The addresses with a scheme, in order, then those without.

    """
    found: list[str] = []
    for address in web_addresses(text):
        host: str = (urlsplit(address).hostname or "").lower()
        if any(host == site or host.endswith(f".{site}") for site in WATCHED_HOSTS):
            found.append(address)
    found += [f"https://{match.group(0).rstrip(SENTENCE_END)}" for match in BARE_ADDRESS.finditer(text)]
    return found


def dead_hosts_linked(text: str) -> list[str]:
    """List the dead hosts that a text's web addresses are on, in any case, one entry for each address.

    An address written without its scheme counts too, unless it stands inside another address.

    Args:
        text: The text.

    Returns:
        The dead host of each address with a scheme, in order, then that of each address without one.

    """
    found: list[str] = []
    for address in web_addresses(text):
        host: str = (urlsplit(address).hostname or "").lower()
        found += [dead for dead in DEAD_HOSTS if host == dead or host.endswith(f".{dead}")]
    found += [match.group(1).lower() for match in DEAD_HOST_WITHOUT_SCHEME.finditer(text)]
    return found


def service_manual_addresses(text: str) -> list[str]:
    """List a text's web addresses of the service manual OBH732D: on the host of the copy that answers, or by number.

    Args:
        text: The text.

    Returns:
        Each such address, in order, in any scheme and any case.

    """
    return [address for address in web_addresses(text) if any(mark in address.lower() for mark in SERVICE_MANUAL_MARKS)]


def digikey_part_addresses(text: str) -> list[tuple[str, Part]]:
    """List the addresses of a text on any of DigiKey's sites that name one of the six parts.

    A part is named when its token is in the address's path or query, in any case, and no letter or digit follows it
    (`CFR-25JB-52-1K5` is another part than `CFR-25JB-52-1K`).

    Args:
        text: The text.

    Returns:
        Each such address with the part it names, in order.

    """
    found: list[tuple[str, Part]] = []
    for address in web_addresses(text):
        split: SplitResult = urlsplit(address)
        if DIGIKEY_HOST.fullmatch((split.hostname or "").lower()) is None:
            continue
        searched: str = f"{split.path}?{split.query}".lower()
        found += [
            (address, part)
            for part in PARTS
            if re.search(re.escape(part.token.lower()) + r"(?![a-z0-9])", searched) is not None
        ]
    return found


def links_live_page(text: str, live: str) -> bool:
    """Say whether a text gives a write-up's live address itself, not only inside the address of its archived copy.

    An archived copy's address holds the live address right after a slash (`.../web/20251001223937/https://...`), so
    the live address counts only where no slash comes right before it.

    Args:
        text: The text.
        live: The write-up's live address.

    Returns:
        True when the live address stands on its own somewhere in the text.

    """
    return re.search(r"(?<!/)" + re.escape(live), text) is not None


def scanned_text(path: Path, text: str) -> str:
    """Return what to search for addresses in a file: a Python file's strings and comments, any other file's text.

    Args:
        path: The file.
        text: Its text.

    Returns:
        The text to search.

    """
    return python_text(text) if path.suffix == ".py" else text


def sources_section() -> str:
    """Return the "Sources" section of `docs/README.md`, from its heading to the next `## ` heading.

    Returns:
        The section's text, heading included.

    """
    text: str = DOCS_README.read_text("utf-8")
    start: int = text.index("\n## Sources\n") + 1
    end: int = text.find("\n## ", start)
    return text[start:] if end == -1 else text[start:end]


def read_csv(name: str) -> list[dict[str, str]]:
    """Read one of the two CSV files.

    Args:
        name: Its path from the repository's top folder.

    Returns:
        Its records, keyed by the header.

    """
    with (REPO_ROOT / name).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def git_environment() -> dict[str, str]:
    """Return this process's environment without git's own variables (`GIT_DIR`, `GIT_CONFIG_COUNT` and the like).

    Returns:
        The environment for a git command whose answer must not depend on how the caller's git is set up.

    """
    return {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}


def find_git() -> str:
    """Find git, or skip the test that needs it, or fail it where the `CI` variable is set.

    GitHub sets `CI` on every runner, so a runner without git cannot turn the checks that need it into quiet skips.

    Returns:
        The git executable.

    """
    executable: str | None = shutil.which("git")
    if executable is None:
        if os.environ.get("CI"):
            pytest.fail("git is not installed, and CI needs it for this test")
        pytest.skip("git is not installed")
    return executable


@pytest.fixture(scope="module")
def git_executable() -> str:
    """Find git, or skip (fail in CI).

    Returns:
        The git executable.

    """
    return find_git()


@pytest.mark.parametrize(
    ("ci", "outcome", "message"),
    [
        ("true", pytest.fail.Exception, "git is not installed, and CI needs it for this test"),
        (None, pytest.skip.Exception, "git is not installed"),
    ],
    ids=["ci", "workstation"],
)
def test_a_missing_git_fails_in_ci_and_skips_elsewhere(
    ci: str | None, outcome: type[BaseException], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without git on the path, the tests that need it fail where `CI` is set and are skipped elsewhere.

    Args:
        ci: The value of the `CI` variable, or None when it is not set.
        outcome: What the test that needs git ends with: a failure or a skip.
        message: The reason it gives.
        monkeypatch: Hides git and sets or clears `CI`.

    """
    monkeypatch.setattr(shutil, "which", lambda *_args, **_kwargs: None)
    if ci is None:
        monkeypatch.delenv("CI", raising=False)
    else:
        monkeypatch.setenv("CI", ci)
    # Catch every outcome here, so that a skip where a failure is expected cannot end this test as a skip.
    with pytest.raises(BaseException) as raised:
        find_git()
    assert type(raised.value) is outcome
    assert str(raised.value) == message


@pytest.fixture(scope="module")
def git(git_executable: str) -> str:
    """Check that the repository is a git work tree, or skip.

    Args:
        git_executable: The git executable.

    Returns:
        The git executable.

    """
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("not a git work tree")
    probe: subprocess.CompletedProcess[str] = subprocess.run(  # nosec B603
        [git_executable, "-C", str(REPO_ROOT), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        pytest.skip("not a git work tree")
    return git_executable


@pytest.fixture(scope="module")
def gitignore_alone(git_executable: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Make a new git repository, without git's templates, that holds only a copy of `.gitignore`.

    Args:
        git_executable: The git executable.
        tmp_path_factory: pytest's temporary folder factory.

    Returns:
        The repository's folder.

    """
    folder: Path = tmp_path_factory.mktemp("gitignore-alone")
    subprocess.run(  # nosec B603
        [git_executable, "init", "-q", "--template=", str(folder)],
        capture_output=True,
        timeout=30,
        check=True,
        env=git_environment(),
    )
    shutil.copyfile(REPO_ROOT / ".gitignore", folder / ".gitignore")
    return folder


def test_git_tracks_no_printout_no_pdf_but_the_two_generated_ones_and_none_of_the_files_taken_out(git: str) -> None:
    """`git ls-files` lists nothing in the private places, two PDFs, and none of the files taken out of the tree.

    Nothing in `docs/datasheets/`, nothing in `docs/references/` outside `code/`, and no PDF but the guide and the
    bill of materials. Nor any of the files taken out of the tree, which a working folder may still hold untracked:
    the AGPL text's old place, the starter's `.sops.yaml` and the superseded shell's four outputs, and nothing in a
    top-level `LICENSES/` folder. This is the one test that asks this checkout's git; the others give the same result
    with those files on disk.

    Args:
        git: The git executable.

    """
    listed: subprocess.CompletedProcess[bytes] = subprocess.run(  # nosec B603
        [git, "-C", str(REPO_ROOT), "ls-files", "-z"], capture_output=True, timeout=30, check=True
    )
    tracked: list[str] = [name for name in listed.stdout.decode("utf-8").split("\0") if name]
    assert len(tracked) > 100, "git ls-files listed too few files: check that REPO_ROOT is the repository's top folder."
    assert [name for name in tracked if name.startswith("docs/datasheets/")] == [], (
        "Nothing in docs/datasheets/ may be tracked: link the part's pages under 'Sources' in docs/README.md instead."
    )
    assert [
        name for name in tracked if name.startswith("docs/references/") and not name.startswith("docs/references/code/")
    ] == [], "Only docs/references/code/ is tracked in docs/references/: link a web page, do not add a copy of it."
    assert [name for name in tracked if name.startswith("docs/references/code/")] != [], (
        "docs/references/code/ must stay tracked: check .gitignore and git add the folder."
    )
    assert sorted(name for name in tracked if name.lower().endswith(".pdf")) == GENERATED_PDFS, (
        "The only PDFs of the repository are the guide and the bill of materials, both generated."
    )
    assert [name for name in tracked if name in TAKEN_OUT_OF_THE_TREE] == [], (
        "A file taken out of the tree is tracked again: see TAKEN_OUT_OF_THE_TREE."
    )
    assert [name for name in tracked if name.startswith("LICENSES/")] == [], (
        "No top-level LICENSES/ folder: GitHub's licence detector would read it as a second licence."
    )


@pytest.mark.parametrize(("path", "ignored"), IGNORE_PROBES)
def test_git_keeps_out_each_probe_as_expected(
    git_executable: str, gitignore_alone: Path, path: str, ignored: bool
) -> None:
    """Git itself keeps out each probe path, or not, as expected (`git check-ignore --no-index`).

    Git runs in a folder that holds only a copy of `.gitignore`, with no global ignore file and with case counting, so
    that neither the caller's git settings nor this checkout's `.git` (or its absence) changes the answer.

    Args:
        git_executable: The git executable.
        gitignore_alone: The folder that holds only `.gitignore`.
        path: The probe path.
        ignored: Whether `.gitignore` keeps it out.

    """
    result: subprocess.CompletedProcess[str] = subprocess.run(  # nosec B603
        [
            git_executable,
            "-C",
            str(gitignore_alone),
            "-c",
            "core.excludesFile=/dev/null",
            "-c",
            "core.ignoreCase=false",
            "check-ignore",
            "-q",
            "--no-index",
            path,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=git_environment(),
    )
    assert result.returncode == (0 if ignored else 1), (
        f"git {'keeps in' if ignored else 'keeps out'} {path}: change .gitignore or the probe. {result.stderr}"
    )


@pytest.mark.parametrize(("path", "ignored"), IGNORE_PROBES)
def test_this_reading_of_gitignore_judges_each_probe_as_expected(path: str, ignored: bool) -> None:
    """The reading of `.gitignore` in this file, which the link test uses, judges each probe as git does.

    Args:
        path: The probe path.
        ignored: Whether `.gitignore` keeps it out.

    """
    assert is_ignored(path, gitignore_rules()) is ignored, (
        f"This file's reading of .gitignore and git disagree on {path}: fix ignore_rules or is_ignored."
    )


@pytest.mark.parametrize(
    ("gitignore", "path", "folder", "ignored"),
    [
        ("logs/\n", "logs/agent.log", False, True),
        ("logs/\n", "src/logs", False, False),
        ("logs/\n", "src/logs", True, True),
        ("/docs/datasheets/\n", "docs/datasheets", False, False),
        ("/docs/datasheets/\n!/docs/datasheets/keep.md\n", "docs/datasheets/keep.md", False, True),
        ("/docs/references/*\n!/docs/references/code/\n", "docs/references/code", True, False),
        ("/docs/references/*\n!/docs/references/code/\n", "docs/references/code", False, True),
        ("/docs/references/*\n!/docs/references/code/\n", "docs/references/code/x.pdf", False, False),
        ("*.pdf\n", "docs/Notes.PDF", False, False),
        ("dist/\n", "dist", True, True),
    ],
)
def test_this_reading_of_gitignore_follows_gits_rules_for_folders(
    gitignore: str, path: str, folder: bool, ignored: bool
) -> None:
    """A pattern ending in `/` matches folders only, a kept-out folder takes nothing back in, and case counts.

    Args:
        gitignore: The text of a `.gitignore`.
        path: A path.
        folder: Whether the path is a folder.
        ignored: Whether git keeps it out.

    """
    assert is_ignored(path, ignore_rules(gitignore), folder=folder) is ignored


def test_gitignore_uses_only_what_this_reading_of_it_understands() -> None:
    """`.gitignore` uses no `**`, which this file's reading of it does not understand."""
    patterns: list[str] = [
        line.strip()
        for line in (REPO_ROOT / ".gitignore").read_text("utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert len(patterns) > 20, "Too few patterns read from .gitignore: check that it is the repository's own."
    assert [pattern for pattern in patterns if "**" in pattern] == [], (
        "This file's reading of .gitignore does not understand **: teach ignore_rules and is_ignored, or write the "
        "pattern without it."
    )


def test_the_tree_on_disk_holds_no_pdf_but_the_two_generated_ones() -> None:
    """Leaving out the two private places and what the walker leaves out, the only PDFs are the guide and the BOM."""
    files, _ = public_tree()
    assert len(files) > 100, "The walker found too few files: check repository_files in tests/test_licence.py."
    assert sorted(name for name in files if name.lower().endswith(".pdf")) == GENERATED_PDFS, (
        "A PDF outside docs/datasheets/ and docs/references/: keep a copy of a web page only in those private places, "
        "and link the page."
    )


@pytest.mark.parametrize(
    ("markdown", "targets"),
    [
        ('[a](./x.md) and ![b](../y.png "title") and [c](z.md (title))', ["./x.md", "../y.png", "z.md"]),
        ("[a](<docs/a b.md>) and [b](./f(1).md#part)", ["docs/a b.md", "./f(1).md#part"]),
        ("[a](https://example.com/x) [b](#anchor) [c](mailto:someone@example.invalid)", []),
        ("```text\n[a](./fenced.md)\n```\n`[b](./span.md)` <!-- [c](./comment.md) -->", []),
        ("~~~\n[a](./fenced.md)\n~~~\nText.", []),
        ('Text.\n\n[ref]: ./defined.md "Title"\n[other]: <./angle.md>', ["./defined.md", "./angle.md"]),
        ("[a](./x.md\nwith a line break)", []),
        ("[notes]:\n    ./next-line.md\n", ["./next-line.md"]),
        ('<a href="./page.md">a</a> and <img src=\'../pic.png\' alt="">', ["./page.md", "../pic.png"]),
        ('<a href="https://example.com/">a</a> <a href="#top">b</a> `<a href="./code.md">`', []),
    ],
)
def test_the_link_reader_finds_relative_targets_and_nothing_else(markdown: str, targets: list[str]) -> None:
    """Links, images, reference definitions and HTML links count; addresses, fragments, code and comments do not.

    Args:
        markdown: A Markdown text.
        targets: The relative targets it holds, as written.

    """
    assert relative_link_targets(markdown) == targets


@pytest.mark.parametrize(
    ("folder", "target", "path"),
    [
        ("docs", "../README.md#licence", "README.md"),
        (
            "docs/hardware",
            "../references/MiniSplitPi%20%E2%80%94%20x.pdf#page=4",
            "docs/references/MiniSplitPi — x.pdf",
        ),
        ("", "/docs/README.md?plain=1", "docs/README.md"),
        ("docs/bom", "../../enclosure/output/case/case_base.stl", "enclosure/output/case/case_base.stl"),
        ("docs", "#sources", None),
    ],
)
def test_a_target_resolves_from_its_files_folder(folder: str, target: str, path: str | None) -> None:
    """A target is decoded and joined to its file's folder; `/` starts at the top; a fragment alone is no path.

    Args:
        folder: The linking file's folder.
        target: The target as written.
        path: Where it resolves to.

    """
    assert resolve(folder, target) == path


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("docs/datasheets/MV5754A.pdf", "where only private printouts are kept"),
        ("docs/datasheets", "where only private printouts are kept"),
        (
            "docs/references/MiniSplitPi — The Mini-Split Raspberry Pi Web Controller.pdf",
            "where only private printouts are kept",
        ),
        ("../outside.md", "outside the repository"),
        ("result.json", "in a place .gitignore keeps out"),
        ("docs/missing.md", "not a file or folder of the repository"),
        ("docs/references/MiniSplitPi.html", "where only private printouts are kept"),
        ("docs/references/sub/notes.md", "where only private printouts are kept"),
        ("docs/README.md", None),
        ("docs/references", None),
        ("docs/references/code", None),
        ("docs/references/code/README.md", None),
        (".", None),
    ],
)
def test_a_resolved_target_is_judged_by_its_place_first(path: str, reason: str | None) -> None:
    """A private place fails whatever lies on disk; then `.gitignore`; then the target must be in the tree.

    Args:
        path: A resolved target.
        reason: Why it does not resolve, or None.

    """
    assert unresolved_reason(path, public_tree(), gitignore_rules()) == reason


def test_every_relative_link_of_the_markdown_documents_resolves() -> None:
    """Each relative link of the project's Markdown documents opens a file or folder of the repository.

    None may point outside the repository, into a private place or into a place `.gitignore` keeps out, whether or
    not something lies there on disk. The third-party copies under `docs/references/code/` keep their own links.

    """
    tree: tuple[frozenset[str], frozenset[str]] = public_tree()
    rules: list[IgnoreRule] = gitignore_rules()
    documents: list[tuple[str, str]] = markdown_documents()
    checked: int = 0
    broken: list[str] = []
    for name, text in documents:
        for target in relative_link_targets(text):
            path: str | None = resolve(posixpath.dirname(name), target)
            if path is None:
                continue
            checked += 1
            reason: str | None = unresolved_reason(path, tree, rules)
            if reason is not None:
                broken.append(f"{name}: {target} -> {path}: {reason}")
    assert len(documents) >= DOCUMENTS_AT_LEAST, (
        "Too few Markdown documents found: check markdown_documents here and repository_files in tests/test_licence.py."
    )
    assert checked >= LINKS_AT_LEAST, "The link reader found too few links: check relative_link_targets."
    assert broken == [], (
        "Each relative link must open a file or folder of the repository: fix the link, or link the web page instead "
        "of a private copy."
    )


def test_the_csv_reader_takes_relative_paths_and_nothing_else() -> None:
    """A cell is a relative path when it starts with `./`, `../` or `/`, or holds a slash and ends in an extension."""
    text: str = (
        '\ufeff"Link","Other"\n"../../enclosure/x.stl","https://example.com/y.pdf"\n"1/4 W","./b.md"\n'
        '"no-slash.txt","/docs"\n"",""\n'
    )
    assert csv_relative_paths(text) == ["../../enclosure/x.stl", "./b.md", "/docs"]


def test_every_relative_path_in_the_two_csv_files_resolves() -> None:
    """Each relative path in the bill of materials and the purchase record opens a file or folder of the repository."""
    tree: tuple[frozenset[str], frozenset[str]] = public_tree()
    rules: list[IgnoreRule] = gitignore_rules()
    checked: int = 0
    broken: list[str] = []
    for name in CSV_FILES:
        for target in csv_relative_paths((REPO_ROOT / name).read_text("utf-8")):
            path: str | None = resolve(posixpath.dirname(name), target)
            checked += 1
            reason: str | None = "no path" if path is None else unresolved_reason(path, tree, rules)
            if reason is not None:
                broken.append(f"{name}: {target} -> {path}: {reason}")
    assert checked >= CSV_PATHS_AT_LEAST, "The CSV reader found too few relative paths: check csv_relative_paths."
    assert broken == [], "Each relative path in the CSV files must name a file or folder of the repository."


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("[MiniSplitPi, saved\n  copy, page 4](x)", ["saved copy, page"]),
        ("[Saved copy](x) of the write-up", ["[Saved copy"]),
        ("[SAVED COPY, PAGE 4](x)", ["saved copy, page", "[Saved copy"]),
        ("the saved page has no soldering limits", ["the saved page has"]),
        ("which has no saved page: [the maker's drawing](x)", ["no saved page"]),
        ("have no saved pages: [Adafruit 4739](x)", ["no saved pages"]),
        ("page 4 of the saved copy", ["of the saved copy"]),
        ("DigiKey's listing (the saved listing)", ["saved listing"]),
        ("The row and the saved DigiKey listing stay", ["saved DigiKey"]),
        ("(the saved LED page has no soldering limits)", ["saved LED page"]),
        ("The saved MV5754A page is DigiKey's listing", ["saved MV5754A page"]),
        ("a saved write-up", ["saved write-up"]),
        ("Saved copies of the three community write-ups", ["Saved copies of the three"]),
        ("write-up (a copy is in\ndocs/references), so", ["a copy is in docs/references"]),
        ("(page 4 of the saved copy)", ["of the saved copy"]),
        ("printed on 2026-11-18 with the footer", ["printed on 2026-11-18"]),
        ("Everlight's datasheet: cathode long", ["Everlight's datasheet"]),
        ("One net of the circuit (MiniSplitPi page 4).", ["MiniSplitPi page 4"]),
        ("## Saved reports and references", ["Saved reports"]),
        (
            "│   ├── references/      # saved MiniSplitPi, CasualHacker and Let's Control It write-ups",
            ["saved MiniSplitPi"],
        ),
        ("Six DigiKey product pages, saved as PDF on 2024-04-19", ["saved as PDF"]),
        ("Redirect back to the unsaved page after a POST.", []),
        ("The tests run the saved copy of `mitsi.py` in `docs/references/code/` as an oracle.", []),
        ("keep that saved copy until the new version runs", []),
        ("# Redirect back to the saved page after a POST.", []),
        ("THE SAVED COPY SHOWS IT.", []),
        ("A pre-saved listing, not saved as PDFs.", []),
        (
            "`docs/references/MiniSplitPi — The Mini-Split Raspberry Pi Web Controller.pdf`",
            [WRITE_UP_PRINTOUTS[0], REFERENCES_FINDING],
        ),
        (
            "(./references/MiniSplitPi%20%E2%80%94%20The%20Mini-Split%20Raspberry%20Pi%20Web%20Controller.pdf#page=4)",
            [WRITE_UP_PRINTOUTS[0], REFERENCES_FINDING],
        ),
        ("Connecting to Mitsubishi Heat Pump\nCN105 _ casualhacker.net.pdf", [WRITE_UP_PRINTOUTS[1]]),
        ("Connecting%20to%20Mitsubishi%20Heat%20Pump%20CN105%20_%20casualhacker.net.pdf", [WRITE_UP_PRINTOUTS[1]]),
        ("P093 - Mitsubishi Heat Pump plugin - Let's Control It.pdf", [WRITE_UP_PRINTOUTS[2]]),
        ("P093%20-%20Mitsubishi%20Heat%20Pump%20plugin%20-%20Let%27s%20Control%20It.pdf", [WRITE_UP_PRINTOUTS[2]]),
        ("[`MV5754A.pdf`](../datasheets/MV5754A.pdf)", [PRINTOUT_FOLDER_FINDING]),
        ("kept in docs/datasheets for reference", [PRINTOUT_FOLDER_FINDING]),
        ("Docs/Datasheets/MV5754A.pdf", [PRINTOUT_FOLDER_FINDING]),
        ("docs/references/(old) MiniSplitPi.pdf", [REFERENCES_FINDING]),
        ("DOCS/REFERENCES/MiniSplitPi.pdf", [REFERENCES_FINDING]),
        ("`docs/references/.DS_Store`", [REFERENCES_FINDING]),
        ("Keep them in docs/references/, beside code/.", []),
        ("Copies stay in docs/references/. The code is in `Docs/References/code/README.md`.", []),
        ("`docs/references/minisplitpi-schematic.pdf`", [REFERENCES_FINDING]),
        ('SCHEMATIC: str = "docs/references/minisplitpi-schematic.pdf"', [REFERENCES_FINDING]),
        ('<a href="./references/MiniSplitPi.html">the write-up</a>', [REFERENCES_FINDING]),
        ("source: docs/references/MiniSplitPi.webarchive", [REFERENCES_FINDING]),
        ("![schematic](../references/MiniSplitPi_files/schematics.jpg)", [REFERENCES_FINDING]),
        ("kept in docs/references/sub/ for reference", [REFERENCES_FINDING]),
        ("`docs/references/code.pdf`", [REFERENCES_FINDING]),
        ("[`docs/references/`](docs/references/) holds other projects' code", []),
        ("`docs/references/code/README.md` and docs/references/code/MiniSplitPi/LICENSE", []),
        ("[the code README](../references/code/README.md) and the folder docs/references", []),
        ("https://github.com/someone/project/blob/main/docs/references/notes.pdf", []),
        ("github.com/someone/project/references/notes.pdf", []),
        ("<https://casualhacker.net/post/2017-10-24-CN105_Connector>", [CASUALHACKER_FINDING]),
        ("[schematic](https://cdn.sparkfun.com/datasheets/BreakoutBoards/Logic_Level_Bidirectional.pdf)", []),
        ("the product pages and the makers' datasheets, which", []),
        (f"[CasualHacker's post]({CASUALHACKER})", []),
        ("holds saved copies of other projects' code", []),
        ("apart from the saved copies and the port named above", []),
        ('The datasheet DigiKey links: "cathode long as MV5X5X".', []),
    ],
)
def test_each_retired_phrase_and_path_is_found_and_ordinary_prose_is_not(text: str, found: list[str]) -> None:
    """Each phrase, each printout's name (plain and URL-encoded), each kind of path and the short address are found.

    Args:
        text: A probe text.
        found: What the search must report for it.

    """
    assert retired_findings(text) == found


def test_no_text_file_names_a_printout_or_keeps_the_wording_that_described_them() -> None:
    """No text file names a path in `docs/datasheets/` or a community page's printout, or keeps the retired wording.

    `.gitignore` and the two tests that guard the private places may name the places; nothing may keep the wording
    or CasualHacker's address without its slash. This file holds all of it and is left out; the probes above show
    that the search finds each item.

    """
    checked: int = 0
    found: list[str] = []
    for name, path, text in public_text_files():
        if path == THIS_FILE:
            continue
        checked += 1
        found += [
            f"{name}: {finding}"
            for finding in file_findings(path, text)
            if not (name in MAY_NAME_THE_PRINTOUTS and finding in PRINTOUT_PATH_FINDINGS)
        ]
    assert checked > 100, "The walker found too few text files: check repository_files in tests/test_licence.py."
    assert found == [], (
        "Wording or paths of private copies of web pages: link the pages listed under 'Sources' in docs/README.md "
        "instead, and give a locator a reader of the live page can use. If the words mean something else, reword "
        "them: the phrases are RETIRED_PHRASES in tests/test_sources.py."
    )


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("LED_LEAD_SOURCE: str = 'Everlight\\'s datasheet: \"cathode long as MV5X5X\".'\n", ["Everlight's datasheet"]),
        (
            'NOTE: str = (\n    "Laid out like it (a copy is in "\n    "docs/references), so look at both."\n)\n',
            ["a copy is in docs/references"],
        ),
        ("# Height from the saved LED page.\nHEIGHT: float = 8.89\n", ["saved LED page"]),
        ('SOURCE: str = "The datasheet DigiKey links."\n', []),
    ],
)
def test_a_python_file_is_also_searched_in_its_strings_and_comments(source: str, found: list[str]) -> None:
    """An escaped apostrophe or a phrase split over joined string literals is found in a Python file.

    Args:
        source: A Python source.
        found: What the search must report for it.

    """
    assert file_findings(Path("probe.py"), source) == found


@pytest.mark.parametrize(
    ("source", "lists"),
    [
        ('(REPO_ROOT / "docs/datasheets").glob("*.pdf")', True),
        ('(REPO_ROOT / "docs/references").glob("*.pdf")', True),
        ('(REPO_ROOT / "docs" / "datasheets").glob("*.pdf")', True),
        ("(REPO_ROOT / 'docs' / 'references').iterdir()", True),
        ('(REPO_ROOT / "docs/datasheets/").exists()', True),
        ('(REPO_ROOT / "docs/references")\n    .is_dir()', True),
        ('(REPO_ROOT / "docs" / "datasheets").is_file()', True),
        ('(REPO_ROOT / "docs" / "references").rglob("*")', True),
        ('REPO_ROOT.glob("docs/references/*.pdf")', True),
        ('REPO_ROOT.rglob("docs/datasheets/*")', True),
        ('(REPO_ROOT / "docs/references/code").iterdir()', False),
        ('REPO_ROOT / "docs" / "references" / "code" / "README.md"', False),
        ('REPO_ROOT.glob("docs/references/code/*")', False),
        ('(REPO_ROOT / "docs/hardware").glob("*.pdf")', False),
        ('(REPO_ROOT / "docs/references/code/README.md").exists()', False),
        ('assert not (REPO_ROOT / "docs/datasheets/MV5754A.pdf").is_file()', True),
        (
            '@pytest.mark.skipif(not (REPO_ROOT / "docs" / "datasheets" / "MV5754A.pdf").exists(), reason="no copy")',
            True,
        ),
        ('(REPO_ROOT / "docs" / "references" / "MiniSplitPi.html").exists()', True),
        ('(REPO_ROOT / "docs/references" / "P093-thread.html").is_file()', True),
        ('(REPO_ROOT / "docs/references/code.pdf").exists()', True),
        ('Path(REPO_ROOT, "docs", "datasheets").is_dir()', True),
        ('os.listdir(REPO_ROOT / "docs" / "references")', True),
        ('os.scandir("docs/datasheets")', True),
        ('for folder, dirs, files in os.walk(REPO_ROOT / "docs/references"):', True),
        ('os.walk(\n    os.path.join(REPO_ROOT, "docs", "datasheets")\n)', True),
        ('(REPO_ROOT / "docs" / "references" / "code" / "README.md").exists()', False),
        ('(REPO_ROOT / "docs/references/code/MiniSplitPi/LICENSE").is_file()', False),
        ('(REPO_ROOT / "docs/references" / "code" / "README.md").is_file()', False),
        ('os.listdir(REPO_ROOT / "docs" / "references" / "code")', False),
        ('os.walk("docs/references/code/MQMitsi")', False),
        ('os.scandir(REPO_ROOT / "docs" / "hardware")', False),
        ('(REPO_ROOT / "docs" / "datasheets.md").exists()', False),
        ('REPO_ROOT.glob("docs/references/code")', False),
        ('Path(str(REPO_ROOT / "docs/datasheets")).exists()', True),
        ('Path(REPO_ROOT, "docs", "references", "MiniSplitPi.html").exists()', True),
        ('REPO_ROOT.glob("docs/references/code.pdf")', True),
    ],
)
def test_the_listing_search_finds_each_way_of_listing_a_private_place(source: str, lists: bool) -> None:
    """A glob, a listing or an existence check on a private place or a path in it is found; `code/` and others are not.

    Args:
        source: A line of Python.
        lists: Whether it lists a private place or asks whether one exists.

    """
    assert (LISTS_A_PRIVATE_PLACE.search(source) is not None) is lists


def test_no_python_file_lists_the_private_places() -> None:
    """No Python file lists `docs/datasheets/` or `docs/references/` or asks whether they, or a path in them, exist.

    What lies there is private and differs from one disk to the next, so a test that looked would pass in one place
    and fail in another. This file holds the forms the search looks for and is left out.

    """
    checked: int = 0
    found: list[str] = []
    for name, path, text in public_text_files():
        if path.suffix != ".py" or path == THIS_FILE:
            continue
        checked += 1
        found += [f"{name}: {match.group(0)}" for match in LISTS_A_PRIVATE_PLACE.finditer(text)]
    assert checked > 50, "Too few Python files were checked: check repository_files in tests/test_licence.py."
    assert found == [], (
        "Do not list docs/datasheets/ or docs/references/, or check whether they or a path in them exist: what lies "
        "there is private. Name the tracked files a test needs, or list docs/references/code/."
    )


@pytest.mark.parametrize(
    ("text", "python", "found"),
    [
        (
            f"[MiniSplitPi]({MINISPLITPI}) by Robert H'obbes' Zakon ([archived copy]({MINISPLITPI_ARCHIVED})).",
            False,
            [MINISPLITPI, MINISPLITPI_ARCHIVED],
        ),
        (f"<{CASUALHACKER}> and <{P093_POST_9}>.", False, [CASUALHACKER, P093_POST_9]),
        (
            "See https://www.zakon.org/robert/projects/MiniSplitPi.",
            False,
            ["https://www.zakon.org/robert/projects/MiniSplitPi"],
        ),
        ("Its address is www.zakon.org/robert/projects/MiniSplitPi/, on page 1.", False, [MINISPLITPI]),
        ("posted on casualhacker.net: the plug and the pins", False, []),
        ("http://casualhacker.net:8081/post/x", False, ["http://casualhacker.net:8081/post/x"]),
        ("the parts list https://www.adafruit.com/product/4739 and https://example.com/web.archive.org", False, []),
        (
            "HTTPS://WWW.ZAKON.ORG/robert/projects/MiniSplitPi/index.html",
            False,
            ["HTTPS://WWW.ZAKON.ORG/robert/projects/MiniSplitPi/index.html"],
        ),
        ("Web.Archive.org/web/2025/x", False, ["https://Web.Archive.org/web/2025/x"]),
        (
            "<https://archive.ph/2025.10.01-223937/https://www.zakon.org/robert/projects/MiniSplitPi/>",
            False,
            ["https://archive.ph/2025.10.01-223937/https://www.zakon.org/robert/projects/MiniSplitPi/"],
        ),
        (
            "archive.today/abcde and https://archive.ph/fghij.",
            False,
            ["https://archive.ph/fghij", "https://archive.today/abcde"],
        ),
        (
            'FACT: str = (\n    "(archived copy: <https://web.archive.org/web/20251001223937/https://www.zakon.org/robert/projects/"\n'
            '    "MiniSplitPi/>)."\n)\n# See <https://www.letscontrolit.com/forum/viewtopic.php?t=7678>.\n',
            True,
            [MINISPLITPI_ARCHIVED, P093_THREAD],
        ),
    ],
)
def test_the_address_search_finds_whole_addresses_on_the_watched_sites(
    text: str, python: bool, found: list[str]
) -> None:
    """Links, autolinks, sentence ends, scheme-less addresses, any case and Python strings over lines give addresses.

    Args:
        text: A probe text.
        python: Whether it is read as Python source.
        found: The watched addresses it holds.

    """
    assert watched_addresses(python_text(text) if python else text) == found


def test_every_address_on_the_write_ups_sites_and_the_archive_has_one_spelling() -> None:
    """Each address on the community pages' sites, web.archive.org, archive.ph or archive.today is one of the literals.

    The third-party copies under `docs/references/code/` keep their own addresses. Every literal is in use somewhere.

    """
    seen: set[str] = set()
    wrong: list[str] = []
    for name, path, text in public_text_files():
        if path == THIS_FILE or name.startswith(THIRD_PARTY_COPIES):
            continue
        for address in watched_addresses(scanned_text(path, text)):
            seen.add(address)
            if address not in ONE_SPELLING:
                wrong.append(f"{name}: {address}")
    assert wrong == [], (
        "An address on a community page's site or a web archive that is not spelt as in tests/test_sources.py: use "
        "that spelling, or, for a new source, add the address there."
    )
    assert seen == ONE_SPELLING, "An address of tests/test_sources.py is linked nowhere: link it, or remove it there."


def test_the_wiring_reference_links_the_service_manual_that_answers_and_its_archived_copy() -> None:
    """Every service-manual link of the wiring reference goes to the copy that answers, at the page it cites.

    The Internet Archive's copy of the old address stands beside the first of them, and only there. Every text file is
    read, and no other file links the manual, in any scheme: a link elsewhere would need its page checked too.

    """
    linked: dict[str, list[str]] = {}
    for name, path, text in public_text_files():
        if path == THIS_FILE or name.startswith(THIRD_PARTY_COPIES):
            continue
        addresses: list[str] = service_manual_addresses(scanned_text(path, text))
        if addresses:
            linked[name] = addresses
    assert linked == {"docs/hardware/cn105-wiring.md": list(WIRING_SERVICE_MANUAL_LINKS)}


def test_the_wireless_interface_manual_is_linked_at_the_pages_the_documents_cite() -> None:
    """Every link to the manual of Mitsubishi's own CN105 interface is spelt as above, file by file and in order.

    The README and the wiring reference cite its pages 2 and 5 in the paragraph after the six safety rules; the wiring
    reference cites page 3 for earth connections and also links it whole twice.
    Every text file is read, including files with no links to this manual.

    """
    linked: dict[str, list[str]] = {}
    for name, path, text in public_text_files():
        if path == THIS_FILE or name.startswith(THIRD_PARTY_COPIES):
            continue
        addresses: list[str] = [
            address for address in web_addresses(scanned_text(path, text)) if WIRELESS_INTERFACE_MARK in address.lower()
        ]
        if addresses:
            linked[name] = addresses
    assert linked == WIRELESS_INTERFACE_LINKS


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (f"[Manual, page 99]({SERVICE_MANUAL}#page=99)", [f"{SERVICE_MANUAL}#page=99"]),
        (
            "<http://Resource.BakerDist.com/is/content/x.pdf#page=10>.",
            ["http://Resource.BakerDist.com/is/content/x.pdf#page=10"],
        ),
        (f"([archived copy]({SERVICE_MANUAL_ARCHIVED}))", [SERVICE_MANUAL_ARCHIVED]),
        ("Mitsubishi Electric's service manual OBH732D, page 23.", []),
        ("[Manual](https://www.jst-mfg.com/precaution/eP-Crimp.pdf#page=1)", []),
    ],
)
def test_the_service_manual_search_finds_each_address_of_it_and_no_prose(text: str, found: list[str]) -> None:
    """An address on the answering copy's host or with the manual's number is found; the manual named in prose is not.

    Args:
        text: A probe text.
        found: The addresses the search must report.

    """
    assert service_manual_addresses(text) == found


def test_the_crimping_steps_cite_jsts_own_precautions_and_name_the_handling_manual() -> None:
    """The steps that choose a die, inspect a crimp and probe the plug link JST's own documents, as each page says.

    The manual that JST hands out only through a form is named, with the reason it is not linked.

    """
    text: str = " ".join((REPO_ROOT / "docs" / "hardware" / "cn105-wiring.md").read_text("utf-8").split())
    # Page 1 asks for JST's own tooling and refuses liability otherwise: the DxCRIMP die is a trial against that.
    assert (
        "JST's precautions say to crimp its contacts only with the tooling it specifies, and accept no liability "
        f"otherwise ([JST's precautions for crimping, page 1]({JST_CRIMP_TOOLING})); the DxCRIMP die is a trial "
        "against that advice, and only crimps that pass step 4 are used." in text
    )
    assert f"[JST's precautions for crimping: crimp height and crimped appearance]({JST_CRIMP_PRECAUTIONS})" in text
    assert f"[JST's handling precautions: checking continuity]({JST_HANDLING_PRECAUTIONS})" in text
    assert (
        "JST's general precautions for crimping leave the details to the handling manual of each connector; JST's "
        "handling manual for the PA family is given out only through a download form on JST's site, so it is not "
        "linked here." in text
    )


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("[Manual](https://www.mitsubishitechinfo.ca/sites/default/files/x.pdf#page=10)", ["mitsubishitechinfo.ca"]),
        ("<https://WWW.DianZiWenDang.com/uploadfile/doc/x.pdf>", ["dianziwendang.com"]),
        (f"[archived copy]({SERVICE_MANUAL_ARCHIVED})", []),
        ("[Manual](https://tic.mitsubishielectric.ca/en)", []),
        ("See www.mitsubishitechinfo.ca/sites/default/files/x.pdf for the manual.", ["mitsubishitechinfo.ca"]),
        ("(MitsubishiTechInfo.ca/x.pdf)", ["mitsubishitechinfo.ca"]),
        ("`dianziwendang.com/uploadfile/doc/x.pdf`", ["dianziwendang.com"]),
        ("Its site, mitsubishitechinfo.cat, is another.", []),
    ],
)
def test_the_dead_host_search_reads_the_host_and_not_the_path(text: str, found: list[str]) -> None:
    """A link on a dead host is found in any case, with or without its scheme; the archive's copy of it is not.

    Args:
        text: A probe text.
        found: The dead hosts it links.

    """
    assert dead_hosts_linked(text) == found


def test_no_text_file_links_a_host_that_no_longer_answers() -> None:
    """No text file of the repository links Mitsubishi's old Canadian site or the document dump; the archive may.

    The third-party copies under `docs/references/code/` keep their own addresses.

    """
    found: list[str] = []
    for name, path, text in public_text_files():
        if path == THIS_FILE or name.startswith(THIRD_PARTY_COPIES):
            continue
        found += [f"{name}: {host}" for host in dead_hosts_linked(scanned_text(path, text))]
    assert found == []


def test_every_digikey_address_of_the_six_parts_is_its_live_page() -> None:
    """A DigiKey address that names one of the six parts is that part's live page; none names CasualHacker's cable.

    Archived copies of DigiKey's pages are web.archive.org addresses and are held by the test above.

    """
    seen: set[str] = set()
    wrong: list[str] = []
    for name, path, text in public_text_files():
        if path == THIS_FILE:
            continue
        for address, part in digikey_part_addresses(scanned_text(path, text)):
            seen.add(address)
            if address != part.digikey:
                wrong.append(f"{name}: {address} ({part.number})")
    assert wrong == [], (
        "A DigiKey address of one of the six parts that is not its live page in tests/test_sources.py: link that page."
    )
    assert seen == {part.digikey for part in PARTS if part.digikey is not None}, (
        "A part's live DigiKey page is linked nowhere: link it from the Sources table of docs/README.md."
    )


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (f"[DigiKey's page]({PAP.digikey})", [(PAP.digikey, PAP)]),
        (
            "https://www.digikey.de/de/products/detail/everlight-electronics-co-ltd/MV5754A/2675611",
            [("https://www.digikey.de/de/products/detail/everlight-electronics-co-ltd/MV5754A/2675611", LED)],
        ),
        (
            "https://www.digikey.co.uk/en/products/detail/yageo/CFR-25JB-52-1K/96",
            [("https://www.digikey.co.uk/en/products/detail/yageo/CFR-25JB-52-1K/96", RESISTOR)],
        ),
        (
            "https://www.digikey.com/en/products/result?keywords=mv5754a-old",
            [("https://www.digikey.com/en/products/result?keywords=mv5754a-old", LED)],
        ),
        (f"[the datasheet DigiKey links]({LED.maker})", []),
        ("https://www.digikey.com/en/products/detail/yageo/CFR-25JB-52-1K5/2617", []),
        ("https://www.digikey.com/en/products/detail/everlight/MV5754AX/123", []),
        ("https://www.notdigikey.example/MV5754A and https://example.com/?q=digikey.com/MV5754A", []),
    ],
)
def test_the_digikey_search_finds_the_parts_on_any_of_digikeys_sites(text: str, found: list[tuple[str, Part]]) -> None:
    """Any country's DigiKey site counts, and a part number in the query counts as much as one in the path.

    Args:
        text: A probe text.
        found: The addresses it holds, each with the part it names.

    """
    assert digikey_part_addresses(text) == found


@pytest.mark.parametrize(
    ("text", "live", "links"),
    [
        (f"[archived copy]({MINISPLITPI_ARCHIVED})", MINISPLITPI, False),
        (f"[MiniSplitPi's write-up]({MINISPLITPI})", MINISPLITPI, True),
        (f"<{CASUALHACKER}>", CASUALHACKER, True),
        (f"(archived copy: <{CASUALHACKER_ARCHIVED}>)", CASUALHACKER, False),
        (f"[w]({MINISPLITPI}) ([archived copy]({MINISPLITPI_ARCHIVED}))", MINISPLITPI, True),
    ],
)
def test_the_live_link_search_does_not_count_the_live_address_inside_an_archived_one(
    text: str, live: str, links: bool
) -> None:
    """A live address counts where it stands on its own, not where it ends an archived copy's address.

    Args:
        text: A probe text.
        live: A write-up's live address.
        links: Whether the text links that live address itself.

    """
    assert links_live_page(text, live) is links


@pytest.mark.parametrize(
    ("live", "archived", "linking"),
    [
        (MINISPLITPI, MINISPLITPI_ARCHIVED, LINK_MINISPLITPI),
        (CASUALHACKER, CASUALHACKER_ARCHIVED, LINK_CASUALHACKER),
    ],
)
def test_each_document_that_links_a_write_up_links_its_archived_copy_too(
    live: str, archived: str, linking: frozenset[str]
) -> None:
    """A Markdown document that gives a write-up's live address gives its archived address as well.

    Args:
        live: The write-up's live address.
        archived: Its archived copy.
        linking: Documents that link the live address today, at least.

    """
    documents: list[tuple[str, str]] = [
        (name, text) for name, text in markdown_documents() if links_live_page(text, live)
    ]
    assert linking <= {name for name, _ in documents}, (
        f"A document no longer links {live} itself: link the live page, and the archived copy beside it."
    )
    assert [name for name, text in documents if archived not in text] == [], (
        f"A document that links {live} must also link its archived copy, {archived}."
    )


@pytest.mark.parametrize("address", WRITE_UP_ADDRESSES)
def test_the_sources_section_links_each_write_up_and_post(address: str) -> None:
    """`docs/README.md`'s "Sources" links each write-up live and archived, the forum thread and its two posts.

    Args:
        address: The address.

    """
    assert f"]({address})" in sources_section(), f"Link {address} in the 'Sources' section of docs/README.md."


def test_the_sources_section_says_the_thread_has_no_archived_copy() -> None:
    """The section says, in these words, that the Internet Archive has no copy of the forum thread."""
    assert NO_ARCHIVED_THREAD in " ".join(sources_section().split()), (
        f"The 'Sources' section of docs/README.md must say: {NO_ARCHIVED_THREAD}"
    )


@pytest.mark.parametrize("part", PARTS, ids=[part.number for part in PARTS])
def test_the_sources_table_gives_each_parts_pages_in_its_own_row(part: Part) -> None:
    """The part's one row of the table links DigiKey's page, the archived copy and the maker's document, or none.

    Args:
        part: The part.

    """
    rows: list[str] = [
        line for line in sources_section().splitlines() if line.startswith("|") and f"`{part.number}`" in line
    ]
    assert len(rows) == 1, f"Give {part.number} exactly one row in the Sources table of docs/README.md: {rows}"
    cells: list[str] = [cell.strip() for cell in rows[0].strip().strip("|").split("|")]
    where: str = (
        f"The row of {part.number} in the Sources table of docs/README.md (Part | What it is | DigiKey's page | "
        "Archived page | Maker's document)"
    )
    assert len(cells) == 5, where
    assert cells[0].endswith(f"`{part.number}`"), where
    assert cells[2] == ("none" if part.digikey is None else f"[DigiKey's page]({part.digikey})"), where
    if part.archived is None:
        assert cells[3] == "none", where
    else:
        assert re.fullmatch(re.escape(f"[archived copy]({part.archived})") + r"(?: \([^()]*\))?", cells[3]), where
    assert cells[4].startswith("[") and f"]({part.maker})" in cells[4], where
    if part.maker_archived is None:
        assert "web.archive.org" not in cells[4], where
    else:
        assert cells[4].endswith(f"]({part.maker}) · [archived copy]({part.maker_archived})"), where


def test_every_product_reference_of_the_purchase_record_is_empty_or_an_address() -> None:
    """No product reference of the purchase record is a path: each is empty or an `https://` address."""
    records: list[dict[str, str]] = read_csv(MATERIALS_CSV)
    assert len(records) >= 14, "docs/bom/materials.csv has too few rows: check that it still reads as CSV."
    assert [
        f"{record['Index']}: {record['Product reference']}"
        for record in records
        if record["Product reference"] and not record["Product reference"].startswith("https://")
    ] == [], "A product reference of docs/bom/materials.csv is the page's address, never a path to a copy of it."


@pytest.mark.parametrize(("index", "part"), list(DIGIKEY_ROWS.items()), ids=list(DIGIKEY_ROWS))
def test_each_digikey_row_of_the_purchase_record_names_the_page_the_bill_of_materials_links(
    index: str, part: Part
) -> None:
    """The row's product reference is the part's live DigiKey page, which is also a link of the bill of materials.

    Args:
        index: The row's index in the purchase record.
        part: The part the row is for.

    """
    records: list[dict[str, str]] = [record for record in read_csv(MATERIALS_CSV) if record["Index"] == index]
    assert len(records) == 1, f"Give docs/bom/materials.csv exactly one row with index {index}."
    record: dict[str, str] = records[0]
    assert record["Manufacturer Part Number"] == part.number, (
        f"Row {index} of docs/bom/materials.csv is for {part.number}: fix the row, or DIGIKEY_ROWS here."
    )
    assert record["Product reference"] == part.digikey, (
        f"Row {index} of docs/bom/materials.csv links the part's live DigiKey page, as the bill of materials does."
    )
    assert part.digikey in {line["Link"] for line in read_csv(BOM_CSV)}, (
        f"The bill of materials links {part.digikey} for {part.number}."
    )
