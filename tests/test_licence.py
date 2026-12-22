"""Check the project's licence: the files, the package metadata, the notices and what the wheel and sdist carry.

The project's own work is under the MIT License in `LICENSE`; the `ac_control.mitsi` port keeps Hadley Rich's BSD
2-Clause notice in `src/ac_control/mitsi/LICENSE`; `THIRD-PARTY-NOTICES.md` names everything in the repository that
is other people's work. Every expected text, field, path and version below is typed here as a literal, so a change to
any of them must be made on purpose in both places.

One test builds the wheel and the source archive with `uv build` into a temporary folder (about 0.1 s with uv's cache,
a few seconds when uv_build has to be downloaded) and inspects both.

"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import shutil
import subprocess
import tarfile
import tomllib
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import pytest

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
LICENSE_FILE: Path = REPO_ROOT / "LICENSE"
NOTICES_FILE: Path = REPO_ROOT / "THIRD-PARTY-NOTICES.md"
PORT_LICENSE_FILE: Path = REPO_ROOT / "src" / "ac_control" / "mitsi" / "LICENSE"
MINISPLITPI_LICENSE_FILE: Path = REPO_ROOT / "docs" / "references" / "code" / "MiniSplitPi" / "LICENSE"
# The GNU AGPL 3.0, which covers Bambu Studio's presets inside the case's 3MF and nothing else in the repository: the
# text as https://www.gnu.org/licenses/agpl-3.0.txt gave it on 2026-12-04, its size and sha256 recorded at the fetch.
# It lies beside the case's files: GitHub's licence detector reads a top-level `LICENSES` folder, and would then
# report the AGPL as a second licence of the whole repository.
AGPL_PATH: str = "enclosure/AGPL-3.0.txt"
AGPL_FILE: Path = REPO_ROOT / AGPL_PATH
AGPL_SHA256: str = "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"
AGPL_SIZE: int = 34523
# Where the README's layout and `enclosure/README.md` name the AGPL text, word for word.
AGPL_LAYOUT_LINE: str = (
    "│   ├── AGPL-3.0.txt               # the licence of Bambu Studio's presets inside the case's 3MF, and of "
    "nothing else"
)
AGPL_ENCLOSURE_SENTENCE: str = (
    "`AGPL-3.0.txt` in this folder is the licence of Bambu Studio's presets inside that project file, and of nothing "
    "else; the case itself is under the project's MIT licence."
)

VERSION: str = "0.1.9"
LICENSE_EXPRESSION: str = "MIT AND BSD-2-Clause"
LICENSE_FILES: list[str] = ["LICENSE", "THIRD-PARTY-NOTICES.md", "src/ac_control/mitsi/LICENSE"]

# The MIT License text with this project's year and holder.
MIT_TEXT: str = """MIT License

Copyright (c) 2026 Max

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

# Other people's files saved in the repository: each must be named in the notices by this path. The web pages the
# build draws on are not among them: the documents link the pages, and no copy of them is in the repository.
SAVED_THIRD_PARTY_ITEMS: tuple[str, ...] = (
    "docs/references/code/MQMitsi/",
    "docs/references/code/MiniSplitPi/",
    "enclosure/output/case/ac_control_case.3mf",
    AGPL_PATH,
)
# The paths the notices name, at least: their files, folders and links. They named 22 on 2026-12-04.
NOTICES_PATHS_AT_LEAST: int = 20
# Where someone may keep copies of other people's web pages for their own reference: all of `docs/datasheets/`, and
# everything in `docs/references/` but its `code/` folder. `.gitignore` keeps both out of the repository, so a clean
# checkout has neither. No test lists them and no document may name a path in them, so that every test gives the
# same result whether or not such copies lie on disk.
PRIVATE_FOLDER: tuple[str, str] = ("docs", "datasheets")
REFERENCES_FOLDER: tuple[str, str] = ("docs", "references")
# The one folder of `docs/references/` that the repository keeps: other projects' code, saved with its licences.
KEPT_REFERENCES: str = "code"

