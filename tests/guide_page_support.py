"""Run the web guide's own script under node against a small stand-in for the browser page."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from tests.guide_support import COMMITTED_PDF

SITE: str = COMMITTED_PDF.with_suffix(".html").read_text(encoding="utf-8")
MODEL: str = SITE.split('<script id="manual" type="application/json">', 1)[1].split("</script>", 1)[0]
SCRIPT: str = SITE.split("<script>\n", 1)[1].split("</script>", 1)[0]

# Each open() is one browser tab: its own page and its own run of the script. The tabs share one store, and a write in
# one raises the storage event in the others, as a browser does. The canvas notes the labels and rings drawn on it.
STAND_IN_JS: str = r"""
"use strict";
const assert = require("node:assert/strict");
const vm = require("node:vm");
const [SCRIPT, MODEL] = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const KEY = "ac-control.build.v1";
const shared = {text: null, writes: 0, tabs: []};

class El {
  constructor(tag) {
    Object.assign(this, {tag, children: [], className: "", own: "", value: "", attrs: {}, style: {}, open: false});
    this.classList = {toggle() {}};
    this.content = {firstElementChild: this};
    this.clientWidth = 900;
    this.clientHeight = 700;
  }
  get textContent() { return this.own + this.children.map(c => c.textContent).join(""); }
  set textContent(text) { this.own = String(text); this.children = []; }
  append(...items) { this.children.push(...items); }
  prepend(...items) { this.children.unshift(...items); }
  replaceChildren(...items) { this.children = items; }
  add(item) { this.children.push(item); }
  get selectedOptions() { return this.children.filter(o => String(o.value) === String(this.value)); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  removeAttribute(name) { delete this.attrs[name]; }
  cloneNode() { return new El(this.tag); }
  showModal() { this.open = true; }
  close() { this.open = false; }
  setCustomValidity() {}
  scrollIntoView() {}
  focus() {}
  addEventListener() {}
  getContext() { return this.pen ||= newPen(); }
  all() { return this.children.flatMap(c => [c, ...c.all()]); }
}
function newPen() {
  const own = {labels: [], rings: [], at: null};
  own.beginPath = () => { own.at = null; };
  own.ellipse = (x, y) => { own.at = [x, y]; };
  own.stroke = () => { if (own.at) own.rings.push({at: own.at, colour: own.strokeStyle}); };
  own.fillText = (text, x, y) => own.labels.push({text: String(text), x, y, colour: own.fillStyle});
  own.createLinearGradient = own.createRadialGradient = () => ({addColorStop() {}});
  return new Proxy(own, {get: (t, name) => name in t ? t[name] : () => {}});
}

function open(width = 1300, protocol = "file:") {
  const ids = {}, heard = {};
  const $ = id => ids[id] ||= new El(id);
  $("manual").textContent = MODEL;
  const tab = {$, heard};
  const views = ["top", "bottom"].map(view => Object.assign(new El("button"), {dataset: {view}}));
  tab.view = name => views.find(b => b.dataset.view === name).onclick();
  const listen = (kind, act) => (heard[kind] ||= []).push(act);
  const world = {
    console,
    document: {getElementById: $, createElement: tag => new El(tag),
      querySelectorAll: selector => selector === "[data-view]" ? views : [],
      addEventListener: listen, visibilityState: "visible"},
    window: {innerWidth: width, addEventListener: listen, scrollTo() {}},
    location: {hash: "", protocol},
    history: {replaceState() {}},
    localStorage: {
      getItem: () => shared.text,
      setItem(key, text) {
        if (shared.refuses) throw new Error("no storage");
        assert.equal(key, KEY);
        shared.writes++;
        if (shared.writes > 5000) throw new Error("the tabs answer each other without end");
        if (text === shared.text) return;
        shared.text = text;
        for (const other of shared.tabs) if (other !== tab) other.pending = true;
      },
    },
    Option: function (text, value) { return Object.assign(new El("option"), {own: String(text), value}); },
    ResizeObserver: class { observe() {} },
  };
  shared.tabs.push(tab);
  vm.runInNewContext(SCRIPT, world);
  tab.fire = kind => (heard[kind] || []).forEach(act => act({key: KEY, newValue: shared.text}));
  tab.go = n => { $("steps").value = n; $("steps").onchange(); };
  tab.inputs = () => $("entries").all().filter(e => e.tag === "input");
  tab.gate = () => $("entries").children.find(e => e.className === "check gate").children[0];
  tab.checks = () => tab.inputs().filter(e => e.type === "checkbox" && e !== tab.gate());
  tab.fields = () => tab.inputs().filter(e => e.type !== "checkbox");
  tab.tick = (box, on = true) => { box.checked = on; box.onchange(); };
  tab.type = (field, text) => { field.value = text; field.oninput(); };
  tab.score = () => $("score").textContent;
  tab.rename = text => {
    $("log").onclick();
    tab.type($("drawer-content").all().find(e => e.tag === "input"), text);
    $("close").onclick();
  };
  tab.newController = () => {
    $("log").onclick();
    $("drawer-content").all().find(e => e.tag === "button" && e.textContent === "+ New controller").onclick();
    $("close").onclick();
  };
  return tab;
}
// Hand out the storage events until no tab writes any more.
function deliver() {
  for (let round = 0; shared.tabs.some(t => t.pending); round++) {
    assert.ok(round < 10, "the tabs answer each other without end");
    for (const tab of shared.tabs.filter(t => t.pending)) { tab.pending = false; tab.fire("storage"); }
  }
}
const READINGS = {
  5: ["50", "0.2"], 15: ["12", "60", "8", "5.07"], 16: ["600", "2", "300", "1", "70", "270", "3", "4.95", "t"],
  17: ["a", "b", "c", "d", "e", "f"], 18: ["5.07", "600", "2", "300", "1", "70", "270", "3", "4.95", "t"],
  19: ["12.1", "5.07", "5", "0.1"], 21: ["12", "5.05", "", ""],
};
function sign(tab, n) {
  tab.go(n);
  tab.checks().forEach(box => tab.tick(box));
  (READINGS[n] || []).forEach((text, i) => tab.type(tab.fields()[i], text));
  assert.equal(tab.gate().disabled, false, "page " + n);
  tab.tick(tab.gate());
}
const signed = (unit = 0) => Object.entries(JSON.parse(shared.text).units[unit].book)
  .filter(([, row]) => row.done).map(([n]) => Number(n));
"""


def run_page(scenario: str) -> str:
    """Run a scenario against the guide's script in the stand-in page.

    Args:
        scenario: JavaScript that opens tabs with `open()` and asserts what they do.

    Returns:
        What the scenario printed.

    """
    node: str | None = shutil.which("node")
    if not node:
        if "CI" in os.environ:
            pytest.fail("Node is required on CI")
        pytest.skip("Node is unavailable")
    result: subprocess.CompletedProcess[str] = subprocess.run(
        [node, "-e", STAND_IN_JS + scenario],
        input=json.dumps([SCRIPT, MODEL]),
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout
