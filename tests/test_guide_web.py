"""Check the standalone manual, illustrations, PDF download and browser sign-offs."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from typing import Any

import pytest

from docs.hardware import generate_web_guide as web
from tests.guide_support import COMMITTED_PDF

HTML = COMMITTED_PDF.with_suffix(".html")
SITE = HTML.read_text(encoding="utf-8")
MODEL = SITE.split('<script id="manual" type="application/json">', 1)[1].split("</script>", 1)[0]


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
    assert [j["hole"] for j in board["joints"] if j["number"] >= 30] == ["C10", "C12", "J5", "H4", "J3"]
    assert len(board["joints"]) == 34 and len(board["header"]) == 40
    assert [c["key"] for c in data["checks"]] == [f"K{i}" for i in range(1, 13)]
    assert any(p[0].startswith("F1 inline fuse") and p[4] == "Required" for p in data["parts"])
    assert "F1 rating unverified" in SITE
    assert "Never lift protective earth" in SITE
    assert "pins 2, 17 and 14" in data["pages"][19]["gate"]
    assert re.search(r">STOP\s+Bridge</text>", SITE)


def test_browser_blocks_missing_or_bad_readings_before_signoff() -> None:
    """Exercise the JavaScript shipped to builders, including strict voltage limits."""
    node = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node is required on CI")
        pytest.skip("Node is unavailable")
    code = SITE.split("<script>\n", 1)[1].split("</script>", 1)[0]
    cases = """
const assert = require("node:assert/strict");
const tasks = buildTasks(JSON.parse(require("node:fs").readFileSync(0,"utf8")));
const block = (n) => signoffBlock(tasks,n,book);
const book = {13:{}};
for (let k=0;k<12;k++) book[13]["c"+k]=true;
assert.equal(block(13),"");
book[13].c1=false;
assert.match(block(13), /Verify every check/);
assert.match(block(19), /Step 16/);
book[14]={done:true};
book[15]={c0:true,c1:true,f0:"12",f1:"50",f2:"10",f3:""};
for(const value of ["","4.89","5.26","abc","Infinity"]) {
  book[15].f3=value;
  assert.match(block(15),/voltage/);
}
for(const value of ["4.9","5.25"]) {
  book[15].f3=value;
  assert.equal(block(15),"");
}
book[16]={done:true};
book[17]={c0:true,c1:true,c2:true};
assert.match(block(17),/evidence/);
book[18]={done:true};
book[19]={f0:"12",f1:"5.07",f2:"5",f3:"0.49"};
assert.equal(block(19),"");
book[19].f3="0.5";
assert.match(block(19),/voltage/);
"""
    result = subprocess.run(
        [node, "-e", code + cases], input=MODEL, text=True, capture_output=True, timeout=12, check=False
    )
    assert result.returncode == 0, result.stderr