# MitsubishiCN105ESPHome's LICENSE as its repository gives it on 2026-12-04 (commit 8bb90444), which the notices
# reproduce for the frames the tests take from its unit tests.
CN105ESPHOME_BSD_NOTICE: str = """BSD 2-Clause License

Copyright (c) 2023-2026, Eric Chavet and MitsubishiCN105ESPHome contributors
Copyright (c) 2020, Geoff Davis

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""

# What the notices must state about each source and licence, compared with whitespace folded.
NOTICE_FACTS: tuple[str, ...] = (
    "<https://github.com/MitsubishiCN105ESPHome/MitsubishiCN105ESPHome>, formerly echavet/MitsubishiCN105ESPHome",
    # The pinned commit is what counts: one of the four files changed upstream after it, so no later date is given.
    "at commit `b24e4285d901d0c20ab16b1d112fdf9f2851d7b9` (2026-11-17). This project copies the byte values only, "
    "not the test code around them.",
    "`test_real_frames.cpp`, `test_frame_parser.cpp`, `test_protocol.cpp` and `test_checksum.cpp`",
    "Copyright 2015-2019 Hadley Rich, BSD 2-Clause License.",
    "Copyright (c) 2021 Robert H'obbes' Zakon, MIT License",
    "<https://github.com/hadleyrich/MQMitsi>, commit `8fa7017ea50d6539fb9d786842e2958addb217d0`",
    "<https://github.com/hobbez/MiniSplitPi>, commit `19fd532c592ff33cd992d9864b60dcc927978fa1`",
    "<https://github.com/SwiCago/HeatPump>, commit `dc898d5ca9579ee50e74a9e334d1a6202aeb0fe8`",
    "grant the GNU Lesser General Public License version 2.1 or any later version",
    # The web pages the build draws on: not copied, not covered, each with its live and archived address. Of the three
    # community pages, two are write-ups and one is a forum thread.
    "The build draws on the three community pages below (two write-ups and a forum thread) and on the product pages "
    "and datasheets of its parts.",
    "No copy of them is in this repository or in the package: the documents link the pages instead. They are "
    "their authors' work. This project's licence does not cover them and grants nothing for them.",
    "MiniSplitPi's write-up, by Robert H'obbes' Zakon: <https://www.zakon.org/robert/projects/MiniSplitPi/> "
    "(archived copy: <https://web.archive.org/web/20251001223937/https://www.zakon.org/robert/projects/"
    "MiniSplitPi/>).",
    'Tim Newsome\'s post "Connecting to Mitsubishi Heat Pump CN105" on casualhacker.net: '
    "<https://casualhacker.net/post/2017-10-24-CN105_Connector/> (archived copy: "
    "<https://web.archive.org/web/20260112172819/https://casualhacker.net/post/2017-10-24-CN105_Connector/>).",
    'The thread "P093 - Mitsubishi Heat Pump plugin" of the Let\'s Control It forum, posts by its members: '
    "<https://www.letscontrolit.com/forum/viewtopic.php?t=7678>. The documents cite posts #9 and #10, "
    "<https://www.letscontrolit.com/forum/viewtopic.php?p=44432#p44432> and "
    "<https://www.letscontrolit.com/forum/viewtopic.php?p=44538#p44538>. The Internet Archive has no copy of this "
    "thread (checked on 2026-12-10).",
    "Part data in the documents is quoted from DigiKey's product pages and from the datasheets and drawings that "
    '[`docs/README.md`](docs/README.md#sources) lists under "Sources".',
    # The makers' manuals and precautions that the wiring reference quotes for safety and handling are theirs too.
    "Safety and handling statements are quoted from Mitsubishi Electric's service manual OBH732D and the manuals of "
    "its Wireless Interface 2 and MAC-333IF-E interfaces, and from JST's crimp specification and its precautions for "
    "crimping and handling; [`docs/hardware/cn105-wiring.md`](docs/hardware/cn105-wiring.md) links each one where it "
    "is used. They are their makers' work and are not covered by this project's licence.",
    "General Public License 3.0) and are not covered by this project's licence.",
    "This project is not affiliated with, endorsed by or sponsored by any of them.",
    # The MIT notice for MiniSplitPi's change is stated where the wheel can carry it, not in a file the wheel does not
    # hold.
    "Its MIT permission notice is word for word the text of this project's `LICENSE`, with the line \"Copyright (c) "
    "2021 Robert H'obbes' Zakon\" in place of this project's copyright line.",
    # The AGPL text beside the 3MF's presets, and what it covers.
    "The text of the GNU Affero General Public License 3.0 is in [`enclosure/AGPL-3.0.txt`](enclosure/AGPL-3.0.txt), "
    "word for word as <https://www.gnu.org/licenses/agpl-3.0.txt> gave it on 2026-12-04. It applies only to Bambu "
    "Studio's settings inside the 3MF, not to anything else in this repository.",
)

# The notices' credits for the hardware, in their own section right after the protocol's: its opening line and its three
# entries, in order. The forum's entry is one member's report, as posts #9 and #10 give it.
HARDWARE_SECTION: str = "## Where the hardware knowledge comes from"
HARDWARE_CREDITS: tuple[str, ...] = (
    "The circuit, the plug for CN105 and the way the case is fixed to the indoor unit come from these sources:",
    "- MiniSplitPi by Robert H'obbes' Zakon: the circuit this controller copies and the way its case is fixed to the "
    "indoor unit.",
    "- Tim Newsome (casualhacker.net): the plug housing and contacts for CN105, a cable for them, and CN105's pin "
    "table.",
    "- The Let's Control It forum's P093 thread: posts #9 and #10, where one member reports that the cable of a JST-PH "
    "lead set did not fit the PA housing.",
)
# The three statements of SwiCago/HeatPump's licence, as `docs/references/code/README.md` must give them.
SWICAGO_LICENCE_FACTS: tuple[str, ...] = (
    'grant the GNU Lesser General Public License "version 2.1 of the License, or (at your option) any later version".',
    'Its `README.md` says "Licensed under the GNU Lesser General Public License." and links the text of version '
    "3.0 (<https://www.gnu.org/licenses/lgpl-3.0.txt>).",
    "Its `LICENSE` file holds the text of the GNU General Public License version 3",
    # The files without a header carry two statements that do not agree.
    "carry no header; the repository's README says LGPL (linking the 3.0 text) and its `LICENSE` file is the GPL "
    "version 3, so their terms are unclear.",
)
# What copying SwiCago's library into this repository would take, in the reference code's README.
COPYING_IN_TAKES: tuple[str, ...] = (
    "Copying it in would ask for this (this project's reading, not legal advice):",
    "Any change made to them must be marked as a change, and it stays under the LGPL.",
    "Building them here needs a stand-in for the Arduino core",
    "it would be built as a separate shared library, or each release would carry what is needed to relink the agent "
    "with a changed library.",
    "the LGPL's text and a prominent notice that the library is used and is under the LGPL.",
    "The package's licence expression would gain `LGPL-2.1-or-later`.",
    "The one pure-Python wheel would become a wheel for each Pi architecture, the agent would no longer run on the "
    "standard library alone, and it could no longer be updated by pushing `.py` files over the air.",
    "The memory-safety faults the comparison found in the library (listed in the wiring reference) would come with it.",
)
# How the documents state the agent's provenance, exactly true.
PROVENANCE_SENTENCE: str = (
    "no source text from any of them is copied into it; where it implements the same rule (the i-see subtraction, the "
    "half-degree formulas, the wide-vane flag) it states that rule in its own code."
)
PROVENANCE_DOCUMENTS: tuple[tuple[str, int], ...] = (
    ("docs/README.md", 1),
    ("docs/hardware/cn105-wiring.md", 1),
    ("docs/references/code/README.md", 2),
)
SWICAGO_NOT_IN_REPOSITORY: str = "No file of SwiCago's, and none of its code, is in this repository."
# What every statement that none of SwiCago's code is here goes on to say, so that a rule written in the same few
# tokens in the agent or a test is not taken for copied code; and the notices' form of it, for all the sources.
OWN_CODE_RULE: str = "Where the code or the tests state the same protocol rule, they state it in their own code."
NOTICES_OWN_CODE_RULE: str = (
    "No code from the projects below is in this repository, apart from the saved copies and the port named above. "
    "Where this project's code or tests state the same protocol rule as one of them, they state it in their own "
    "code."
)

# Wording retired because it overstated SwiCago/HeatPump's part in the agent's module or misstated its licence.
RETIRED_WORDING: tuple[str, ...] = (
    "written from SwiCago",
    "was written against",
    "licence is GPL-3.0",
    "so the only grant on them is",
)
# The absolute provenance claims that `PROVENANCE_SENTENCE` replaced: no text file may keep them.
RETIRED_PROVENANCE: tuple[str, ...] = ("copied or translated", "no file of it, and no part of one")
# Wording retired when the repository went public: whose condition a step meets or whose decision it follows, a lid that
# "makes" a place safe or a board that "cannot be touched", a lid that nothing reaches the board through and a finger
# that nothing can reach with (the closed lid keeps an adult's fingers off the powered board, no more: a probe, a pin or
# a small child's finger passes the 8 mm opening), a fine probe in the plug's contacts (JST allows only the mating
# header there), a project with no public address or a package not yet published, and a forum thread counted among the
# write-ups. Compared in lower case with whitespace folded, typographic apostrophes read as plain ones and Markdown's
# emphasis marks dropped.
RETIRED_FOR_PUBLICATION: tuple[str, ...] = (
    "the owner's condition",
    "as the owner decided",
    "the project's owner",
    "makes the outside safe",
    "makes this place safe",
    "cannot be touched",
    "nothing reaches the board",
    "no finger can reach",
    "fine probe",
    "no public address yet",
    "before publication",
    "once the package is published",
    "three community write-ups",
)
# The folders whose Python files are the tests: they hold retired wording as the literals their guards look for.
TEST_FOLDERS: tuple[str, ...] = ("tests/", "deploy/tests/")
# The text files outside the tests' Python files, at least, so that the search cannot pass by finding nothing. There
# were 101 when the wording was retired.
PUBLIC_TEXT_FILES_AT_LEAST: int = 90
# Citations of the private working documents a change was made under (its instructions by section, the parts the work
# was split into, a step of it, and the ids of its reviews and verifications), which a reader of the repository cannot
# follow: a file, a document's heading or a guide page is cited instead. Each pattern spells its spaces as `\s` and
# its alternatives in groups, so that it never matches its own source and this file is checked too. "Brief" counts
# only beside a section number or sign, after "build", or after "the" and before "section", "says", "asks" or "of",
# so that ordinary prose ("the brief bursts of a transmission") passes. A review id is an upper-case letter after
# "agent" in either case ("the agent a moment" is prose). The names of the working documents' files count with or
# without their extension.
PRIVATE_CITATIONS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bbrief(?:\ssection)?\s\d", re.IGNORECASE),
    re.compile(r"\bbrief\s?§", re.IGNORECASE),
    re.compile(r"\bbuild\sbrief\b", re.IGNORECASE),
    re.compile(r"\bthe\sbrief\s(?:section|says|asks|of\s)", re.IGNORECASE),
    re.compile(r"\b(?:code|documents|docs|vectors|data|licence|settle|agent)\slanes?\b", re.IGNORECASE),
    re.compile(r"\blanes?\sof\sround\b", re.IGNORECASE),
    re.compile(r"\bsettle\sstep\b", re.IGNORECASE),
    re.compile(r"\b(?:docs|licence|license|data|code|agent)\s(?:V-)?[SN]\d+\b", re.IGNORECASE),
    re.compile(r"\b(?i:agent)\s[A-C]\b"),
    re.compile(r"\bV-[SN]\d+\b"),
    re.compile(r"\b(?:review|verify)-(?:agent|code|data|docs|licence)\b"),
    re.compile(r"\bsettle-(?:code|docs)\b", re.IGNORECASE),
    re.compile(r"\b(?:review|verify|settle)-\w+\.md\b", re.IGNORECASE),
    re.compile(r"\bSPEC-R\d", re.IGNORECASE),
)
# Text each citation pattern must catch, and prose none may catch, with "_" standing for a space and "^" for nothing,
# so that this file, which the scan reads too, holds none of them as written. One probe per pattern, in its order.
CITATION_PROBES: tuple[tuple[str, bool], ...] = (
    ("As_brief_section_5.1_says.", True),
    ("As_brief_§5.1_says.", True),
    ("Under_the_build_brief.", True),
    ("As_the_brief_says.", True),
    ("Set_by_the_code_lane.", True),
    ("The_lanes_of_round_4.", True),
    ("Done_in_the_settle_step.", True),
    ("See_docs_S3.", True),
    ("Agent_B_asked_for_this.", True),
    ("See_V-^N2.", True),
    ("See_review-^docs_for_the_reasons.", True),
    ("See_settle-^code.", True),
    ("See_verify-^final.md.", True),
    ("See_SPEC-R^9.md_section_2.", True),
    ("Wi-Fi draws more during the brief bursts of a transmission.", False),
    ("A brief pause between two frames gives the agent a moment to answer.", False),
    ("The agent answers HTTP 202 and the brief inrush passes.", False),
)

# Not part of the repository even when present in a working folder: agent notes, environments, caches, build output.
UNTRACKED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        ".claude",
        "dist",
        "build",
        "htmlcov",
        "logs",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".ota-prev",
        ".idea",
    }
)
UNTRACKED_FILES: frozenset[str] = frozenset({"AGENTS.md", "CLAUDE.md", ".env", ".DS_Store"})
# Of the dotenv files, only the starter's example is part of the repository, as `.gitignore`'s `!.env.example` says:
# every other `.env.*` holds credentials or local overrides.
ENV_EXAMPLE: str = ".env.example"
BINARY_SUFFIXES: frozenset[str] = frozenset(
    {".pdf", ".stl", ".blend", ".3mf", ".jpg", ".png", ".whl", ".gz", ".zip", ".sqlite3", ".db", ".pyc"}
)

# The top-level entries the two archives may hold; nothing from docs/, tests/, enclosure/, deploy/ or examples/.
WHEEL_TOP_LEVEL: frozenset[str] = frozenset({"ac_control", f"ac_control-{VERSION}.dist-info"})
SDIST_TOP_LEVEL: frozenset[str] = frozenset(
    {"LICENSE", "PKG-INFO", "README.md", "THIRD-PARTY-NOTICES.md", "pyproject.toml", "pyproject.toml.orig", "src"}
)
REPOSITORY_ONLY: tuple[str, ...] = ("docs/", "tests/", "enclosure/", "deploy/", "examples/")


@dataclass(frozen=True)
class BuiltArchives:
    """The wheel and the source archive `uv build` made, read into memory.

    Attributes:
        wheel_names: Every member name of the wheel.
        wheel_files: Each regular member of the wheel and its bytes.
        sdist_names: Every member name of the sdist, without its top folder.
        sdist_files: Each regular member of the sdist, without its top folder, and its bytes.
        tree_before: The repository's files before the build.
        tree_after: The repository's files after the build.

    """

    wheel_names: list[str]
    wheel_files: dict[str, bytes]
    sdist_names: list[str]
    sdist_files: dict[str, bytes]
    tree_before: frozenset[str]
    tree_after: frozenset[str]


def repository_files(root: Path = REPO_ROOT) -> Iterator[Path]:
    """Yield every regular file of the repository, without environments, caches, build output or agent notes.

    The private places are left out by their path (`in_private_place`), and their folders are not entered, so no test
    that reads the tree sees what someone keeps there, whatever its name or type.

    Args:
        root: The repository's top folder.

    Yields:
        Each file, in sorted order within each folder.

    """
    for folder, dirs, files in os.walk(root):
        relative: str = Path(folder).relative_to(root).as_posix()
        dirs[:] = sorted(
            name
            for name in dirs
            if name not in UNTRACKED_DIRS
            and not name.endswith(".egg-info")
            and not in_private_place(posixpath.join(relative, name))
        )
        for name in sorted(files):
            path: Path = Path(folder) / name
            if (
                name in UNTRACKED_FILES
                or (name.startswith(".env.") and name != ENV_EXAMPLE)
                or path.is_symlink()
                or in_private_place(posixpath.join(relative, name))
            ):
                continue
            yield path


def text_files() -> Iterator[tuple[Path, str]]:
    """Yield every text file of the repository with its text, outside the private places.

    Yields:
        Each file whose bytes decode as UTF-8 and hold no NUL byte, with that text.

    """
    for path in repository_files():
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        data: bytes = path.read_bytes()
        if b"\x00" in data:
            continue
        try:
            yield path, data.decode("utf-8")
        except UnicodeDecodeError:
            continue


def readme_section(heading: str) -> str:
    """Return one `## ` section of the README, from its heading to the next `## ` heading or the end.

    Args:
        heading: The heading line, such as `## Licence`.

    Returns:
        The section's text, heading included.

    """
    text: str = (REPO_ROOT / "README.md").read_text("utf-8")
    start: int = text.index(f"\n{heading}\n") + 1
    end: int = text.find("\n## ", start)
    return text[start:] if end == -1 else text[start:end]


def named_paths(markdown: str) -> list[str]:
    """Return the repository paths a Markdown text names: relative link targets and inline code holding a slash.

    Fenced code blocks are left out (they quote other texts). Link targets lose their `#anchor`.

    Args:
        markdown: The text.

    Returns:
        Each path in order of appearance.

    """
    prose: str = re.sub(r"^```.*?^```$", "", markdown, flags=re.DOTALL | re.MULTILINE)
    found: list[str] = []
    for target in re.findall(r"\]\(([^)\s]+)\)", prose):
        if not re.match(r"[a-z]+:", target):
            found.append(target.split("#", 1)[0])
    for code in re.findall(r"`([^`\n]+)`", prose):
        if "/" in code and not re.match(r"[a-z]+:", code):
            found.append(code)
    return found


def in_private_place(path: str) -> bool:
    """Say whether a repository path a document names lies where only private printouts may be kept.

    The path is normalised first, so `./docs/datasheets/` and `docs/references/code/../../datasheets/` count. The
    answer depends on the path alone, never on what lies on disk. The folder `docs/references/` itself is not
    private: it holds `code/`.

    Args:
        path: A path relative to the repository's top folder.

    Returns:
        True for `docs/datasheets/` and anything under it, and for anything under `docs/references/` that is not
        under `docs/references/code/`.

    """
    parts: tuple[str, ...] = PurePosixPath(posixpath.normpath(path)).parts
    if parts[:2] == PRIVATE_FOLDER:
        return True
    return len(parts) >= 3 and parts[:2] == REFERENCES_FOLDER and parts[2] != KEPT_REFERENCES


def metadata_fields(text: str) -> list[tuple[str, str]]:
    """Return the header fields of a METADATA or PKG-INFO file, up to the blank line before the description.

    Args:
        text: The file's text.

    Returns:
        `(name, value)` for each field line, in order.

    """
    header: str = text.split("\n\n", 1)[0]
    return [(name, value) for name, value in (line.split(": ", 1) for line in header.splitlines())]


def find_uv() -> str:
    """Return the path of the uv executable that runs this test session.

    Returns:
        `$UV` when `uv run` set it, else the `uv` on `PATH`.

    """
    uv: str | None = os.environ.get("UV") or shutil.which("uv")
    if uv is None:
        pytest.fail("uv is needed to build the wheel and the sdist and was not found")
    return uv


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> BuiltArchives:
    """Build the wheel and the sdist into a temporary folder and read both.

    Args:
        tmp_path_factory: pytest's temporary folder factory.

    Returns:
        Both archives' members and the repository's files before and after the build.

    """
    out_dir: Path = tmp_path_factory.mktemp("dist")
    before: frozenset[str] = frozenset(str(path.relative_to(REPO_ROOT)) for path in repository_files())
    result: subprocess.CompletedProcess[str] = subprocess.run(  # nosec B603
        [find_uv(), "build", "--quiet", "--out-dir", str(out_dir), str(REPO_ROOT)],
        cwd=out_dir,
        capture_output=True,
        text=True,
        timeout=110,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    after: frozenset[str] = frozenset(str(path.relative_to(REPO_ROOT)) for path in repository_files())
    # uv also writes a `.gitignore` of `*` into the output folder.
    assert sorted(path.name for path in out_dir.iterdir()) == [
        ".gitignore",
        f"ac_control-{VERSION}-py3-none-any.whl",
        f"ac_control-{VERSION}.tar.gz",
    ]
    with zipfile.ZipFile(out_dir / f"ac_control-{VERSION}-py3-none-any.whl") as wheel:
        wheel_names: list[str] = wheel.namelist()
        wheel_files: dict[str, bytes] = {name: wheel.read(name) for name in wheel_names if not name.endswith("/")}
    prefix: str = f"ac_control-{VERSION}/"
    sdist_names: list[str] = []
    sdist_files: dict[str, bytes] = {}
    with tarfile.open(out_dir / f"ac_control-{VERSION}.tar.gz", "r:gz") as sdist:
        for member in sdist.getmembers():
            assert member.name.startswith(prefix) or member.name == prefix.rstrip("/"), member.name
            name: str = member.name.removeprefix(prefix)
            if not name or name == prefix.rstrip("/"):
                continue
            sdist_names.append(name)
            if member.isfile():
                handle = sdist.extractfile(member)
                assert handle is not None
                sdist_files[name] = handle.read()
    return BuiltArchives(wheel_names, wheel_files, sdist_names, sdist_files, before, after)


def test_licence_is_the_mit_text_word_for_word() -> None:
    """`LICENSE` is the MIT License word for word, with "Copyright (c) 2026 Max"."""
    assert LICENSE_FILE.read_text("utf-8") == MIT_TEXT


def test_pyproject_declares_the_licence_the_files_and_the_version() -> None:
    """The project table gives the SPDX expression, the three licence files and the version, no licence classifier."""
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        project: dict[str, object] = tomllib.load(handle)["project"]
    assert project["license"] == LICENSE_EXPRESSION
    assert project["license-files"] == LICENSE_FILES
    assert project["version"] == VERSION
    classifiers: object = project.get("classifiers", [])
    assert isinstance(classifiers, list)
    assert [entry for entry in classifiers if str(entry).startswith("License ::")] == []


@pytest.mark.parametrize("path", LICENSE_FILES)
def test_every_licence_file_exists(path: str) -> None:
    """Each entry of `license-files` is a file of the repository (uv_build fails the build otherwise).

    Args:
        path: The entry.

    """
    assert (REPO_ROOT / path).is_file()


def test_the_ports_licence_keeps_its_copyright_line_at_the_head_of_the_bsd_notice() -> None:
    """The port's `LICENSE` opens with what it covers; its BSD notice then starts with Hadley Rich's copyright line."""
    lines: list[str] = PORT_LICENSE_FILE.read_text("utf-8").splitlines()
    assert lines[0] == (
        "This licence covers the files of this package (ac_control/mitsi), which are ported from mitsi.py and"
    )
    first_blank: int = lines.index("")
    assert lines[first_blank + 1 : first_blank + 3] == ["Copyright 2015-2019 Hadley Rich", "All rights reserved."]
    assert [line for line in lines if line.startswith("Copyright")] == ["Copyright 2015-2019 Hadley Rich"]


def test_the_saved_third_party_items_are_the_listed_ones() -> None:
    """The folders under `docs/references/code/`, the 3MF and the AGPL text beside it are exactly the literal list.

    The places where private printouts may lie (`docs/datasheets/`, and `docs/references/` beside its `code/`
    folder) are not listed, so the result is the same with or without them on disk.

    """
    found: set[str] = {
        f"docs/references/code/{path.name}/" for path in (REPO_ROOT / "docs/references/code").iterdir() if path.is_dir()
    }
    found |= {str(path.relative_to(REPO_ROOT)) for path in (REPO_ROOT / "enclosure").rglob("*.3mf")}
    found |= {f"enclosure/{path.name}" for path in (REPO_ROOT / "enclosure").glob("*.txt")}
    assert found == set(SAVED_THIRD_PARTY_ITEMS)


@pytest.mark.parametrize(
    ("path", "private"),
    [
        ("docs/datasheets/", True),
        ("./docs/datasheets/MV5754A.pdf", True),
        ("docs/references/MiniSplitPi%20%E2%80%94%20The%20Mini-Split%20Raspberry%20Pi%20Web%20Controller.pdf", True),
        ("docs/references/code/../../datasheets/PAP-05V-S.pdf", True),
        ("docs/references/Notes.PDF", True),
        ("docs/references/MiniSplitPi.webarchive", True),
        ("docs/references/MiniSplitPi_files/schematics.jpg", True),
        ("docs/references/sub/notes.pdf", True),
        ("docs/references/code.pdf", True),
        ("docs/references/code/../MiniSplitPi.html", True),
        ("docs/references/", False),
        ("docs/references", False),
        ("docs/references/code", False),
        ("docs/references/code/MiniSplitPi/LICENSE", False),
        ("docs/references/code/notes.pdf", False),
        ("docs/hardware/ac-control-soldering-and-setup-guide.pdf", False),
        ("docs/README.md", False),
    ],
)
def test_the_private_places_are_judged_by_the_path_alone(path: str, private: bool) -> None:
    """A path under `docs/datasheets/`, or under `docs/references/` but not `code/`, is private; nothing else is.

    Args:
        path: A path as a document may write it.
        private: Whether it lies where only private printouts are kept.

    """
    assert in_private_place(path) is private


def test_the_walker_leaves_out_whatever_lies_in_the_private_places(tmp_path: Path) -> None:
    """In a folder laid out like the repository, the walker yields nothing from the private places, whatever its type.

    Args:
        tmp_path: Per-test temporary folder, which stands in for the repository's top folder.

    """
    for name in (
        "README.md",
        "docs/README.md",
        "docs/datasheets/MV5754A.pdf",
        "docs/datasheets/notes.md",
        "docs/references/P093-thread.html",
        "docs/references/MiniSplitPi_files/style.css",
        "docs/references/schematic.png",
        "docs/references/code/README.md",
        "docs/references/code/MQMitsi/mitsi.py",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("text\n", "utf-8")
    assert [path.relative_to(tmp_path).as_posix() for path in repository_files(tmp_path)] == [
        "README.md",
        "docs/README.md",
        "docs/references/code/README.md",
        "docs/references/code/MQMitsi/mitsi.py",
    ], "repository_files must leave out docs/datasheets/ and docs/references/ beside code/, by the path alone."


def test_the_walker_reads_the_starters_env_example_and_no_other_dotenv_file(tmp_path: Path) -> None:
    """`.env.example` is part of the repository and is read; `.env` and every other `.env.*` are left out.

    In the repository itself, the starter's `.env.example` is among the text files every guard reads.

    Args:
        tmp_path: Per-test temporary folder, which stands in for the repository's top folder.

    """
    for name in (
        ".env",
        ".env.production",
        "README.md",
        "examples/ac-control-home/.env",
        "examples/ac-control-home/.env.example",
        "examples/ac-control-home/.env.local",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("text\n", "utf-8")
    assert [path.relative_to(tmp_path).as_posix() for path in repository_files(tmp_path)] == [
        "README.md",
        "examples/ac-control-home/.env.example",
    ]
    assert REPO_ROOT / "examples" / "ac-control-home" / ".env.example" in {path for path, _ in text_files()}


@pytest.mark.parametrize("item", SAVED_THIRD_PARTY_ITEMS)
def test_the_notices_name_each_saved_third_party_item(item: str) -> None:
    """Each saved third-party folder and file is named in `THIRD-PARTY-NOTICES.md` by its path, as inline code.

    Args:
        item: Its path in the repository.

    """
    assert f"`{item}`" in NOTICES_FILE.read_text("utf-8")


def test_every_path_the_notices_name_exists() -> None:
    """Every relative link and every path in inline code of the notices is a file or folder of the repository.

    None may lie where only private printouts are kept, whether or not such a printout is on disk.

    """
    paths: list[str] = named_paths(NOTICES_FILE.read_text("utf-8"))
    assert len(paths) >= NOTICES_PATHS_AT_LEAST
    assert [path for path in paths if in_private_place(path)] == []
    missing: list[str] = [path for path in paths if not (REPO_ROOT / path).exists()]
    assert missing == []


@pytest.mark.parametrize("fact", NOTICE_FACTS)
def test_the_notices_state_each_source_and_licence(fact: str) -> None:
    """The notices give each source's address and commit, each licence, what is not covered, and the trademarks.

    Args:
        fact: A text the notices must hold, whitespace folded.

    """
    assert fact in " ".join(NOTICES_FILE.read_text("utf-8").split())


def test_the_notices_credit_the_hardware_in_its_own_section_after_the_protocol() -> None:
    """The circuit, the plug and the forum's report are credited under their own heading, not under the protocol's.

    The hardware section follows the protocol section directly and holds its opening line and the three entries, in
    that order and nothing else; the protocol section names none of the three.

    """
    text: str = NOTICES_FILE.read_text("utf-8")
    headings: list[str] = [line for line in text.splitlines() if line.startswith("## ")]
    protocol: int = headings.index("## Where the protocol knowledge comes from")
    assert headings[protocol + 1] == HARDWARE_SECTION
    start: int = text.index(f"\n{HARDWARE_SECTION}\n") + len(HARDWARE_SECTION) + 2
    section: str = text[start : text.index("\n## ", start)]
    paragraphs: list[str] = [" ".join(part.split()) for part in re.split(r"\n(?=- )|\n\n", section) if part.strip()]
    assert paragraphs == list(HARDWARE_CREDITS)
    protocol_section: str = " ".join(
        text[
            text.index("\n## Where the protocol knowledge comes from\n") : text.index(f"\n{HARDWARE_SECTION}\n")
        ].split()
    )
    assert [credit for credit in HARDWARE_CREDITS[1:] if credit[2:] in protocol_section] == []
    for name in ("MiniSplitPi by", "Tim Newsome", "Let's Control It"):
        assert name not in protocol_section, name


def test_the_notices_reproduce_mitsubishicn105esphomes_bsd_notice() -> None:
    """The one fenced block of the notices is MitsubishiCN105ESPHome's BSD 2-Clause notice, line for line."""
    blocks: list[str] = re.findall(
        r"^```text\n(.*?)^```$", NOTICES_FILE.read_text("utf-8"), flags=re.DOTALL | re.MULTILINE
    )
    assert blocks == [CN105ESPHOME_BSD_NOTICE]


def test_the_agpl_text_is_the_one_fetched_word_for_word() -> None:
    """`enclosure/AGPL-3.0.txt` is the GNU AGPL 3.0 as gnu.org gave it, byte for byte (sha256 taken at the fetch)."""
    data: bytes = AGPL_FILE.read_bytes()
    assert (len(data), hashlib.sha256(data).hexdigest()) == (AGPL_SIZE, AGPL_SHA256)
    lines: list[str] = data.decode("ascii").splitlines()
    assert [line.strip() for line in lines[:2]] == ["GNU AFFERO GENERAL PUBLIC LICENSE", "Version 3, 19 November 2007"]


def test_the_notices_name_the_agpl_text_for_the_3mf_presets_only() -> None:
    """The notices give the AGPL text's place in the 3MF's section, and say it covers those presets and nothing else.

    The README's licence section names it for the same presets, and `enclosure/README.md` says the same where it
    describes the project file.

    """
    text: str = NOTICES_FILE.read_text("utf-8")
    section: str = text[text.index("### `enclosure/output/case/ac_control_case.3mf`") :]
    section = section[: section.index("\n## ")]
    assert f"[`{AGPL_PATH}`]({AGPL_PATH})" in section
    assert "It applies only to Bambu Studio's settings inside the 3MF, not to anything else in this repository." in (
        " ".join(section.split())
    )
    # The README's licence section names it for the same presets.
    readme: str = " ".join(readme_section("## Licence").split())
    assert (
        "filament presets, under the GNU Affero General Public License 3.0, whose text is in "
        f"[`{AGPL_PATH}`]({AGPL_PATH}) and covers those presets only;" in readme
    )
    # The case's own README says it where it describes the project file.
    (project_file,) = [
        line
        for line in (REPO_ROOT / "enclosure" / "README.md").read_text("utf-8").splitlines()
        if line.startswith("**The project file** names system presets")
    ]
    assert project_file.endswith(f" {AGPL_ENCLOSURE_SENTENCE}")


