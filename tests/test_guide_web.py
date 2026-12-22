"""Check the standalone manual, illustrations, PDF download and browser sign-offs."""

from __future__ import annotations

import base64
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


from docs.hardware import generate_web_guide as web
from tests.guide_page_support import MODEL, SITE, run_page
from tests.guide_support import COMMITTED_PDF

_SUPPLY_CHECKS: list[str] = [
    "Power off. Only Pi pins 6 and 4 wired. A10 to pin 14 and A11 to pin 2 both conduct.",
    "Saved cold-start and Wi-Fi traces. No current clipping, voltage dips, heating or resets.",
]
_SUPPLY_FIELDS: list[Any] = [
    "Loaded limit (mA)",
    "Input rise time (ms)",
    "Cold start peak (mA)",
    "Cold pulse (ms)",
    "Idle (mA)",
    "Wi-Fi peak (mA)",
    "Wi-Fi pulse (ms)",
    ["Pi minimum after startup (V)", 4.8, 5.25],
    "Trace reference",
]
# What the log asks on pages 14 to 21, and the limits it holds readings to.
BENCH_CHECKS: dict[int, list[str]] = {
    14: [
        "Continuity from A10 to plug pin 2, C10, E10, D6 and F6.",
        "No sustained beep to A10 from C12, J5, A11 or A5. Probe C12 directly even with the holder empty.",
        "Repeated K1, K2, K3, K4, K6, K7 and K11 after mounting and clamping the jacket.",
    ],
    15: [
        "Supply output is isolated. No unintended connection to chassis or earth through the leads or recorder.",
        "Supply off while wiring. Pin 1 positive, pin 2 return. Pins 3\u20135 insulated individually. No Pi or USB.",
    ],
    16: _SUPPLY_CHECKS,
    17: [
        "Source capacity, fault range and upstream protection verified for this unit.",
        "DC ratings, temperature, repeated startup pulses and worst-case clearing verified against cable and board "
        "limits.",
        "Empty holder secured in red near pin 1. Joints insulated separately and supported.",
    ],
    18: [
        "Empty holder. Pin 1 to C12 open. No short from C12 to A10.",
        "Correct fuse fitted. Pin 1 to C12 conducts. Pin 2 to C10 conducts in both states. K1 and K2 passed.",
        *_SUPPLY_CHECKS,
        "K1 and K2 repeated after testing. Supply, instruments and test header removed. All seven ends taped.",
    ],
    19: [],
    20: ["A11 to Pi pin 2 conducts.", "A5 to Pi pin 17 conducts.", "A10 to Pi pin 14 conducts."],
    21: [],
}
BENCH_FIELDS: dict[int, list[Any]] = {
    14: [],
    15: [
        ["Supply (V)", 11.8, 12.2],
        "Unloaded limit (mA)",
        "Settled current (mA)",
        ["Buck output (V)", 4.9, 5.25],
    ],
    16: _SUPPLY_FIELDS,
    17: [
        "Source limits and reference",
        "Fault current range (A)",
        "Fuse part and rating",
        "Holder part",
        "Clearing calculation reference",
        "Verified by / date",
    ],
    18: [["Fused buck, unloaded (V)", 4.9, 5.25], *_SUPPLY_FIELDS],
    19: [
        ["CN105 input (V)", 9, 13],
        ["Buck output (V)", 4.9, 5.25],
        ["Unit 5 V (V)", 4.5, 5.5],
        ["Unpowered LV (V)", 0, 0.5, True],
    ],
    20: [],
    21: [
        ["Loaded input (V)", 9, 13],
        ["Loaded Pi supply (V)", 4.8, 5.25],
        "Serial speed and status",
        "First day observations",
    ],
}
REPOSITORY: Path = Path(__file__).resolve().parent.parent
# The holes of joints 1 to 34, in their order.
JOINTS: tuple[str, ...] = (
    *("B6", "B10", "J9", "J15", "E10", "E11", "E12", "E13", "D3", "D4", "D5", "D6", "D7", "D8"),
    *("F3", "F4", "F5", "F6", "F7", "F8", "H15", "H16", "A3", "A4", "A5", "A10", "A11", "I9", "J16"),
    *("C10", "C12", "J5", "H4", "J3"),
)


def test_standalone_manual_matches_its_sources() -> None:
    """A committed edit to either edition must reach the file used at the bench."""
    assert SITE == web.render_html(), "Run make web-guide and commit the PDF and HTML together."
    assert "@@" not in SITE
    assert not re.search(r"<(?:link|script|img|iframe)\b[^>]*(?:src|href)=", SITE)
    payload = SITE.split("data:application/pdf;base64,", 1)[1].split('"', 1)[0]
    assert base64.b64decode("".join(payload.split()), validate=True) == COMMITTED_PDF.read_bytes()