def test_no_top_level_licenses_folder_is_left() -> None:
    """`LICENSE` is the only licence the repository's top folder holds; the AGPL text lies beside the case's files.

    GitHub's licence detector also reads a top-level `LICENSES` folder: with the AGPL text in it, it would report two
    licences for the whole repository. The README's layout names the AGPL text under `enclosure/`, and nowhere else.

    """
    top_level: set[str] = {path.relative_to(REPO_ROOT).parts[0] for path in repository_files()}
    assert sorted(name for name in top_level if name.lower().startswith(("licen", "copying", "unlicen"))) == ["LICENSE"]
    assert AGPL_FILE.is_file()
    layout: list[str] = [line for line in readme_section("## Repository layout").splitlines() if "AGPL" in line]
    assert layout == [AGPL_LAYOUT_LINE]


def test_the_notices_part_on_the_package_names_only_what_the_package_carries() -> None:
    """The part that travels in the wheel names only files the wheel holds, and states MiniSplitPi's notice.

    MiniSplitPi's MIT notice is this project's `LICENSE` with its own copyright line, as its `LICENSE` under
    `docs/references/code/MiniSplitPi/` shows.

    """
    text: str = NOTICES_FILE.read_text("utf-8")
    package: str = text[text.index("\n## In the package\n") : text.index("\n## In the repository only\n")]
    paths: list[str] = named_paths(package)
    assert "src/ac_control/mitsi/LICENSE" in paths
    assert [path for path in paths if not path.startswith("src/ac_control/") and path != "LICENSE"] == []
    assert MINISPLITPI_LICENSE_FILE.read_text("utf-8") == MIT_TEXT.replace(
        "Copyright (c) 2026 Max", "Copyright (c) 2021 Robert H'obbes' Zakon"
    )


def test_every_statement_that_no_swicago_code_is_here_says_how_shared_rules_are_written() -> None:
    """Each "none of its code" statement is followed by the sentence on rules stated in this project's own code.

    The statement is in the reference code's README, the data's README and a test's docstring; the notices say it for
    all the sources at once. Whitespace is folded. This file holds the phrases and is left out.

    """
    places: list[str] = []
    missing: list[str] = []
    for path, text in text_files():
        if path == Path(__file__).resolve():
            continue
        folded: str = " ".join(text.split())
        for match in re.finditer(r"none of its code, is in this [^.]*\.", folded):
            places.append(str(path.relative_to(REPO_ROOT)))
            if not folded[match.end() :].startswith(f" {OWN_CODE_RULE}"):
                missing.append(f"{path.relative_to(REPO_ROOT)}: {match.group(0)}")
    assert sorted(places) == [
        "docs/references/code/README.md",
        "tests/data/swicago/README.md",
        "tests/pi_standalone/test_cn105_reference_frames.py",
    ]
    assert missing == []
    assert NOTICES_OWN_CODE_RULE in " ".join(NOTICES_FILE.read_text("utf-8").split())


def test_the_reference_code_readme_says_what_copying_swicago_in_would_take() -> None:
    """The LGPL's conditions, the Arduino stand-in, relinking, per-architecture wheels, the OTA push."""
    text: str = (REPO_ROOT / "docs" / "references" / "code" / "README.md").read_text("utf-8")
    section: str = " ".join(text[text.index("\n## Not copied: SwiCago/HeatPump\n") :].split())
    for phrase in COPYING_IN_TAKES:
        assert phrase in section, phrase
    assert SWICAGO_NOT_IN_REPOSITORY in section