def test_all_sheets_and_enlargements_are_present() -> None:
    """Locate the heading of every panel inside its own crop, including the mirrored solder maps."""
    sheets = re.findall(r'<template id="page-(\d+)">\s*(.*?)\s*</template>', SITE, re.S)
    assert [int(key) for key, _ in sheets] == list(range(1, 23))
    pages = json.loads(MODEL)["pages"]
    assert len(pages) == 22
    assert [p["number"] for p in pages if p["gate"]] == list(range(3, 22))
    assert len({p["key"] for p in pages}) == 22
    assert sum(len(p["panels"]) for p in pages) == 78
    for page, (number, svg) in zip(pages, sheets, strict=True):
        art = ET.fromstring(svg)
        assert art.get("viewBox") == "0 0 612 792"
        assert page["number"] == int(number)
        assert page["title"] == art.get("aria-label")
        for title, (left, top, width, height) in page["panels"]:
            (heading,) = [
                x
                for x in art.iter("{http://www.w3.org/2000/svg}text")
                if x.text == title and x.get("font-size") == "10"
            ]
            position = re.match(r"translate\(([.\d]+) ([.\d]+)\)", heading.attrib["transform"])
            assert position
            assert 0 <= left < float(position[1]) < left + width <= 612
            assert 0 <= top < 792 - float(position[2]) < top + height <= 792


def test_inspection_targets_and_fuse_are_in_the_download() -> None:
    """Keep printed and interactive locations independently pinned to the intended board."""
    data: dict[str, Any] = json.loads(MODEL)
    board = data["board"]
    assert [(w["pin"], w["hole"]) for w in board["wires"]] == [
        (8, "A3"),
        (10, "A4"),
        (1, "A5"),
        (6, "A10"),
        (4, "A11"),
        (11, "I9"),
        (9, "J16"),
    ]
    assert board["pads"]["F1.out"] == "C12"
    assert board["pads"]["CN105.2"] == "C10"
    assert [(j["number"], j["hole"]) for j in board["joints"]] == list(enumerate(JOINTS, 1))
    # Case mm. Pin 1 is at the microSD end, in the row away from the interface board.
    assert len(board["header"]) == 40
    ends: list[list[float]] = [board["header"][pin - 1] for pin in (1, 2, 39, 40)]
    assert ends == [[-24.13, -11.27], [-24.13, -8.73], [24.13, -11.27], [24.13, -8.73]]
    assert [c["key"] for c in data["checks"]] == [f"K{i}" for i in range(1, 13)]
    assert any(p[0].startswith("F1 inline fuse") and p[4] == "Required" for p in data["parts"])
    assert "F1 rating unverified" in SITE
    assert "Never lift protective earth" in SITE
    assert "pins 2, 17 and 14" in data["pages"][19]["gate"]
    assert re.search(r">STOP\s+Bridge</text>", SITE)


def test_log_asks_for_the_bench_checks_and_limits() -> None:
    """Every hand-typed check and limit of pages 14 to 21, and the limited or new readings of pages 5 and 10."""
    tasks: dict[str, Any] = json.loads(
        run_page("""
const world = {};
vm.runInNewContext(SCRIPT + ";globalThis.tasks = buildTasks(" + MODEL + ")", world);
console.log(JSON.stringify(world.tasks));
""")
    )
    assert {n: [text for (text,) in tasks[str(n)]["checks"]] for n in range(14, 22)} == BENCH_CHECKS
    assert {n: tasks[str(n)]["fields"] for n in range(14, 22)} == BENCH_FIELDS
    assert tasks["5"]["fields"] == [["50 mm scale bar (mm)", 49.7, 50.3], ["Worst hole error (mm)", 0, 0.3]]
    assert tasks["10"]["fields"] == [
        "Measured run (mm)",
        "Cable cut (mm)",
        "Space for the F1 holder and joints, L \u00d7 W \u00d7 D (mm)",
    ]