@pytest.mark.parametrize(("path", "count"), PROVENANCE_DOCUMENTS)
def test_documents_state_the_agents_provenance_exactly(path: str, count: int) -> None:
    """No source text copied, and the rules it shares stated in its own code, in each place it is said.

    Args:
        path: The document.
        count: How many times it states the provenance.

    """
    folded: str = " ".join((REPO_ROOT / path).read_text("utf-8").split()).lower()
    assert folded.count(PROVENANCE_SENTENCE) == count


def test_the_readme_licence_section_links_both_files() -> None:
    """The README's "Licence" section gives the licence's sentence, links both files and states the package licence.

    It says that `docs/references/` holds saved copies of other projects' code and that the web pages are linked, not
    copied; no path it names lies where only private printouts are kept.

    """
    section: str = readme_section("## Licence")
    assert "Licensed under the MIT License — see the [LICENSE](LICENSE) file." in section
    assert "[`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md)" in section
    assert "`MIT AND BSD-2-Clause`" in section
    assert (
        "[`docs/references/`](docs/references/) holds saved copies of other projects' code (MIT and BSD 2-Clause, "
        "with their licence files beside them); the web pages this build draws on are linked, not copied "
        "([`docs/README.md`](docs/README.md#sources));" in " ".join(section.split())
    )
    paths: list[str] = named_paths(section)
    assert [path for path in paths if in_private_place(path)] == []
    assert all((REPO_ROOT / path).exists() for path in paths)