def test_browser_blocks_missing_or_bad_readings_before_signoff() -> None:
    """Exercise the JavaScript shipped to builders, including strict voltage limits."""
    cases = """
const world = {};
vm.runInNewContext(SCRIPT + ";Object.assign(globalThis, {signoffBlock, tasks: buildTasks(" + MODEL + ")})", world);
const block = (n) => world.signoffBlock(world.tasks,n,book);
const book = {13:{}};
for (let k=0;k<12;k++) book[13]["c"+k]=true;
assert.equal(block(13),"");
book[13].c1=false;
assert.match(block(13), /Verify every check/);
assert.match(block(19), /Step 16/);
book[14]={done:true};
book[5]={f0:"50",f1:"0.3"};
assert.equal(block(5),"");
for(const [scale,error] of [["49.6","0"],["50.4","0"],["50","0.31"],["50","-0.1"],["","0"],["50",""]]) {
  book[5]={f0:scale,f1:error};
  assert.match(block(5),/stated range/);
  assert.doesNotMatch(block(5),/volt/);
}
book[15]={c0:true,c1:true,f0:"12",f1:"50",f2:"10",f3:""};
for(const value of ["","4.89","5.26","abc","Infinity"]) {
  book[15].f3=value;
  assert.match(block(15),/stated range/);
}
for(const value of ["4.9","5.25"]) {
  book[15].f3=value;
  assert.equal(block(15),"");
}
for(const value of ["11.7","12.3"]) {
  book[15].f0=value;
  assert.match(block(15),/stated range/);
}
book[16]={done:true};
book[17]={c0:true,c1:true,c2:true};
assert.match(block(17),/evidence/);
book[18]={done:true};
book[19]={f0:"12",f1:"5.07",f2:"5",f3:"0.49"};
assert.equal(block(19),"");
book[19].f3="0.5";
assert.match(block(19),/stated range/);
"""
    run_page(cases)


def test_a_failed_check_or_an_edited_reading_clears_the_later_sign_offs() -> None:
    """Unticking K3 clears pages 14 to 21, a changed reading clears its own page, and a blocked gate is disabled."""
    run_page("""
const tab = open();
for (let n = 3; n <= 21; n++) sign(tab, n);
assert.equal(tab.score(), "19/19");
tab.go(15);
tab.type(tab.fields()[3], "5.1");
assert.equal(tab.gate().checked, false);
assert.equal(tab.gate().disabled, false);
assert.deepEqual(signed(), [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]);
tab.type(tab.fields()[3], "5.3");
assert.equal(tab.gate().disabled, true);
for (let n = 15; n <= 21; n++) sign(tab, n);
tab.go(13);
tab.tick(tab.checks()[2], false);
assert.equal(tab.gate().disabled, true);
assert.equal(tab.gate().checked, false);
assert.deepEqual(signed(), [3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
assert.equal(tab.score(), "10/19");
for (let n = 14; n <= 21; n++) {
  tab.go(n);
  assert.equal(tab.gate().disabled, true, "page " + n);
}
""")


def test_turning_pages_writes_nothing_and_a_loaded_log_is_checked_first() -> None:
    """Only a change to the log reaches the store, and a stored sign-off without its checks does not count."""
    run_page("""
let tab = open();
for (let n = 1; n <= 22; n++) tab.go(n);
assert.equal(shared.writes, 0);
assert.equal(shared.text, null);
for (let n = 3; n <= 21; n++) sign(tab, n);
const log = JSON.parse(shared.text);
log.units[0].book[5].f0 = "40";
log.units[0].book[13].c2 = false;
shared.text = JSON.stringify(log);
const writes = shared.writes, text = shared.text;
shared.tabs = [];
tab = open();
assert.equal(tab.score(), "9/19");
for (let n = 1; n <= 22; n++) tab.go(n);
assert.equal(shared.writes, writes);
assert.equal(shared.text, text);
""")


def test_two_tabs_keep_each_others_work() -> None:
    """A tab takes over what the other one wrote, on its own controller, and answers with no write of its own."""
    run_page("""
const a = open(), b = open();
for (let n = 3; n <= 13; n++) { sign(a, n); deliver(); }
assert.equal(b.score(), "11/19");
b.go(13);
b.tick(b.checks()[2], false);
let writes = shared.writes;
deliver();
assert.equal(shared.writes, writes);
assert.equal(a.score(), "10/19");
a.go(12);
a.go(13);
assert.equal(a.checks()[2].checked, false);
assert.deepEqual(signed(), [3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
// Each tab stays on its own controller.
b.newController();
deliver();
sign(b, 4);
deliver();
assert.match(a.$("log-title").textContent, /^Controller 1/);
assert.match(b.$("log-title").textContent, /^Controller 2/);
a.go(6);
a.tick(a.gate(), false);
deliver();
assert.deepEqual(signed(0), [3, 4, 5, 7, 8, 9, 10, 11, 12]);
assert.deepEqual(signed(1), [4]);
// A tab that missed the event looks again when it becomes visible. It leaves its page alone if nothing changed.
a.go(4);
b.go(4);
b.type(b.fields()[0], "ac-den");
a.pending = false;
const before = a.gate();
a.fire("visibilitychange");
assert.notEqual(a.gate(), before);
const current = a.gate();
writes = shared.writes;
a.fire("visibilitychange");
a.fire("storage");
assert.equal(a.gate(), current);
assert.equal(shared.writes, writes);
// Its own last write is not news to a tab.
a.type(a.fields()[1], "180");
assert.notEqual(shared.writes, writes);
a.fire("visibilitychange");
assert.equal(a.gate(), current);
a.rename("Den");
assert.equal(JSON.parse(shared.text).units[0].name, "Den");
a.newController();
assert.equal(JSON.parse(shared.text).units.length, 3);
assert.equal(JSON.parse(shared.text).units[1].book[4].f0, "ac-den");
""")