@pytest.mark.parametrize("fact", SWICAGO_LICENCE_FACTS)
def test_the_reference_code_readme_states_swicagos_licence_three_ways(fact: str) -> None:
    """The section on SwiCago/HeatPump gives each of the three statements of its licence.

    Args:
        fact: One statement, as the section words it.

    """
    text: str = (REPO_ROOT / "docs" / "references" / "code" / "README.md").read_text("utf-8")
    section: str = text[text.index("\n## Not copied: SwiCago/HeatPump\n") :]
    assert fact in " ".join(section.split())


def test_the_version_is_the_same_in_the_three_places() -> None:
    """`pyproject.toml`, the fallback in `src/ac_control/__init__.py` and `uv.lock` all give the version."""
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        declared: str = tomllib.load(handle)["project"]["version"]
    init: str = (REPO_ROOT / "src" / "ac_control" / "__init__.py").read_text("utf-8")
    with (REPO_ROOT / "uv.lock").open("rb") as handle:
        locked: list[str] = [
            package["version"] for package in tomllib.load(handle)["package"] if package["name"] == "ac-control"
        ]
    assert (declared, re.findall(r'__version__ = "([^"]+)"', init), locked) == (VERSION, [VERSION], [VERSION])


def test_no_text_file_keeps_the_retired_provenance_or_licence_wording() -> None:
    """No text file of the repository says the agent's module was written from SwiCago or that its licence is GPL-3.0.

    Whitespace is folded so that a phrase wrapped over two lines is found too. This file holds the phrases and is
    left out.

    """
    found: list[str] = []
    checked: int = 0
    for path, text in text_files():
        if path == Path(__file__).resolve():
            continue
        checked += 1
        folded: str = " ".join(text.split()).lower()
        found += [f"{path.relative_to(REPO_ROOT)}: {phrase}" for phrase in RETIRED_WORDING if phrase.lower() in folded]
    assert checked > 100
    assert found == []


def test_no_text_file_keeps_the_absolute_provenance_claims() -> None:
    """No text file says that no code was copied or translated, or that no part of a SwiCago file is here.

    Whitespace is folded so that a phrase wrapped over two lines is found too. This file holds the phrases and is left
    out.

    """
    found: list[str] = []
    for path, text in text_files():
        if path == Path(__file__).resolve():
            continue
        folded: str = " ".join(text.split()).lower()
        found += [f"{path.relative_to(REPO_ROOT)}: {phrase}" for phrase in RETIRED_PROVENANCE if phrase in folded]
    assert found == []


def publication_findings(text: str) -> list[str]:
    """Find the wording retired for publication in a text, whitespace folded and in lower case.

    A typographic apostrophe (U+2019, or U+2018 typed for one) reads as a plain one, and Markdown's emphasis marks (`*`
    and `_`) are dropped, so that a phrase pasted from a word processor or set in italics is found as well.

    Args:
        text: The text.

    Returns:
        The retired phrases it holds, in their order.

    """
    plain: str = re.sub(
        r"[*_]", "", text.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'").replace("\N{LEFT SINGLE QUOTATION MARK}", "'")
    )
    folded: str = " ".join(plain.split()).lower()
    return [phrase for phrase in RETIRED_FOR_PUBLICATION if phrase in folded]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("The owner's\n  condition is then met.", ["the owner's condition"]),
        ("SwiCago's library, AS THE OWNER DECIDED, is copied in.", ["as the owner decided"]),
        ("The closed lid is what makes the\noutside safe.", ["makes the outside safe"]),
        ("The closed lid is what Makes This Place Safe.", ["makes this place safe"]),
        ("Once it is on, the powered board cannot be\ntouched.", ["cannot be touched"]),
        ("in the folder it comes from (no public address\nyet).", ["no public address yet"]),
        ("For a private trial Before\nPublication, build a wheel.", ["before publication"]),
        ("The starter also supports a Git source once the package\n  is published.", ["once the package is published"]),
        ("This build draws on three community\n  write-ups.", ["three community write-ups"]),
        (
            "The owner's condition is then met: as the owner decided, it is copied in.",
            ["the owner's condition", "as the owner decided"],
        ),
        ("The owner\N{RIGHT SINGLE QUOTATION MARK}s condition is then met.", ["the owner's condition"]),
        ("the project\N{LEFT SINGLE QUOTATION MARK}s owner", ["the project's owner"]),
        ("The closed lid makes the *outside* safe.", ["makes the outside safe"]),
        ("On 2026-12-04 the Project's\nOwner decided that SwiCago's code stays out.", ["the project's owner"]),
        ("Once the lid is on, nothing reaches the\nboard, not even a meter's probe.", ["nothing reaches the board"]),
        (
            "The closed lid is why the case may go outside: once it is on, no finger can reach the powered board.",
            ["no finger can reach"],
        ),
        ("Probe the plug's contacts with a __fine__\nprobe.", ["fine probe"]),
        ("Replace `YOUR_ACCOUNT` with the owner of your private Git repository.", []),
        (
            "The closed lid is why the case may go outside: once it is on, no adult's finger can reach the powered "
            "board.",
            [],
        ),
        ("The lid goes on last: once it is on, it covers every hole the readings use.", []),
        ("Probe the plug only through a matching five-pin PA test header (JST `B05B-PASK`).", []),
        ("This build draws on three community pages (two write-ups and a forum thread).", []),
        ("The names are trademarks of their owners; the repository has a public address.", []),
        ("The starter installs `ac-control` from its public Git repository; the package was published before.", []),
    ],
)
def test_each_phrase_retired_for_publication_is_found_and_ordinary_prose_is_not(text: str, found: list[str]) -> None:
    """Each phrase is found in any case, across a line break, with a typographic apostrophe and inside emphasis.

    The sentences that replaced them pass.

    Args:
        text: A probe text.
        found: What the search must report for it.

    """
    assert publication_findings(text) == found


def test_no_public_text_keeps_the_wording_retired_for_publication() -> None:
    """No document, data file, script or package module keeps the wording retired when the repository went public.

    Whitespace is folded so that a phrase wrapped over two lines is found too. The Python files of the test folders are
    left out: they hold retired wording as the literals their guards look for, this file among them.

    """
    found: list[str] = []
    checked: int = 0
    for path, text in text_files():
        relative: str = path.relative_to(REPO_ROOT).as_posix()
        if path.suffix == ".py" and relative.startswith(TEST_FOLDERS):
            continue
        checked += 1
        found += [f"{relative}: {phrase}" for phrase in publication_findings(text)]
    assert checked >= PUBLIC_TEXT_FILES_AT_LEAST
    assert found == []


def test_no_text_file_cites_the_private_working_documents() -> None:
    """No text file of the repository cites a working document that is not part of it, which no reader can follow.

    Whitespace is folded so that a citation wrapped over two lines of prose is found too. The patterns do not match
    their own source, so this file is checked like every other.

    """
    found: list[str] = []
    checked: list[Path] = []
    for path, text in text_files():
        checked.append(path)
        folded: str = " ".join(text.split())
        found += [
            f"{path.relative_to(REPO_ROOT)}: {match.group(0)}"
            for pattern in PRIVATE_CITATIONS
            for match in pattern.finditer(folded)
        ]
    assert len(checked) > 100
    assert Path(__file__).resolve() in checked
    assert found == []


@pytest.mark.parametrize(("index", "probe"), list(enumerate(CITATION_PROBES)))
def test_each_citation_pattern_catches_its_probe_and_none_catches_prose(index: int, probe: tuple[str, bool]) -> None:
    """The pattern at a probe's position catches it; no pattern catches the prose probes.

    Args:
        index: The probe's position, which is that of the pattern it is for.
        probe: The probe as written above, and whether it is a citation.

    """
    written, caught = probe
    text: str = written.replace("_", " ").replace("^", "")
    hits: list[int] = [number for number, pattern in enumerate(PRIVATE_CITATIONS) if pattern.search(text)]
    if caught:
        assert index in hits, (text, hits)
    else:
        assert hits == [], (text, hits)
    assert [caught for _, caught in CITATION_PROBES].count(True) == len(PRIVATE_CITATIONS)


def test_the_wheel_carries_the_licence_files_and_metadata(built: BuiltArchives) -> None:
    """The wheel's `.dist-info/licenses/` holds the three files as they are, and METADATA names them.

    Args:
        built: The archives.

    """
    dist_info: str = f"ac_control-{VERSION}.dist-info"
    for path in LICENSE_FILES:
        assert built.wheel_files[f"{dist_info}/licenses/{path}"] == (REPO_ROOT / path).read_bytes()
    assert built.wheel_files["ac_control/mitsi/LICENSE"] == PORT_LICENSE_FILE.read_bytes()
    fields: list[tuple[str, str]] = metadata_fields(built.wheel_files[f"{dist_info}/METADATA"].decode("utf-8"))
    assert ("Metadata-Version", "2.4") in fields
    assert ("Version", VERSION) in fields
    assert [value for name, value in fields if name == "License-Expression"] == [LICENSE_EXPRESSION]
    assert [value for name, value in fields if name == "License-File"] == LICENSE_FILES
    assert [name for name, _ in fields if name == "License"] == []
    assert [value for name, value in fields if name == "Classifier" and value.startswith("License ::")] == []


def test_the_sdist_carries_the_licence_files_and_metadata(built: BuiltArchives) -> None:
    """The sdist holds the three files where the repository has them, and PKG-INFO names them.

    Args:
        built: The archives.

    """
    for path in LICENSE_FILES:
        assert built.sdist_files[path] == (REPO_ROOT / path).read_bytes()
    fields: list[tuple[str, str]] = metadata_fields(built.sdist_files["PKG-INFO"].decode("utf-8"))
    assert ("Version", VERSION) in fields
    assert [value for name, value in fields if name == "License-Expression"] == [LICENSE_EXPRESSION]
    assert [value for name, value in fields if name == "License-File"] == LICENSE_FILES
    assert [name for name, _ in fields if name == "License"] == []


def test_nothing_from_the_repository_only_folders_travels(built: BuiltArchives) -> None:
    """Neither archive holds anything from `docs/`, `tests/`, `enclosure/`, `deploy/` or `examples/`.

    Args:
        built: The archives.

    """
    assert {name.split("/", 1)[0] for name in built.wheel_names} == WHEEL_TOP_LEVEL
    assert {name.split("/", 1)[0] for name in built.sdist_names} <= SDIST_TOP_LEVEL
    assert {"LICENSE", "THIRD-PARTY-NOTICES.md", "PKG-INFO", "src"} <= {
        name.split("/", 1)[0] for name in built.sdist_names
    }
    for name in built.wheel_names + built.sdist_names:
        assert not name.startswith(REPOSITORY_ONLY), name
    # The AGPL text covers only the 3MF's presets, which neither archive holds, so it travels in neither.
    agpl: bytes = AGPL_FILE.read_bytes()
    assert [name for name, data in built.wheel_files.items() if data == agpl] == []
    assert [name for name, data in built.sdist_files.items() if data == agpl] == []
    assert [name for name in built.wheel_names + built.sdist_names if "AGPL" in name.upper()] == []


def test_the_build_leaves_nothing_behind_in_the_tree(built: BuiltArchives) -> None:
    """`uv build --out-dir` adds no file to the repository and removes none.

    Args:
        built: The archives, with the repository's files before and after the build.

    """
    assert built.tree_after == built.tree_before
    assert len(built.tree_before) > 100