def test_phone_panels_are_wide_enough_to_read() -> None:
    """A full-width panel is about two 390 px screens wide on a phone. The desktop fits it to the column."""
    run_page("""
const width = (tab, panel) => {
  tab.go(13);
  tab.$("panels").value = panel;
  tab.$("panels").onchange();
  return tab.$("art").children[0].style.width;
};
const phone = open(390), desktop = open();
assert.equal(width(phone, 1), "max(min(100%, 1151px), 795px)");
assert.equal(width(phone, -1), "min(100%, 1285px)");
assert.equal(width(desktop, 1), "min(100%, 1151px)");
phone.$("read").onclick();
assert.equal(phone.$("art").children[0].style.width, "max(min(100%, 1151px), 795px)");
""")


def test_the_note_beside_the_log_says_what_can_delete_it() -> None:
    """A saved file's log is lost by moving the file. A website's log is deleted by Safari after seven days."""
    run_page("""
const note = tab => [tab.$("storage").textContent, (tab.$("log").onclick(), tab.$("drawer-content").textContent)];
const saved = "Saved in this browser only. Export the check log before moving or replacing this file.";
const online = "Saved in this browser only. Export the check log when you stop: Safari deletes it after seven days "
  + "without a visit.";
for (const [protocol, text] of [["file:", saved], ["https:", online], ["http:", online]]) {
  const [beside, inside] = note(open(1300, protocol));
  assert.equal(beside, text);
  assert.ok(inside.includes(text), protocol);
}
const tab = open(390, "https:");
tab.go(4);
shared.refuses = true;
tab.type(tab.fields()[0], "ac-den");
assert.equal(note(tab)[0], "Local storage unavailable. Export the check log before closing this tab.");
""")


def test_documents_link_the_website_and_the_file_for_use_without_a_network() -> None:
    """GitHub shows the file's source as text, so whoever wants the file has to download it from its page."""
    file: str = (
        "https://github.com/mxlei01/ac-control/blob/master/docs/hardware/ac-control-soldering-and-setup-guide.html"
    )
    for name in ("README.md", "docs/README.md"):
        text: str = (REPOSITORY / name).read_text(encoding="utf-8")
        assert text.count("[**Interactive build guide**](https://mxlei01.github.io/ac-control/)") == 1, name
        assert text.count("ac-control-soldering-and-setup-guide.html)") == text.count(f"]({file})") == 1, name
        assert "press **Download raw file** and open the saved file in a" in text, name
        assert "Safari deletes it after seven days without a visit" in text, name


def test_board_explorer_mirrors_the_underside_and_rings_the_probe_holes() -> None:
    """Row 1 is on the right from below, and page 19 rings the holes that its own table names."""
    drawn: dict[str, Any] = json.loads(
        run_page("""
const tab = open();
const pen = tab.$("board").pen;
// The row numbers and column letters printed on the board, in their two colours.
function look(show) {
  pen.labels.length = pen.rings.length = 0;
  show();
  return pen.labels.filter(l => /^([A-J]|\\d+)$/.test(l.text) && ["#e4f0f7", "#ffb776"].includes(l.colour));
}
const x = (labels, row) => labels.find(l => l.text === row).x;
const top = look(() => tab.go(19));
const rings = {};
for (const {at, colour} of pen.rings) {
  if (!["#087969", "#d12339"].includes(colour)) continue;
  const row = top.find(l => /\\d/.test(l.text) && Math.abs(l.x - at[0]) < 0.5);
  const column = top.find(l => /[A-J]/.test(l.text) && Math.abs(l.y - at[1]) < 0.5);
  (rings[colour] ||= []).push(column.text + row.text);
}
const below = look(() => tab.view("bottom"));
console.log(JSON.stringify({rings, above: [x(top, "1"), x(top, "17")], below: [x(below, "1"), x(below, "17")]}));
""")
    )
    assert drawn["above"][0] < 450 < drawn["above"][1]
    assert drawn["below"][0] > 450 > drawn["below"][1]
    assert drawn["rings"] == {
        "#087969": ["A6", "C6"],
        "#d12339": ["A12", "B12", "B11", "C11", "G5", "H5", "I5", "B5", "C5"],
    }
    page: str = SITE.split('<template id="page-19">', 1)[1].split("</template>", 1)[0]
    for holes in ("A6 or C6", "A12 or B12", "B11 or C11", "G5, H5 or I5", "B5 or C5"):
        assert f">{holes}<" in page or f"): {holes}<" in page
