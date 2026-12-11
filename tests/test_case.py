"""Check the controller case: the base and lid the CAD builds, the committed STLs and the Bambu Studio project.

The case script runs against recording stand-ins for Blender, so neither Blender nor Bambu Studio is needed. The
committed STLs are read with the standard library, and so is every committed output when it is searched for a home
folder's path. The printability checker runs on the committed STLs and on shapes made here that must fail. Two tests
compare the project with the Bambu Studio presets installed on this Mac and are skipped where Studio is not installed.

"""

from __future__ import annotations

import importlib.util
import json
import math
import re
import struct
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from compression import zstd
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple, TypeAlias
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest

from tests.guide_support import tall_led_phrases

Point: TypeAlias = tuple[float, float]
Vertex: TypeAlias = tuple[float, float, float]
Triangle: TypeAlias = tuple[Vertex, Vertex, Vertex]

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
CASE_SCRIPT: Path = REPO_ROOT / "enclosure" / "generate_case.py"
EXPORT_SCRIPT: Path = REPO_ROOT / "enclosure" / "export_bambu_project.py"
CHECK_SCRIPT: Path = REPO_ROOT / "enclosure" / "check_printability.py"
RENDER_SCRIPT: Path = REPO_ROOT / "enclosure" / "render_pictures.py"
SLICE_SCRIPT: Path = REPO_ROOT / "enclosure" / "slice_project.py"
SHELL_SCRIPT: Path = REPO_ROOT / "enclosure" / "generate_shell.py"
ENCLOSURE_OUTPUT: Path = REPO_ROOT / "enclosure" / "output"
CASE_OUTPUT: Path = REPO_ROOT / "enclosure" / "output" / "case"
# The folder the case's files lived in before they were renamed.
OLD_OUTPUT: Path = REPO_ROOT / "enclosure" / "output" / "bench"
BASE_STL: Path = CASE_OUTPUT / "case_base.stl"
LID_STL: Path = CASE_OUTPUT / "case_lid.stl"
PROJECT_3MF: Path = CASE_OUTPUT / "ac_control_case.3mf"
# Everything the case build leaves in its output folder: two STLs, the scene, the project and the README pictures.
OUTPUT_FILES: frozenset[str] = frozenset(
    {
        "case_base.stl",
        "case_lid.stl",
        "case.blend",
        "ac_control_case.3mf",
        "case-assembled.jpg",
        "case-plate.jpg",
    }
)
# File names of the earlier designs' parts, projects and pictures, and the old names of this case's files. None of
# them may be written or named again.
RETIRED_FILES: tuple[str, ...] = (
    "bench_base.stl",
    "bench_panel_lid.stl",
    "ac_control_bench.3mf",
    "ac_control_panel.3mf",
    "ac_control_panel-bambu.jpg",
    "bench_case-blender.jpg",
    "bench_base_solder.stl",
    "bench_lid.stl",
    "bench_case.blend",
    "ac_control_solder.3mf",
    "bench_case-assembled.jpg",
    "ac_control_solder-plate.jpg",
)
BASE: str = "01 | Base"
LID: str = "02 | Lid"
# Tensility 30-01283 five-core cable: 4.80 mm nominal jacket, +/- 0.3 mm.
JACKET: float = 4.8
JACKET_TOLERANCE: float = 0.3
# The widest cable tie the floor tie takes, and the thickness of such a tie.
TIE_WIDTH: float = 2.5
TIE_THICKNESS: float = 1.1
# The Pi Zero 2 W's and Zero W's board outline in plan.
PI_BOARD: tuple[float, float] = (65.0, 30.0)
# The Pi Zero's micro-USB and mini-HDMI sockets stand about 1 mm proud of the board's edge.
SOCKET_OVERHANG: float = 1.0
# The ElectroCookie mini's solder holes (its dimension drawing): 0.1 in apart along a row and across a half, rows 1 to
# 17 with row 9 in the middle, and the centres of columns E and F 0.3 in apart, one on each side of the centre line.
HOLE_PITCH: float = 2.54
MIDDLE_ROW: int = 9
E_TO_F: float = 7.62
# The board's centre in the case, row 1 at -X and column A towards the Pi (-Y).
BOARD_CENTRE: tuple[float, float] = (0.0, 17.0)
# Round 3 specification, section 2.1 (corrected after the safety review): one 8.0 mm opening straight above the LED in
# holes H15 and H16, at case (16.51, 25.89); the LED's rim 2 mm above the board, as before the round.
LED_OPENING_DIAMETER: float = 8.0
LED_OPENING_CENTRE: Point = (16.51, 25.89)
LED_RIM_ABOVE_BOARD: float = 2.0
# Everlight MV5754A, from the datasheet DigiKey links for the part: its drawing gives the height, at most 8.89 mm from
# the underside of the rim to the tip, and its table the 24° viewing angle. DigiKey's page,
# https://www.digikey.com/en/products/detail/everlight-electronics-co-ltd/MV5754A/2675612, gives the same: "Height
# (Max) 8.89mm" and "Viewing Angle 24°".
LED_HEIGHT: float = 8.89
LED_VIEWING_ANGLE: float = 24.0
# A tie pulled up into the groove under the floor must stay at least this far inside the bottom face, so the case
# sits flat.
TIE_INSIDE_BOTTOM: float = 0.2
# Bambu Studio's command line on macOS, and its system presets. Tests that read them skip where it is not installed.
STUDIO_PROFILES: Path = Path("/Applications/BambuStudio.app/Contents/Resources/profiles/BBL")
CORE_3MF: str = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PRODUCTION_3MF: str = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
# A printed vertex counts as lying on a feature when it is within this distance of it, in mm.
ON_FEATURE: float = 1e-3


class Cylinder(NamedTuple):
    """A vertical cylinder the script built, as its radius, centre in plan and Z range."""

    name: str
    radius: float
    x: float
    y: float
    low: float
    high: float


class Box(NamedTuple):
    """An axis-aligned box the script built, as its size and centre."""

    name: str
    size: tuple[float, float, float]
    center: tuple[float, float, float]


class Blank(NamedTuple):
    """A chamfered outer shell the script built."""

    name: str
    length: float
    width: float
    corner: float
    bottom: float
    top: float


class Slot(NamedTuple):
    """The U-shaped cable slot cutter, with the arguments the script passed for it."""

    name: str
    center_y: float
    width: float
    bottom: float
    top: float
    x_inner: float
    x_outer: float


class Groove(NamedTuple):
    """The tie groove's cutter, with the arguments the script passed for it."""

    name: str
    x: float
    center_y: float
    length: float


class Operation(NamedTuple):
    """One boolean step: the solid changed, the solid cut from or fused to it, and the mode."""

    target: str
    cutter: str
    mode: str


class _Solid(str):
    """Name standing in for a Blender object; it also takes the attributes the script sets on one."""

    users_collection: list[MagicMock]

    def __new__(cls, name: str) -> _Solid:
        """Create the stand-in with one owning collection, as a new Blender object has.

        Args:
            name: Object name.

        Returns:
            The stand-in.

        """
        solid: _Solid = super().__new__(cls, name)
        solid.users_collection = [MagicMock()]
        return solid


def _r(value: float) -> float:
    """Round away float noise so that equal positions compare equal.

    Args:
        value: A length in mm.

    Returns:
        The length rounded to a micrometre fraction.

    """
    return round(value, 6)


class _Recorder:
    """Stand-in for the Blender helpers the case script calls, recording every solid and boolean step."""

    def __init__(self) -> None:
        """Start with nothing recorded."""
        self.cylinders: list[Cylinder] = []
        self.boxes: list[Box] = []
        self.blanks: list[Blank] = []
        self.slots: list[Slot] = []
        self.grooves: list[Groove] = []
        self.operations: list[Operation] = []

    def clear(self) -> None:
        """Forget everything recorded so far."""
        for recorded in (self.cylinders, self.boxes, self.blanks, self.slots, self.grooves, self.operations):
            recorded.clear()

    def create_cylinder(self, name: str, radius: float, depth: float, location: tuple[float, float, float]) -> _Solid:
        """Record a vertical cylinder.

        Args:
            name: Object name.
            radius: Radius in mm.
            depth: Height in mm.
            location: Centre in mm.

        Returns:
            The stand-in object.

        """
        x, y, z = location
        self.cylinders.append(Cylinder(name, _r(radius), _r(x), _r(y), _r(z - depth / 2), _r(z + depth / 2)))
        return _Solid(name)

    def create_box(self, name: str, size: tuple[float, float, float], location: tuple[float, float, float]) -> _Solid:
        """Record a box.

        Args:
            name: Object name.
            size: Size in mm.
            location: Centre in mm.

        Returns:
            The stand-in object.

        """
        self.boxes.append(
            Box(name, (_r(size[0]), _r(size[1]), _r(size[2])), (_r(location[0]), _r(location[1]), _r(location[2])))
        )
        return _Solid(name)

    def apply_boolean(self, target: object, cutter: object, operation: str = "DIFFERENCE") -> None:
        """Record which solid is cut from, or fused to, which.

        Args:
            target: Solid being changed.
            cutter: Solid cut from or fused to it.
            operation: Boolean mode.

        """
        self.operations.append(Operation(str(target), str(cutter), operation))

    def shell_blank(self, name: str, length: float, width: float, corner: float, bottom: float, top: float) -> _Solid:
        """Record a chamfered outer shell.

        Args:
            name: Object name.
            length: Length in X.
            width: Width in Y.
            corner: Chamfer setback.
            bottom: Lower Z.
            top: Upper Z.

        Returns:
            The stand-in object.

        """
        self.blanks.append(Blank(name, _r(length), _r(width), _r(corner), _r(bottom), _r(top)))
        return _Solid(name)

    def cable_slot_cutter(
        self, name: str, center_y: float, width: float, bottom: float, top: float, x_inner: float, x_outer: float
    ) -> _Solid:
        """Record the cable slot cutter.

        Args:
            name: Object name.
            center_y: Slot centre in Y.
            width: Slot width.
            bottom: Lowest point of the round bottom.
            top: Upper end of the straight sides.
            x_inner: Cutter end inside the case.
            x_outer: Cutter end outside the case.

        Returns:
            The stand-in object.

        """
        self.slots.append(Slot(name, _r(center_y), _r(width), _r(bottom), _r(top), _r(x_inner), _r(x_outer)))
        return _Solid(name)

    def tie_groove_cutter(self, name: str, x: float, center_y: float, length: float) -> _Solid:
        """Record the tie groove's cutter.

        Args:
            name: Object name.
            x: Groove centre in X.
            center_y: Groove centre in Y.
            length: Groove length along Y.

        Returns:
            The stand-in object.

        """
        self.grooves.append(Groove(name, _r(x), _r(center_y), _r(length)))
        return _Solid(name)


def _load_case(monkeypatch: pytest.MonkeyPatch, stand_in_slot: bool = True) -> tuple[ModuleType, _Recorder]:
    """Import the case script with recording stand-ins in place of Blender, without building anything.

    Args:
        monkeypatch: Restores `sys.modules` and `sys.path` afterwards.
        stand_in_slot: Record the cable slot and tie groove cutters instead of running the script's own mesh builders.

    Returns:
        The loaded script and the recorder that will hold what it builds.

    """
    recorder: _Recorder = _Recorder()
    cad: ModuleType = ModuleType("enclosure.generate_shell")
    cad.__dict__.update(
        create_cylinder=recorder.create_cylinder,
        create_box=recorder.create_box,
        apply_boolean=recorder.apply_boolean,
    )
    mathutils: ModuleType = ModuleType("mathutils")
    mathutils.__dict__.update(Matrix=MagicMock(), Vector=MagicMock())
    for name, module in (
        ("bpy", ModuleType("bpy")),
        ("bmesh", ModuleType("bmesh")),
        ("mathutils", mathutils),
        ("enclosure.generate_shell", cad),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    # The script puts the repository root on sys.path when it is imported.
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec: ModuleSpec | None = importlib.util.spec_from_file_location("controller_case_under_test", CASE_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    script: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "shell_blank", recorder.shell_blank)
    if stand_in_slot:
        monkeypatch.setattr(script, "cable_slot_cutter", recorder.cable_slot_cutter)
        monkeypatch.setattr(script, "tie_groove_cutter", recorder.tie_groove_cutter)
    return script, recorder


def _cylinders(solids: list[Cylinder], name: str) -> list[Cylinder]:
    """Select the recorded cylinders with one name.

    Args:
        solids: Recorded cylinders.
        name: Object name used in the case script.

    Returns:
        The matching cylinders.

    """
    found: list[Cylinder] = [solid for solid in solids if solid.name == name]
    assert found, f"The case CAD no longer builds {name!r}."
    return found


def _boxes(solids: list[Box], name: str) -> list[Box]:
    """Select the recorded boxes with one name.

    Args:
        solids: Recorded boxes.
        name: Object name used in the case script.

    Returns:
        The matching boxes.

    """
    found: list[Box] = [solid for solid in solids if solid.name == name]
    assert found, f"The case CAD no longer builds {name!r}."
    return found


def _mini_holes(script: ModuleType) -> tuple[list[Point], list[Point]]:
    """Derive the board's mounting-hole centres in case coordinates from its hole spans.

    Args:
        script: Loaded case script.

    Returns:
        The two 3.2 mm centre holes and the four 2.2 mm corner holes.

    """
    centre: list[Point] = [(_r(sx * script.MINI_CENTER_HOLE_SPAN / 2), _r(script.BOARD_Y)) for sx in (-1, 1)]
    corners: list[Point] = [
        (_r(sx * script.MINI_CORNER_HOLE_SPAN_X / 2), _r(script.BOARD_Y + sy * script.MINI_CORNER_HOLE_SPAN_Y / 2))
        for sx in (-1, 1)
        for sy in (-1, 1)
    ]
    return centre, corners


def _gap_to_box(x: float, y: float, size: tuple[float, float], center: Point) -> float:
    """Measure the plan-view distance from a point to an axis-aligned rectangle.

    Args:
        x: Point X.
        y: Point Y.
        size: Rectangle size in X and Y.
        center: Rectangle centre.

    Returns:
        Zero inside the rectangle, otherwise the distance to its nearest edge or corner.

    """
    return math.hypot(max(abs(x - center[0]) - size[0] / 2, 0.0), max(abs(y - center[1]) - size[1] / 2, 0.0))


def _inside_outline(point: Point, blank: Blank) -> bool:
    """Tell whether a plan point lies inside or on a chamfered outline.

    Args:
        point: X and Y.
        blank: The chamfered shell whose outline is meant.

    Returns:
        True inside or on the outline.

    """
    x, y = abs(point[0]), abs(point[1])
    half_x, half_y = blank.length / 2, blank.width / 2
    return (
        x <= half_x + ON_FEATURE and y <= half_y + ON_FEATURE and x + y <= half_x + half_y - blank.corner + ON_FEATURE
    )


def _footprint(solid: Cylinder | Box | Slot | Groove) -> list[Point]:
    """List plan points around the outside of a cutter: a box's, slot's or groove's corners, 32 points round a cylinder.

    Args:
        solid: A recorded cutter.

    Returns:
        The points.

    """
    if isinstance(solid, Groove):
        # The groove is as wide as the tie slots are along the cable (3.6 mm) at the bed, where it is widest.
        low_y, high_y = solid.center_y - solid.length / 2, solid.center_y + solid.length / 2
        return [(solid.x + sx * 1.8, y) for sx in (-1, 1) for y in (low_y, high_y)]
    if isinstance(solid, Cylinder):
        return [
            (solid.x + solid.radius * math.cos(i * math.pi / 16), solid.y + solid.radius * math.sin(i * math.pi / 16))
            for i in range(32)
        ]
    if isinstance(solid, Slot):
        low_y, high_y = solid.center_y - solid.width / 2, solid.center_y + solid.width / 2
        return [(solid.x_inner, low_y), (solid.x_outer, low_y), (solid.x_outer, high_y), (solid.x_inner, high_y)]
    (x, y, _), (size_x, size_y, _) = solid.center, solid.size
    return [(x + sx * size_x / 2, y + sy * size_y / 2) for sx in (-1, 1) for sy in (-1, 1)]


def test_base_has_the_controller_features_and_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    """The base is one tray with ten screw bosses, four board rests, one floor tie and the cable slot.

    Nothing of the earlier designs is left: no stops for another board, no strap slots and no opening for a USB plug.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()

    # 84 x 82 mm outside, 35.6 mm high, with 2.4 mm walls and a 3.2 mm floor.
    assert cad.blanks == [Blank(BASE, 84.0, 82.0, 3.6, 0.0, 35.6), Blank("Cavity", 79.2, 77.2, 2.2, 3.2, 36.6)]
    assert {operation.target for operation in cad.operations} == {BASE}
    fused: Counter[str] = Counter(op.cutter for op in cad.operations if op.mode == "UNION")
    cut: Counter[str] = Counter(op.cutter for op in cad.operations if op.mode == "DIFFERENCE")
    assert fused == Counter({"Boss": 10, "Board pad": 4})
    assert cut == Counter({"Cavity": 1, "Pilot": 10, "Tie slot": 2, "Tie groove": 1, "Cable slot": 1})
    assert len(cad.operations) == sum(fused.values()) + sum(cut.values())

    # Nothing of the retired builds is left in the script either.
    assert not hasattr(script, "pitched_opening")
    assert script.build_base.__code__.co_argcount == script.build_lid.__code__.co_argcount == 0
    assert [name for name in vars(script) if name.startswith("BB_")] == []
    retired_words: tuple[str, ...] = (
        "bb170",
        "solderless",
        "bench",
        "usb opening",
        "usb port",
        "panel",
        "strap",
        "solder-board tray",
        "unplugged",
        "pending",
        "window",
    )
    for path in (CASE_SCRIPT, EXPORT_SCRIPT):
        source: str = path.read_text(encoding="utf-8").lower()
        for retired in retired_words:
            assert retired not in source, (path.name, retired)
    # The lid has no window any more: no object, cutter, docstring or comment of the case's scripts names one.
    for path in (CASE_SCRIPT, EXPORT_SCRIPT, CHECK_SCRIPT, RENDER_SCRIPT, SLICE_SCRIPT):
        assert "window" not in path.read_text(encoding="utf-8").lower(), path.name


def test_base_has_one_wall_opening_the_cable_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the cable slot cuts a wall: 5.4 mm wide, open at the rim, in the +X wall, in line with the floor tie.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()
    base, cavity = cad.blanks
    # Every solid cut from the base except the cavity itself.
    cut: list[str] = [op.cutter for op in cad.operations if op.mode == "DIFFERENCE" and op.cutter != "Cavity"]
    cutters: list[Cylinder | Box | Slot | Groove] = [
        solid for solid in (*cad.cylinders, *cad.boxes, *cad.slots, *cad.grooves) if solid.name in set(cut)
    ]
    assert len(cutters) == len(cut) == 10 + 3 + 1

    # Every other cutter stays inside the cavity in plan, so only the slot reaches a wall.
    through_wall: list[str] = [
        cutter.name for cutter in cutters if not all(_inside_outline(point, cavity) for point in _footprint(cutter))
    ]
    assert through_wall == ["Cable slot"]
    (slot,) = cad.slots

    # The slot crosses the whole +X wall, from inside the cavity to outside the case.
    assert slot.x_inner < base.length / 2 - script.WALL < base.length / 2 < slot.x_outer
    # 5.4 mm wide: the jacket at its largest, 5.1 mm, still drops in, and the smallest, 4.5 mm, has 0.9 mm of play.
    assert (slot.width, script.CABLE_SLOT_WIDTH) == (5.4, 5.4)
    assert slot.width - (JACKET + JACKET_TOLERANCE) >= 0.3 - ON_FEATURE
    assert slot.width - (JACKET - JACKET_TOLERANCE) <= 1.0
    # Open at the rim, and down to 0.4 mm above the inside floor.
    assert slot.top > base.top
    assert slot.bottom == pytest.approx(script.FLOOR + 0.4) == pytest.approx(3.6)
    assert script.FLOOR < slot.bottom <= script.FLOOR + 0.5

    # Centred on the floor tie, whose two slots lie one on each side of the cable's line, between the board's row-17
    # end and the wall: 3.6 mm along the cable, 2.8 mm across it and 8.4 mm apart centre to centre.
    tie_slots: list[Box] = _boxes(cad.boxes, "Tie slot")
    (groove,) = cad.grooves
    assert groove.center_y == slot.center_y == 4.0
    assert (script.TIE_X, script.TIE_Y, script.TIE_SPAN, script.TIE_SLOT) == (30.7, 4.0, 8.4, (3.6, 2.8))
    assert sorted(box.center[:2] for box in tie_slots) == [(30.7, -0.2), (30.7, 8.2)]
    for box in tie_slots:
        assert box.size[:2] == (3.6, 2.8)
        assert script.MINI_LENGTH / 2 < box.center[0] - box.size[0] / 2
        # The cutter's inner end stops short of the tie slots, so it cuts only air inside the case.
        assert box.center[0] + box.size[0] / 2 < slot.x_inner < base.length / 2 - script.WALL

    # The printed wall on both sides of the slot is a long straight run that meets the floor and a corner.
    straight: float = base.width / 2 - base.corner
    assert slot.center_y - slot.width / 2 > -straight + 30.0
    assert slot.center_y + slot.width / 2 < straight - 30.0

    # Clear of the lid-screw bosses, the board, its posts and rests, and the Pi posts.
    slot_size: tuple[float, float] = (slot.x_outer - slot.x_inner, slot.width)
    slot_center: Point = ((slot.x_outer + slot.x_inner) / 2, slot.center_y)
    for boss in [c for c in cad.cylinders if c.name in {"Boss", "Board pad"}]:
        assert _gap_to_box(boss.x, boss.y, slot_size, slot_center) > boss.radius + 10.0, boss
    board_end: float = script.MINI_LENGTH / 2
    assert slot.x_inner - board_end > 10.0


def test_floor_tie_closes_round_the_cable_jacket(monkeypatch: pytest.MonkeyPatch) -> None:
    """The two floor slots lie across the cable, one on each side of it, so a tie through them closes round the jacket.

    The cable runs along X from the slot in the +X wall. The tie goes up through one floor slot, over the jacket, down
    through the other and back along the groove under the floor. The floor between the slots takes the largest jacket,
    each slot passes the widest tie, the tie stays inside the flat bottom, and nothing else stands where the slots are.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()
    _, cavity = cad.blanks
    (cable,) = cad.slots
    near, far = sorted(_boxes(cad.boxes, "Tie slot"), key=lambda box: box.center[1])
    (groove,) = cad.grooves

    # Across the cable, not along it: both slots at one X, the cable's centre line half way between them.
    assert near.center[0] == far.center[0] == groove.x
    assert near.center[1] < cable.center_y < far.center[1]
    assert (near.center[1] + far.center[1]) / 2 == pytest.approx(cable.center_y)
    assert near.size == far.size
    along, across, _ = near.size

    # The floor between the slots' inner edges takes the largest jacket, 5.1 mm, with at most 1 mm to spare, so the
    # jacket stays on the line of the cable slot.
    between: float = (far.center[1] - across / 2) - (near.center[1] + across / 2)
    assert between >= JACKET + JACKET_TOLERANCE
    assert between - (JACKET + JACKET_TOLERANCE) <= 1.0

    # Each slot passes a tie up to 2.5 mm wide (it lies along the cable) and 1.1 mm thick, with at least 0.5 mm to
    # spare, and goes through the whole floor.
    assert along - TIE_WIDTH >= 0.5
    assert across - TIE_THICKNESS >= 0.5
    for box in (near, far):
        assert box.center[2] - box.size[2] / 2 < 0.0
        assert box.center[2] + box.size[2] / 2 > script.FLOOR

    # The groove joins the slots' outer ends under the floor. At the bed it is as wide as the slots along the cable;
    # its sides rise straight, then at 45 degrees to a flat top no wider than one 0.42 mm line, so it prints without
    # support. A tie pulled up into it rests with its edges on the slopes and stays inside the flat bottom, and the
    # floor above the top is at least four 0.2 mm layers.
    assert groove.center_y - groove.length / 2 == pytest.approx(near.center[1] - across / 2)
    assert groove.center_y + groove.length / 2 == pytest.approx(far.center[1] + across / 2)
    side, top, depth = script.TIE_GROOVE_SIDE, script.TIE_GROOVE_TOP, script.TIE_GROOVE_DEPTH
    assert (side, top, depth) == pytest.approx((0.75, 0.4, 2.35))
    assert depth - side == pytest.approx((along - top) / 2), "The slopes are not at 45 degrees."
    assert top <= 0.42
    assert top / 2 < TIE_WIDTH / 2 < along / 2
    tie_edge_height: float = depth - (TIE_WIDTH / 2 - top / 2)
    assert tie_edge_height - TIE_THICKNESS >= TIE_INSIDE_BOTTOM - ON_FEATURE
    assert script.FLOOR - depth >= 0.8

    # Clear of every post and rest, the Pi and the board, at least 2 mm inside the walls, and short of the cable
    # slot's cutter.
    supports: list[Cylinder] = [c for c in cad.cylinders if c.name in {"Boss", "Board pad"}]
    assert len(supports) == 14
    inside_walls: Blank = cavity._replace(length=cavity.length - 4.0, width=cavity.width - 4.0)
    groove_box: Box = Box(groove.name, (along, groove.length, depth), (groove.x, groove.center_y, depth / 2))
    for box in (near, far, groove_box):
        size: tuple[float, float] = (box.size[0], box.size[1])
        centre: Point = (box.center[0], box.center[1])
        for support in supports:
            assert _gap_to_box(support.x, support.y, size, centre) > support.radius + 1.0, (box, support)
        pi_gap: float = _gap_to_box(0.0, script.PI_Y, (size[0] + PI_BOARD[0], size[1] + PI_BOARD[1]), centre)
        assert pi_gap > 2.0, box
        assert centre[0] - size[0] / 2 > script.MINI_LENGTH / 2 + 1.0, box
        assert all(_inside_outline(point, inside_walls) for point in _footprint(box)), box
        assert centre[0] + size[0] / 2 < cable.x_inner, box


# The case README's paragraph gives the case's openings in one sentence: the two floor slots for the tie, at the size
# `TIE_SLOT` gives them (3.6 mm along the cable, 2.8 mm across it), and then the only openings left once the lid is on,
# right after the sentence about the lid's screw holes.
SPEC_FLOOR_SLOTS: str = (
    "Once it is on, no adult's finger can reach the powered board: besides the two 3.6 × 2.8 mm slots in the floor, "
    "which are for the cable tie and face the indoor unit, the only openings left are the 8 mm one over the LED, the "
    "vents over the Pi and the 5.4 mm cable slot above the cable, all narrower than an adult's fingertip; a small "
    "child's finger can pass the 8 mm opening, so keep the case out of children's reach."
)


def test_the_case_readme_names_the_floor_slots_at_their_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """The README's one list of openings names the tie's two floor slots, whose size is the script's `TIE_SLOT`.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, _ = _load_case(monkeypatch)
    assert script.TIE_SLOT == (3.6, 2.8)
    (openings,) = [
        paragraph
        for paragraph in (REPO_ROOT / "enclosure" / "README.md").read_text("utf-8").split("\n\n")
        if paragraph.startswith("Print **one base and one lid**.")
    ]
    assert f"seven vents over the Pi and four screw holes. {SPEC_FLOOR_SLOTS} [Guide, page 6:" in openings
    # One list, not two: the floor slots are named once, and only one sentence says which openings are left.
    assert openings.count("slots in the floor") == 1
    assert openings.count("openings left") == 1


def test_ten_blind_pilot_holes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Four lid screws, four Pi screws and two board screws each get a blind 2.1 mm pilot in a boss.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()
    centre, _ = _mini_holes(script)
    pilots: list[Cylinder] = _cylinders(cad.cylinders, "Pilot")
    bosses: dict[Point, Cylinder] = {(boss.x, boss.y): boss for boss in _cylinders(cad.cylinders, "Boss")}
    assert len(pilots) == len(bosses) == 10
    assert {pilot.radius for pilot in pilots} == {1.05}

    lid_screws: set[Point] = {(sx * 37.0, sy * 36.4) for sx in (-1, 1) for sy in (-1, 1)}
    pi_screws: set[Point] = {(sx * 29.0, y) for sx in (-1, 1) for y in (-33.0, -10.0)}
    assert {(pilot.x, pilot.y) for pilot in pilots} == lid_screws | pi_screws | set(centre)
    depths: dict[Point, float] = {**dict.fromkeys(lid_screws, 7.5), **dict.fromkeys([*pi_screws, *centre], 5.4)}
    for pilot in pilots:
        boss: Cylinder = bosses[(pilot.x, pilot.y)]
        # Open at the boss top, and ending inside the boss or the floor: nothing breaks through the bottom.
        assert pilot.high > boss.high
        assert pilot.low == pytest.approx(boss.high - depths[(pilot.x, pilot.y)])
        assert 0.0 < pilot.low < boss.high
        assert boss.radius - pilot.radius >= 1.6


def test_board_posts_and_rests_follow_the_board_constants(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two screw posts stand under the centre holes and four plain rests under the corner holes, all one height.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()
    centre, corners = _mini_holes(script)
    radius: float = script.MINI_POST_DIAMETER / 2
    # The posts stand 7.8 mm above the 3.2 mm floor, so the board's top is 12.6 mm above the print bed.
    assert script.MINI_POST_TOP == pytest.approx(11.0)
    assert script.MINI_POST_TOP - script.FLOOR == pytest.approx(7.8)
    assert script.MINI_POST_TOP + script.MINI_THICKNESS == pytest.approx(12.6)

    posts: list[Cylinder] = [c for c in _cylinders(cad.cylinders, "Boss") if (c.x, c.y) in centre]
    assert sorted((c.x, c.y, c.radius) for c in posts) == sorted((x, y, radius) for x, y in centre)
    rests: list[Cylinder] = _cylinders(cad.cylinders, "Board pad")
    assert sorted((c.x, c.y, c.radius) for c in rests) == sorted((x, y, radius) for x, y in corners)
    for support in [*posts, *rests]:
        assert support.high == pytest.approx(script.MINI_POST_TOP)
        # Each support starts inside the floor, so the union overlaps it instead of touching it.
        assert support.low < script.FLOOR

    # The posts take the Pi posts' M2.5 pilot, blind above the floor. The rests have no hole.
    pilots: list[Cylinder] = [c for c in _cylinders(cad.cylinders, "Pilot") if (c.x, c.y) in centre]
    assert sorted((c.x, c.y) for c in pilots) == sorted(centre)
    for pilot in pilots:
        assert pilot.low == pytest.approx(script.MINI_POST_TOP - script.MINI_PILOT_DEPTH)
        assert pilot.low > script.FLOOR
    assert not [c for c in cad.cylinders if c.name == "Pilot" and (c.x, c.y) in corners]


def test_mini_board_fits_beside_the_pi(monkeypatch: pytest.MonkeyPatch) -> None:
    """The board and its supports stay inside the cavity, clear of the Pi, its posts, the lid bosses and the tie.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()
    centre, corners = _mini_holes(script)
    radius: float = script.MINI_POST_DIAMETER / 2
    board_size: tuple[float, float] = (script.MINI_LENGTH, script.MINI_WIDTH)
    board_center: Point = (0.0, script.BOARD_Y)

    # Every support lies under the board.
    for x, y in centre + corners:
        assert abs(x) + radius <= board_size[0] / 2
        assert abs(y - script.BOARD_Y) + radius <= board_size[1] / 2
    assert board_size[0] / 2 < script.LENGTH / 2 - script.WALL
    assert script.BOARD_Y + board_size[1] / 2 < script.WIDTH / 2 - script.WALL
    assert script.BOARD_Y - board_size[1] / 2 > script.PI_Y + 15.0, "The board would overlap the Pi."

    # Lid-screw bosses and Pi posts.
    others: list[Cylinder] = [c for c in _cylinders(cad.cylinders, "Boss") if (c.x, c.y) not in centre]
    assert len(others) == 8
    for other in others:
        assert _gap_to_box(other.x, other.y, board_size, board_center) > other.radius
        for x, y in centre + corners:
            assert math.hypot(x - other.x, y - other.y) > radius + other.radius + 1.0
    for x, y in centre + corners:
        for box in _boxes(cad.boxes, "Tie slot"):
            assert _gap_to_box(x, y, box.size[:2], box.center[:2]) > radius + 0.5


def test_pi_sockets_clear_the_closed_front_wall(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Pi's sockets face a closed wall: about 1.1 mm between them and the wall, with the Pi on its four posts.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()
    # A 65 x 30 mm Pi with its holes 3.5 mm in from each edge, centred on the four posts.
    pi_posts: list[Cylinder] = [c for c in _cylinders(cad.cylinders, "Boss") if abs(c.x) == 29.0]
    assert sorted((c.x, c.y) for c in pi_posts) == [(-29.0, -33.0), (-29.0, -10.0), (29.0, -33.0), (29.0, -10.0)]
    pi_edge: float = script.PI_Y - 30.0 / 2
    assert pi_edge == pytest.approx(-33.0 - 3.5)
    inner_wall: float = -(script.WIDTH / 2 - script.WALL)
    assert pi_edge - inner_wall == pytest.approx(2.1)
    assert pi_edge - SOCKET_OVERHANG - inner_wall == pytest.approx(1.1)
    # The cavity's corner chamfers stay clear of the Pi's corners.
    (_, cavity) = cad.blanks
    for corner in ((-32.5, pi_edge), (32.5, pi_edge), (-32.5, script.PI_Y + 15.0), (32.5, script.PI_Y + 15.0)):
        assert _inside_outline(corner, cavity)


def _led_holes_midpoint() -> Point:
    """Work out, from the board's hole pitch alone, where the LED stands: half way between holes H15 and H16.

    Returns:
        X and Y in the case.

    """
    # Rows run along X from row 1 at -X, with row 9 on the board's centre line.
    x: float = ((15 + 16) / 2 - MIDDLE_ROW) * HOLE_PITCH
    # Column F is half the E-to-F distance on the +Y side of the centre line, and H two pitches beyond F.
    y: float = E_TO_F / 2 + 2 * HOLE_PITCH
    return BOARD_CENTRE[0] + x, BOARD_CENTRE[1] + y


def test_lid_is_a_closed_plate_with_one_led_opening(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lid is a closed 2.4 mm plate on the base's rim: one 8 mm opening over the LED, four screw holes, seven vents.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()
    base: Blank = cad.blanks[0]
    tray_heights: dict[tuple[str, Point], tuple[float, float]] = {
        (c.name, (c.x, c.y)): (c.low, c.high) for c in cad.cylinders
    }
    cad.clear()
    script.build_lid()
    top: float = script.TRAY_HEIGHT + script.LID

    # One plate, resting on the rim, with the base's outline and chamfer: the case is 84 x 82 x 38 mm assembled.
    assert cad.blanks == [Blank(LID, base.length, base.width, base.corner, base.top, top)]
    assert (base.length, base.width, top) == pytest.approx((84.0, 82.0, 38.0))

    # Nothing is fused to the plate, and only these cutters are cut from it: no window and no other opening.
    assert {(op.target, op.mode) for op in cad.operations} == {(LID, "DIFFERENCE")}
    assert sorted(op.cutter for op in cad.operations) == sorted(
        ["LED opening"] + ["Screw clearance"] * 4 + ["Pi vent"] * 7
    )
    assert [box.name for box in cad.boxes] == ["Pi vent"] * 7
    for solid in cad.boxes:
        assert solid.center[2] - solid.size[2] / 2 < base.top and solid.center[2] + solid.size[2] / 2 > top
    for cylinder in cad.cylinders:
        assert cylinder.low < base.top and cylinder.high > top

    # The opening: 8.0 mm across, straight above the LED, half way between holes H15 and H16.
    (opening,) = _cylinders(cad.cylinders, "LED opening")
    assert 2 * opening.radius == LED_OPENING_DIAMETER
    assert (opening.x, opening.y) == pytest.approx(_led_holes_midpoint(), abs=1e-9)
    assert (opening.x, opening.y) == pytest.approx(LED_OPENING_CENTRE, abs=1e-9)
    # Over the board, well inside the plate, and clear of the screw holes and vents by more than a wall.
    assert abs(opening.x) + opening.radius < script.MINI_LENGTH / 2
    assert abs(opening.y - script.BOARD_Y) + opening.radius < script.MINI_WIDTH / 2
    for hole in _cylinders(cad.cylinders, "Screw clearance"):
        assert math.hypot(hole.x - opening.x, hole.y - opening.y) > hole.radius + opening.radius + 10.0
    for vent in _boxes(cad.boxes, "Pi vent"):
        assert _gap_to_box(opening.x, opening.y, vent.size[:2], vent.center[:2]) > opening.radius + 10.0

    vents: list[Box] = _boxes(cad.boxes, "Pi vent")
    assert sorted(vent.center[:2] for vent in vents) == [(float(x), script.PI_Y) for x in range(-18, 19, 6)]
    assert {vent.size[:2] for vent in vents} == {(2.3, 19.0)}

    # Four M2.5 x 8 mm screws: each hole sits over a lid-screw boss, and an 8 mm screw seated on the lid ends inside
    # the boss's pilot, above its floor, with at least twice its 2.5 mm diameter of thread in the boss.
    screws: list[Cylinder] = _cylinders(cad.cylinders, "Screw clearance")
    assert sorted((c.x, c.y, c.radius) for c in screws) == sorted((_r(x), _r(y), 1.5) for x, y in script.LID_SCREWS)
    tip: float = top - 8.0
    for screw in screws:
        assert tray_heights[("Boss", (screw.x, screw.y))][1] == pytest.approx(script.TRAY_HEIGHT)
        assert tray_heights[("Pilot", (screw.x, screw.y))][0] < tip
        assert script.TRAY_HEIGHT - tip >= 2 * 2.5


@pytest.mark.parametrize(
    ("hole", "expected"),
    [
        # Row 1 at -X, row 17 at +X, row 9 in the middle; A at -Y, J at +Y; E and F 3.81 mm either side of the centre.
        ("A1", (-8 * HOLE_PITCH, 17.0 - E_TO_F / 2 - 4 * HOLE_PITCH)),
        ("J17", (8 * HOLE_PITCH, 17.0 + E_TO_F / 2 + 4 * HOLE_PITCH)),
        ("E9", (0.0, 17.0 - E_TO_F / 2)),
        ("F9", (0.0, 17.0 + E_TO_F / 2)),
        ("H15", (6 * HOLE_PITCH, 17.0 + E_TO_F / 2 + 2 * HOLE_PITCH)),
        ("H16", (7 * HOLE_PITCH, 17.0 + E_TO_F / 2 + 2 * HOLE_PITCH)),
    ],
)
def test_board_holes_follow_the_board_drawing(monkeypatch: pytest.MonkeyPatch, hole: str, expected: Point) -> None:
    """The script places the board's solder holes where the ElectroCookie drawing puts them.

    Args:
        monkeypatch: Installs the Blender stand-ins.
        hole: Hole name.
        expected: Its centre in the case, worked out here from the hole pitch.

    """
    script, _ = _load_case(monkeypatch)
    assert script.board_hole(hole) == pytest.approx(expected, abs=1e-9)
    assert script.LED_HOLES == ("H15", "H16")


@pytest.mark.parametrize("hole", ["K1", "A0", "A18", "H", "h15", ""])
def test_board_hole_refuses_a_name_off_the_board(monkeypatch: pytest.MonkeyPatch, hole: str) -> None:
    """A hole name outside columns A to J and rows 1 to 17 is refused.

    Args:
        monkeypatch: Installs the Blender stand-ins.
        hole: A name that is not a hole of the board.

    """
    script, _ = _load_case(monkeypatch)
    with pytest.raises(ValueError, match="Not a hole"):
        script.board_hole(hole)


def test_lid_goes_on_only_one_way_round(monkeypatch: pytest.MonkeyPatch) -> None:
    """The screw holes fit the lid four ways round; only one puts the opening over the LED and the vents over the Pi.

    The plate's two faces are alike, so the lid can be laid on the base four ways: as built, turned half a turn, and
    turned over about either axis. The screw holes match the bosses all four ways. The opening and the vents lie on
    opposite sides of the case's centre line (+Y over the board, -Y over the Pi), and the opening lies off the centre
    line in X too, so in every other way the opening misses the LED by more than its own diameter: "opening over the
    LED, vents over the Pi" is the whole rule.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_lid()
    (opening,) = _cylinders(cad.cylinders, "LED opening")
    vents: list[Box] = _boxes(cad.boxes, "Pi vent")
    screws: set[Point] = {(c.x, c.y) for c in _cylinders(cad.cylinders, "Screw clearance")}
    led: Point = _led_holes_midpoint()

    # Opposite sides: the opening over the board (+Y), every vent over the Pi (-Y).
    assert opening.y > 0
    assert all(vent.center[1] + vent.size[1] / 2 < 0 for vent in vents)
    assert opening.x != 0

    ways: dict[str, tuple[int, int]] = {
        "as built": (1, 1),
        "half a turn": (-1, -1),
        "over X": (1, -1),
        "over Y": (-1, 1),
    }
    for way, (sx, sy) in ways.items():
        assert {(_r(sx * x), _r(sy * y)) for x, y in screws} == screws, way
        moved: Point = (sx * opening.x, sy * opening.y)
        miss: float = math.hypot(moved[0] - led[0], moved[1] - led[1])
        if way == "as built":
            assert miss == pytest.approx(0.0, abs=1e-9)
        else:
            assert miss > 2 * opening.radius, way


def test_led_shows_through_the_opening_under_the_closed_lid(monkeypatch: pytest.MonkeyPatch) -> None:
    """With its rim 2 mm above the board, the LED's tip is about 12.1 mm under the lid, and its beam clears the opening.

    It is seen by looking straight into the opening, within about 15 degrees of the lid's normal, and its own 24 degree
    beam passes through the opening without meeting the lid.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_lid()
    (opening,) = _cylinders(cad.cylinders, "LED opening")
    board_top: float = script.MINI_POST_TOP + script.MINI_THICKNESS
    assert board_top == pytest.approx(12.6)
    tip: float = board_top + LED_RIM_ABOVE_BOARD + LED_HEIGHT
    lid_underside: float = script.TRAY_HEIGHT
    lid_top: float = script.TRAY_HEIGHT + script.LID
    assert tip == pytest.approx(23.49)
    # About 12.1 mm between the tip and the lid's underside, 14.51 mm to its outer face.
    assert lid_underside - tip == pytest.approx(12.11)
    assert lid_top - tip == pytest.approx(14.51)
    # From the middle of the tip, the opening's far edge at the lid's top face is 15.4 degrees off the normal.
    angle: float = math.degrees(math.atan2(opening.radius, lid_top - tip))
    assert angle == pytest.approx(15.4, abs=0.05)
    # Half the viewing angle from the middle of the tip reaches 14.51 x tan(12 degrees), 3.08 mm, at the outer face.
    beam: float = (lid_top - tip) * math.tan(math.radians(LED_VIEWING_ANGLE / 2))
    assert beam == pytest.approx(3.08, abs=0.005) and beam < opening.radius
    # Neither the generator nor the render script still speaks of the withdrawn tall LED, even in a comment.
    for path in (CASE_SCRIPT, RENDER_SCRIPT):
        assert tall_led_phrases(path.read_text(encoding="utf-8")) == [], path.name
    assert "It is soldered low, with its rim 2 mm above the board" in CASE_SCRIPT.read_text(encoding="utf-8")
    # The generator's reference LED stands at the same height, over the opening, and is never exported.
    assert (script.LED_RIM_ABOVE_BOARD, script.LED_HEIGHT) == (LED_RIM_ABOVE_BOARD, LED_HEIGHT)
    assert script.LED_RIM_DIAMETER < 2 * opening.radius
    cad.clear()
    script.build_led_reference()
    (led,) = cad.cylinders
    assert (led.x, led.y) == pytest.approx((opening.x, opening.y), abs=1e-9)
    assert (led.low, led.high) == pytest.approx((board_top + LED_RIM_ABOVE_BOARD, tip))


def _signed_volume(verts: list[Vertex], faces: list[tuple[int, ...]]) -> float:
    """Measure the signed volume of a closed polygon mesh: positive when its faces wind outward.

    Args:
        verts: Vertex positions.
        faces: Polygons as vertex indices.

    Returns:
        The volume in cubic mm.

    """
    total: float = 0.0
    for face in faces:
        a: Vertex = verts[face[0]]
        for i in range(1, len(face) - 1):
            b, c = verts[face[i]], verts[face[i + 1]]
            total += (
                a[0] * (b[1] * c[2] - b[2] * c[1])
                - a[1] * (b[0] * c[2] - b[2] * c[0])
                + a[2] * (b[0] * c[1] - b[1] * c[0])
            ) / 6
    return total


def test_cable_slot_cutter_is_a_closed_u_shaped_prism(monkeypatch: pytest.MonkeyPatch) -> None:
    """The script's own cutter is a closed, outward-wound prism along X: straight sides and a half-round bottom.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, _ = _load_case(monkeypatch, stand_in_slot=False)
    blender: MagicMock = MagicMock()
    monkeypatch.setattr(script, "bpy", blender)
    center_y, width, bottom, top, x_inner, x_outer = 4.0, 5.4, 3.6, 36.6, 38.6, 43.0
    script.cable_slot_cutter("Cable slot", center_y, width, bottom, top, x_inner, x_outer)
    ((verts, edges, faces),) = [call.args for call in blender.data.meshes.new.return_value.from_pydata.call_args_list]
    assert edges == []
    blender.data.objects.new.assert_called_once_with("Cable slot", blender.data.meshes.new.return_value)

    # Closed and consistently wound: every edge is used once in each direction.
    directed: Counter[tuple[int, int]] = Counter(
        (face[i], face[(i + 1) % len(face)]) for face in faces for i in range(len(face))
    )
    assert set(directed.values()) == {1}
    assert all((second, first) in directed for first, second in directed)

    # Two caps at the cutter's ends, the straight sides at the slot's edges, and the round bottom's lowest point.
    radius: float = width / 2
    assert {x for x, _, _ in verts} == {x_inner, x_outer}
    assert min(y for _, y, _ in verts) == pytest.approx(center_y - radius)
    assert max(y for _, y, _ in verts) == pytest.approx(center_y + radius)
    assert min(z for _, _, z in verts) == pytest.approx(bottom)
    assert max(z for _, _, z in verts) == pytest.approx(top)
    for _, y, z in verts:
        if z < bottom + radius - ON_FEATURE:
            assert math.hypot(y - center_y, z - bottom - radius) == pytest.approx(radius), (y, z)

    # Outward faces, and a cross-section of a rectangle on a half disc (to within the facets of the bottom).
    section: float = _signed_volume(verts, faces) / (x_outer - x_inner)
    rectangle: float = width * (top - bottom - radius)
    assert rectangle + 0.99 * math.pi * radius**2 / 2 < section <= rectangle + math.pi * radius**2 / 2


def test_tie_groove_cutter_is_a_closed_prism_with_45_degree_slopes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The script's groove cutter is a closed, outward-wound prism along Y: straight sides, 45 degree slopes, flat top.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, _ = _load_case(monkeypatch, stand_in_slot=False)
    blender: MagicMock = MagicMock()
    monkeypatch.setattr(script, "bpy", blender)
    x, center_y, length = 30.7, 4.0, 11.2
    script.tie_groove_cutter("Tie groove", x, center_y, length)
    ((verts, edges, faces),) = [call.args for call in blender.data.meshes.new.return_value.from_pydata.call_args_list]
    assert edges == []
    blender.data.objects.new.assert_called_once_with("Tie groove", blender.data.meshes.new.return_value)

    # Closed and consistently wound: every edge is used once in each direction.
    directed: Counter[tuple[int, int]] = Counter(
        (face[i], face[(i + 1) % len(face)]) for face in faces for i in range(len(face))
    )
    assert set(directed.values()) == {1}
    assert all((second, first) in directed for first, second in directed)

    # The section, the same at both ends: 0.4 mm below the bed to 0.75 mm straight up at x +/- 1.8, then 45 degree
    # slopes to the 0.4 mm top at 2.35 mm.
    assert {y for _, y, _ in verts} == {center_y - length / 2, center_y + length / 2}
    section: set[Point] = {(round(vx - x, 6), round(vz, 6)) for vx, _, vz in verts}
    assert section == {(-1.8, -0.4), (1.8, -0.4), (1.8, 0.75), (0.2, 2.35), (-0.2, 2.35), (-1.8, 0.75)}

    # Outward faces: the volume is the section's area times the length.
    area: float = 3.6 * (0.75 + 0.4) + (3.6 + 0.4) / 2 * (2.35 - 0.75)
    assert _signed_volume(verts, faces) == pytest.approx(area * length)


def _stl_mesh(path: Path) -> list[Triangle]:
    """Read every triangle of a binary STL.

    Args:
        path: STL file.

    Returns:
        The triangles, each as its three vertices in file order.

    """
    data: bytes = path.read_bytes()
    count: int = int.from_bytes(data[80:84], "little")
    assert len(data) == 84 + 50 * count, f"{path.name} is not a binary STL of {count} triangles."
    triangles: list[Triangle] = []
    # Each record is the normal, the three vertices and a two-byte attribute.
    for record in struct.iter_unpack("<12fH", data[84:]):
        values: tuple[float, ...] = record[3:12]
        triangles.append(
            (
                (values[0], values[1], values[2]),
                (values[3], values[4], values[5]),
                (values[6], values[7], values[8]),
            )
        )
    return triangles


def _shells(triangles: list[Triangle]) -> int:
    """Count the separate pieces of a mesh: triangles that share a vertex belong to the same piece.

    Args:
        triangles: The mesh.

    Returns:
        The number of pieces.

    """
    parent: dict[Vertex, Vertex] = {vertex: vertex for triangle in triangles for vertex in triangle}

    def root(vertex: Vertex) -> Vertex:
        """Find the vertex that stands for a vertex's piece.

        Args:
            vertex: Any vertex of the mesh.

        Returns:
            The piece's representative vertex.

        """
        while parent[vertex] != vertex:
            parent[vertex] = parent[parent[vertex]]
            vertex = parent[vertex]
        return vertex

    for first, *others in triangles:
        for other in others:
            parent[root(other)] = root(first)
    return len({root(vertex) for vertex in parent})


def _assert_closed_single_shell(triangles: list[Triangle]) -> None:
    """Assert that a mesh is one closed shell: every edge used once in each direction, every triangle joined.

    Args:
        triangles: The mesh.

    """
    directed: Counter[tuple[Vertex, Vertex]] = Counter(
        (first, second) for triangle in triangles for first, second in zip(triangle, (*triangle[1:], triangle[0]))
    )
    assert set(directed.values()) == {1}
    assert all((second, first) in directed for first, second in directed)
    assert _shells(triangles) == 1


def _on_segment(point: Point, start: Point, end: Point) -> bool:
    """Tell whether a point lies on a line segment, within `ON_FEATURE`.

    Args:
        point: The point.
        start: One end of the segment.
        end: The other end.

    Returns:
        True when the point is on the segment.

    """
    (x, y), (x1, y1), (x2, y2) = point, start, end
    length: float = math.hypot(x2 - x1, y2 - y1)
    across: float = abs((x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)) / length
    along: float = ((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / length
    return across <= ON_FEATURE and -ON_FEATURE <= along <= length + ON_FEATURE


def _on_wall(point: Point, centre: Point, radius: float) -> bool:
    """Tell whether a point lies on the wall of a round hole.

    Blender cuts a round hole as a polygon whose corners lie on the circle and whose flats lie less than 1 % inside it.

    Args:
        point: The point, in the plane of the plate.
        centre: The hole's centre.
        radius: The hole's radius.

    Returns:
        True when the point is on the wall.

    """
    distance: float = math.hypot(point[0] - centre[0], point[1] - centre[1])
    return 0.99 * radius - ON_FEATURE <= distance <= radius + ON_FEATURE


def _rectangle(centre: Point, size: tuple[float, float]) -> list[Point]:
    """List the corners of an axis-aligned rectangle in order around it.

    Args:
        centre: Its centre.
        size: Its size in X and Y.

    Returns:
        The four corners.

    """
    (x, y), (half_x, half_y) = centre, (size[0] / 2, size[1] / 2)
    return [(x - half_x, y - half_y), (x + half_x, y - half_y), (x + half_x, y + half_y), (x - half_x, y + half_y)]


def _outline(blank: Blank) -> list[tuple[Point, Point]]:
    """List the eight sides of a chamfered outline in plan, in order around it.

    Args:
        blank: The chamfered shell.

    Returns:
        Each side as its two ends.

    """
    x, y, c = blank.length / 2, blank.width / 2, blank.corner
    ring: list[Point] = [(x - c, -y), (x, -y + c), (x, y - c), (x - c, y), (-x + c, y), (-x, y - c), (-x, -y + c)]
    ring.append((-x + c, -y))
    return list(zip(ring, (*ring[1:], ring[0]), strict=True))


def _area(triangle: Triangle) -> float:
    """Measure a triangle's area.

    Args:
        triangle: Its three vertices.

    Returns:
        The area in square mm.

    """
    a, b, c = triangle
    u: Vertex = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    v: Vertex = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    return math.hypot(u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]) / 2


def _normal(triangle: Triangle) -> Vertex:
    """Work out a triangle's outward unit normal from the order of its corners.

    Args:
        triangle: Its three corners, counterclockwise seen from outside.

    Returns:
        The unit normal, or the zero vector for a triangle with no area.

    """
    a, b, c = triangle
    u: Vertex = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    v: Vertex = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    n: Vertex = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
    length: float = math.hypot(*n)
    return (0.0, 0.0, 0.0) if length == 0 else (n[0] / length, n[1] / length, n[2] / length)


def _in_wall_plane(triangles: list[Triangle], start: Point, end: Point) -> list[Triangle]:
    """Select the triangles that lie in the vertical face over one side of the outline.

    Args:
        triangles: The mesh.
        start: One end of the side in plan.
        end: The other end.

    Returns:
        The triangles whose three vertices are on that side in plan.

    """
    return [triangle for triangle in triangles if all(_on_segment(v[:2], start, end) for v in triangle)]


def _covered(triangles: list[Triangle], point: Point, axes: tuple[int, int]) -> bool:
    """Tell whether a point of a flat face is covered by one of the face's triangles.

    Args:
        triangles: Triangles of one flat face.
        point: The point, in the two coordinates named by `axes`.
        axes: The two coordinates that span the face, such as (1, 2) for a face at constant X.

    Returns:
        True when some triangle contains the point.

    """
    first, second = axes
    for triangle in triangles:
        (ax, ay), (bx, by), (cx, cy) = ((v[first], v[second]) for v in triangle)
        d1: float = (point[0] - bx) * (ay - by) - (ax - bx) * (point[1] - by)
        d2: float = (point[0] - cx) * (by - cy) - (bx - cx) * (point[1] - cy)
        d3: float = (point[0] - ax) * (cy - ay) - (cx - ax) * (point[1] - ay)
        if not ((d1 < 0 or d2 < 0 or d3 < 0) and (d1 > 0 or d2 > 0 or d3 > 0)):
            return True
    return False


def _project_part(archive: ZipFile, stl_name: str) -> tuple[int, list[Vertex]]:
    """Read one part of a Bambu Studio project, placed back where its STL has it.

    Args:
        archive: The open 3MF project.
        stl_name: The STL the part was loaded from.

    Returns:
        The part's triangle count and its vertices with the project's placement of the part added back.

    """
    settings: ET.Element = ET.fromstring(archive.read("Metadata/model_settings.config"))
    ids: list[str] = []
    for obj in settings.findall("object"):
        name: ET.Element | None = obj.find("metadata[@key='name']")
        if name is not None and name.get("value") == stl_name:
            ids.append(obj.get("id", ""))
    (part_id,) = ids
    model: ET.Element = ET.fromstring(archive.read("3D/3dmodel.model"))
    component: ET.Element | None = model.find(
        f"{{{CORE_3MF}}}resources/{{{CORE_3MF}}}object[@id='{part_id}']/{{{CORE_3MF}}}components/"
        f"{{{CORE_3MF}}}component"
    )
    assert component is not None
    mesh: ET.Element = ET.fromstring(archive.read(component.get(f"{{{PRODUCTION_3MF}}}path", "").lstrip("/")))
    transform: list[float] = [float(value) for value in component.get("transform", "").split()]
    assert transform[:9] == [1, 0, 0, 0, 1, 0, 0, 0, 1], f"The project turns or scales {stl_name}."
    offset: list[float] = transform[9:]
    vertices: list[Vertex] = [
        (
            float(vertex.get("x", "nan")) + offset[0],
            float(vertex.get("y", "nan")) + offset[1],
            float(vertex.get("z", "nan")) + offset[2],
        )
        for vertex in mesh.iter(f"{{{CORE_3MF}}}vertex")
    ]
    return len(list(mesh.iter(f"{{{CORE_3MF}}}triangle"))), vertices


def _assert_project_part_is_the_stl(stl: Path, triangles: list[Triangle]) -> None:
    """Assert that the project's copy of a part is the committed STL's mesh.

    Args:
        stl: The committed STL.
        triangles: Its triangles.

    """
    vertices: set[Vertex] = {vertex for triangle in triangles for vertex in triangle}
    # Bucket the STL's vertices by 0.1 mm cells so that each lookup checks only its neighbours.
    buckets: dict[tuple[int, int, int], list[Vertex]] = {}
    for vertex in vertices:
        cell: tuple[int, int, int] = (round(vertex[0] * 10), round(vertex[1] * 10), round(vertex[2] * 10))
        buckets.setdefault(cell, []).append(vertex)
    with ZipFile(PROJECT_3MF) as archive:
        count, project_vertices = _project_part(archive, stl.name)
    assert count == len(triangles)
    assert len(project_vertices) == len(vertices)
    for vertex in project_vertices:
        cx, cy, cz = (round(vertex[0] * 10), round(vertex[1] * 10), round(vertex[2] * 10))
        near: list[Vertex] = [
            other
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            for dz in (-1, 0, 1)
            for other in buckets.get((cx + dx, cy + dy, cz + dz), [])
        ]
        assert any(math.dist(vertex, other) <= ON_FEATURE for other in near), vertex


def test_committed_base_has_the_cable_slot_and_closed_walls(monkeypatch: pytest.MonkeyPatch) -> None:
    """The committed base STL, and the base inside ac_control_case.3mf, have the slot and no other wall opening.

    Each outer face of the eight-sided outline is measured: seven are whole, and the +X face lacks exactly the
    slot. The closed front wall in front of the Pi's sockets is one of the seven.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_base()
    base, cavity = cad.blanks
    (slot,) = cad.slots
    triangles: list[Triangle] = _stl_mesh(BASE_STL)
    vertices: set[Vertex] = {vertex for triangle in triangles for vertex in triangle}

    xs, ys, zs = zip(*vertices, strict=True)
    assert (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)) == pytest.approx(
        (-42.0, 42.0, -41.0, 41.0, 0.0, 35.6), abs=ON_FEATURE
    )
    _assert_closed_single_shell(triangles)

    radius: float = slot.width / 2
    rectangle: float = slot.width * (base.top - slot.bottom - radius)
    half_disc: float = math.pi * radius**2 / 2
    sides: list[tuple[Point, Point]] = _outline(base)
    assert len(sides) == 8
    for start, end in sides:
        full: float = math.dist(start, end) * base.top
        measured: float = sum(_area(triangle) for triangle in _in_wall_plane(triangles, start, end))
        if start[0] == end[0] == base.length / 2:
            assert rectangle + 0.99 * half_disc < full - measured < rectangle + half_disc + 0.01, (start, end)
        else:
            assert measured == pytest.approx(full, abs=0.01), (start, end)

    # The slot on the outer face: open across its 5.4 mm and up to the rim, closed beside it and below its round
    # bottom. Half way down the bottom's radius, the round bottom is narrower than a square one would be.
    ((outer_side,), (inner_side,)) = (
        [side for side in _outline(blank) if side[0][0] == side[1][0] == blank.length / 2] for blank in (base, cavity)
    )
    assert (outer_side, inner_side) == (((42.0, -37.4), (42.0, 37.4)), ((39.6, -36.4), (39.6, 36.4)))
    outer: list[Triangle] = _in_wall_plane(triangles, *outer_side)
    inner: list[Triangle] = _in_wall_plane(triangles, *inner_side)
    y: float = slot.center_y
    for face in (outer, inner):
        for z in (6.4, 20.0, 35.5):
            assert not _covered(face, (y, z), (1, 2)), z
            assert not _covered(face, (y - radius + 0.05, z), (1, 2)), z
            assert not _covered(face, (y + radius - 0.05, z), (1, 2)), z
            assert _covered(face, (y - radius - 0.05, z), (1, 2)), z
            assert _covered(face, (y + radius + 0.05, z), (1, 2)), z
        assert _covered(face, (y, slot.bottom - 0.05), (1, 2))
        assert not _covered(face, (y, slot.bottom + 0.05), (1, 2))
        assert not _covered(face, (y + radius * 0.8, slot.bottom + radius / 2), (1, 2))
        assert _covered(face, (y + radius * 0.95, slot.bottom + radius / 2), (1, 2))

    # The underside is whole apart from the tie groove, which crosses under the cable's centre line: 3.6 mm along the
    # cable and 11.2 mm across it, from the outer end of one floor slot to the outer end of the other.
    bottom: list[Triangle] = [triangle for triangle in triangles if all(abs(v[2]) <= ON_FEATURE for v in triangle)]
    tie_slots: list[Box] = _boxes(cad.boxes, "Tie slot")
    (cut,) = cad.grooves
    groove: tuple[float, float] = (tie_slots[0].size[0], cut.length)
    assert groove == (3.6, 11.2)
    outline_area: float = base.length * base.width - 2 * base.corner**2
    assert sum(_area(triangle) for triangle in bottom) == pytest.approx(outline_area - groove[0] * groove[1], abs=0.01)
    tie_x, tie_y = cut.x, cut.center_y
    assert (tie_x, tie_y) == (script.TIE_X, y)
    for sx, sy in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
        assert not _covered(bottom, (tie_x + sx * (groove[0] / 2 - 0.05), tie_y + sy * (groove[1] / 2 - 0.05)), (0, 1))
    for point in (
        (tie_x, tie_y + groove[1] / 2 + 0.05),
        (tie_x, tie_y - groove[1] / 2 - 0.05),
        (tie_x + groove[0] / 2 + 0.05, tie_y),
        (tie_x - groove[0] / 2 - 0.05, tie_y),
    ):
        assert _covered(bottom, point, (0, 1)), point

    # The inside floor has a hole at each tie slot and is whole between them, where the jacket lies. Above the groove,
    # the floor under the jacket stands on the groove's 0.4 mm top and its two slopes.
    floor_top: list[Triangle] = [
        triangle for triangle in triangles if all(abs(v[2] - script.FLOOR) <= ON_FEATURE for v in triangle)
    ]
    for box in tie_slots:
        (bx, by, _), (half_x, half_y) = box.center, (box.size[0] / 2, box.size[1] / 2)
        assert not _covered(floor_top, (bx, by), (0, 1)), box
        for sx, sy in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
            assert not _covered(floor_top, (bx + sx * (half_x - 0.05), by + sy * (half_y - 0.05)), (0, 1)), box
        assert _covered(floor_top, (bx + half_x + 0.05, by), (0, 1)), box
        assert _covered(floor_top, (bx - half_x - 0.05, by), (0, 1)), box
    assert _covered(floor_top, (tie_x, tie_y), (0, 1))
    groove_top: float = script.TIE_GROOVE_DEPTH
    ceiling: list[Triangle] = [
        triangle for triangle in triangles if all(abs(v[2] - groove_top) <= ON_FEATURE for v in triangle)
    ]
    assert _covered(ceiling, (tie_x, tie_y), (0, 1))
    assert not _covered(ceiling, (tie_x, tie_y + groove[1] / 2 + 0.05), (0, 1))
    assert not _covered(ceiling, (tie_x + 0.25, tie_y), (0, 1))
    assert not _covered(ceiling, (tie_x - 0.25, tie_y), (0, 1))

    # Every face that looks down and is not on the bed belongs to the groove's roof, between the two slots: the 0.4 mm
    # top, 5.6 mm long, and two 45 degree slopes, each 1.6 mm wide and 1.6 mm high. Nothing is flatter than 45 degrees
    # but the 0.4 mm top. Blender's booleans leave a few needle-thin triangles, under 0.001 square mm in all.
    flat: float = 0.0
    sloped: float = 0.0
    other: float = 0.0
    for triangle in triangles:
        normal: Vertex = _normal(triangle)
        if normal[2] >= -0.01 or all(abs(v[2]) <= ON_FEATURE for v in triangle):
            continue
        angle: float = math.degrees(math.acos(min(1.0, -normal[2])))
        if angle < 0.01 and all(abs(v[2] - groove_top) <= ON_FEATURE for v in triangle):
            flat += _area(triangle)
        elif abs(angle - 45.0) < 0.01 and all(0.75 - ON_FEATURE <= v[2] <= groove_top + ON_FEATURE for v in triangle):
            sloped += _area(triangle)
        else:
            other += _area(triangle)
    between: float = 2 * script.TIE_SPAN / 2 - tie_slots[0].size[1]
    assert between == pytest.approx(5.6)
    assert flat == pytest.approx(0.4 * between, abs=0.01)
    assert sloped == pytest.approx(2 * between * 1.6 * math.sqrt(2), abs=0.01)
    assert other < 1e-3

    # The inside of the front wall is whole too, but for the lid-screw bosses that merge into it at both ends.
    (front_side,) = [side for side in _outline(cavity) if side[0][1] == side[1][1] == -cavity.width / 2]
    front_inside: list[Triangle] = _in_wall_plane(triangles, *front_side)
    for x in range(-30, 31, 5):
        for z in (4.0, 10.0, 20.0, 30.0):
            assert _covered(front_inside, (x + 0.37, z), (0, 2)), (x, z)

    _assert_project_part_is_the_stl(BASE_STL, triangles)


def _polygon_hole_area(radius: float, sides: int = 48) -> float:
    """Measure the area of a round hole as Blender cuts it: a regular polygon with its corners on the circle.

    Args:
        radius: The hole's radius.
        sides: The polygon's number of sides.

    Returns:
        The area in square mm.

    """
    return sides / 2 * radius**2 * math.sin(2 * math.pi / sides)


def test_committed_lid_stl_is_the_closed_lid_the_cad_builds(monkeypatch: pytest.MonkeyPatch) -> None:
    """The committed case_lid.stl, and the lid inside ac_control_case.3mf, are the closed lid the CAD builds.

    The CAD script exports the lid roof-down, `(x, y, z)` becoming `(x, -y, top - z)`, so the printed plate lies
    between z = 0 and its thickness and every feature's Y changes sign. The plate is closed: its outer face has
    exactly the area of the outline less the one opening, the four screw holes and the seven vents.

    Args:
        monkeypatch: Installs the Blender stand-ins.

    """
    script, cad = _load_case(monkeypatch)
    script.build_lid()
    assert "Matrix.Translation((0, 0, top)) @ Matrix.Diagonal(Vector((1, -1, -1, 1)))" in CASE_SCRIPT.read_text(
        encoding="utf-8"
    )

    def printed(point: Point) -> Point:
        """Place a CAD position as the exported lid has it.

        Args:
            point: X and Y in the assembled case.

        Returns:
            X and Y in the STL.

        """
        return point[0], -point[1]

    triangles: list[Triangle] = _stl_mesh(LID_STL)
    vertices: set[Vertex] = {vertex for triangle in triangles for vertex in triangle}
    (blank,) = cad.blanks

    # The 84 x 82 mm outline of the case, 2.4 mm thick, lying on the plate.
    xs, ys, zs = zip(*vertices, strict=True)
    assert (min(xs), max(xs), min(ys), max(ys)) == pytest.approx(
        (-blank.length / 2, blank.length / 2, -blank.width / 2, blank.width / 2), abs=ON_FEATURE
    )
    assert (blank.length, blank.width, script.LID) == pytest.approx((84.0, 82.0, 2.4))
    assert (min(zs), max(zs)) == pytest.approx((0.0, script.LID), abs=ON_FEATURE)
    assert {round(z, 3) for z in zs} == {0.0, script.LID}
    _assert_closed_single_shell(triangles)

    # The four screw holes and the opening: each a through hole whose wall reaches both faces all the way round, with
    # nothing in it. The opening lies at (16.51, -25.89) in the STL, over the LED once the lid is turned over.
    holes: list[Cylinder] = cad.cylinders
    assert sorted((hole.name, hole.radius) for hole in holes) == [("LED opening", 4.0)] + [("Screw clearance", 1.5)] * 4
    (opening,) = _cylinders(holes, "LED opening")
    assert printed((opening.x, opening.y)) == pytest.approx((16.51, -25.89), abs=1e-9)
    for hole in holes:
        centre: Point = printed((hole.x, hole.y))
        wall: list[Vertex] = [vertex for vertex in vertices if _on_wall(vertex[:2], centre, hole.radius)]
        for face in (0.0, script.LID):
            angles: list[float] = [
                math.atan2(y - centre[1], x - centre[0]) for x, y, z in wall if abs(z - face) <= ON_FEATURE
            ]
            assert len(angles) >= 8, (hole, face)
            assert {int((angle + math.pi) // (math.pi / 2)) % 4 for angle in angles} == {0, 1, 2, 3}, (hole, face)
        inside: list[Vertex] = [
            vertex
            for vertex in vertices
            if math.hypot(vertex[0] - centre[0], vertex[1] - centre[1]) < 0.99 * hole.radius - ON_FEATURE
        ]
        assert inside == [], hole

    # The seven Pi vents reach both faces at all four corners.
    rectangles: list[Box] = cad.boxes
    assert Counter(box.name for box in rectangles) == Counter({"Pi vent": 7})
    edges: list[tuple[Point, Point]] = _outline(blank)
    for box in rectangles:
        corners: list[Point] = _rectangle(printed(box.center[:2]), box.size[:2])
        for x, y in corners:
            for face in (0.0, script.LID):
                assert any(math.dist(vertex, (x, y, face)) <= ON_FEATURE for vertex in vertices), (box, face)
        edges += list(zip(corners, (*corners[1:], corners[0]), strict=True))

    # Nothing else is cut: every vertex lies on the outline, on a hole's wall or on a vent edge.
    stray: list[Vertex] = [
        vertex
        for vertex in vertices
        if not any(_on_segment(vertex[:2], start, end) for start, end in edges)
        and not any(_on_wall(vertex[:2], printed((hole.x, hole.y)), hole.radius) for hole in holes)
    ]
    assert stray == []

    # Closed: each face of the plate is the outline less exactly these openings, and nothing more.
    outline_area: float = blank.length * blank.width - 2 * blank.corner**2
    openings: float = (
        _polygon_hole_area(opening.radius)
        + 4 * _polygon_hole_area(1.5)
        + sum(box.size[0] * box.size[1] for box in rectangles)
    )
    for face in (0.0, script.LID):
        plate: list[Triangle] = [t for t in triangles if all(abs(v[2] - face) <= ON_FEATURE for v in t)]
        assert sum(_area(triangle) for triangle in plate) == pytest.approx(outline_area - openings, abs=0.01), face

    _assert_project_part_is_the_stl(LID_STL, triangles)


def _load_export_script() -> ModuleType:
    """Import the Bambu Studio export script from its file path; it needs only the standard library.

    Returns:
        The loaded `export_bambu_project` module.

    """
    spec: ModuleSpec | None = importlib.util.spec_from_file_location("export_bambu_project", EXPORT_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bambu_project_pairs_the_base_with_its_lid() -> None:
    """The export script builds one project, and the committed 3MF holds the base and the lid on one plate."""
    export: ModuleType = _load_export_script()
    assert export.OUTPUT_DIR == CASE_OUTPUT
    assert export.PROJECT == PROJECT_3MF.name
    assert export.PARTS == (BASE_STL.name, LID_STL.name)
    with ZipFile(PROJECT_3MF) as archive:
        settings: ET.Element = ET.fromstring(archive.read("Metadata/model_settings.config"))
    objects: dict[str, tuple[str, int]] = {}
    for obj in settings.findall("object"):
        name: ET.Element | None = obj.find("metadata[@key='name']")
        faces: ET.Element | None = obj.find("metadata[@face_count]")
        assert name is not None
        assert faces is not None
        objects[obj.get("id", "")] = (name.get("value", ""), int(faces.get("face_count", "0")))
    # A face count that differs from the STL's triangle count means the project is older than the STL.
    assert sorted(objects.values()) == sorted((part, len(_stl_mesh(CASE_OUTPUT / part))) for part in export.PARTS), (
        f"{PROJECT_3MF.name} is out of date: run `make bambu-project` and commit the regenerated project."
    )
    (plate,) = settings.findall("plate")
    placed: list[str] = [
        element.get("value", "")
        for instance in plate.findall("model_instance")
        for element in instance.findall("metadata[@key='object_id']")
    ]
    assert sorted(placed) == sorted(objects)


def _printed_triangles(archive: ZipFile, stl_name: str) -> list[Triangle]:
    """Read one part's own mesh from the project and place it as the slicer does.

    The object's component transform is applied first, then its build item's transform, both read from
    `3D/3dmodel.model`.

    Args:
        archive: The open 3MF project.
        stl_name: The STL the part was loaded from.

    Returns:
        The part's triangles on the plate.

    """
    settings: ET.Element = ET.fromstring(archive.read("Metadata/model_settings.config"))
    (part_id,) = [
        obj.get("id", "")
        for obj in settings.findall("object")
        if (name := obj.find("metadata[@key='name']")) is not None and name.get("value") == stl_name
    ]
    model: ET.Element = ET.fromstring(archive.read("3D/3dmodel.model"))
    component: ET.Element | None = model.find(
        f"{{{CORE_3MF}}}resources/{{{CORE_3MF}}}object[@id='{part_id}']/{{{CORE_3MF}}}components/"
        f"{{{CORE_3MF}}}component"
    )
    item: ET.Element | None = model.find(f"{{{CORE_3MF}}}build/{{{CORE_3MF}}}item[@objectid='{part_id}']")
    assert component is not None
    assert item is not None
    mesh: ET.Element = ET.fromstring(archive.read(component.get(f"{{{PRODUCTION_3MF}}}path", "").lstrip("/")))
    vertices: list[Vertex] = [
        (float(vertex.get("x", "nan")), float(vertex.get("y", "nan")), float(vertex.get("z", "nan")))
        for vertex in mesh.iter(f"{{{CORE_3MF}}}vertex")
    ]

    def apply(transform: str, point: Vertex) -> Vertex:
        """Apply a 3MF transform, written column by column with the translation last.

        Args:
            transform: The transform's twelve numbers.
            point: The point.

        Returns:
            The moved point.

        """
        m: list[float] = [float(value) for value in transform.split()]
        x, y, z = point
        return (
            x * m[0] + y * m[3] + z * m[6] + m[9],
            x * m[1] + y * m[4] + z * m[7] + m[10],
            x * m[2] + y * m[5] + z * m[8] + m[11],
        )

    placed: list[Vertex] = [
        apply(item.get("transform", ""), apply(component.get("transform", ""), vertex)) for vertex in vertices
    ]
    return [
        (placed[int(t.get("v1", "-1"))], placed[int(t.get("v2", "-1"))], placed[int(t.get("v3", "-1"))])
        for t in mesh.iter(f"{{{CORE_3MF}}}triangle")
    ]


def _triangle_key(triangle: Triangle) -> tuple[tuple[float, ...], ...]:
    """Give a triangle a key that ignores where its corner list starts but keeps its winding.

    Args:
        triangle: The triangle.

    Returns:
        Its corners rounded to 0.001 mm, turned to start at the smallest.

    """
    corners: list[tuple[float, ...]] = [tuple(round(value, 3) for value in corner) for corner in triangle]
    start: int = corners.index(min(corners))
    return tuple(corners[start:] + corners[:start])


def test_project_prints_the_checked_meshes_where_the_checker_puts_them() -> None:
    """The slicer prints the project's own meshes: they must be, triangle for triangle, the STLs the checker reads.

    Each object's component and build item transforms are applied to its mesh from `3D/Objects/`, and the result
    must equal the committed STL placed as `check_printability.place` places it with the item's transform alone. On
    the plate the lid also lies 20 mm from the base (`PLATE_GAP`), so that a brim added round either stays apart.
    """
    checker: ModuleType = _load_checker()
    export: ModuleType = _load_export_script()
    placements: dict[str, list[float]] = checker.read_placements(PROJECT_3MF)
    boxes: dict[str, tuple[Vertex, Vertex]] = {}
    with ZipFile(PROJECT_3MF) as archive:
        for stl in (BASE_STL, LID_STL):
            printed: list[Triangle] = _printed_triangles(archive, stl.name)
            checked: list[Triangle] = checker.place(checker.read_stl(stl), placements[stl.name])
            assert len(printed) == len(checked)
            for one, other in zip(sorted(printed, key=_triangle_key), sorted(checked, key=_triangle_key), strict=True):
                assert all(math.dist(a, b) <= 1e-3 for a, b in zip(one, other, strict=True)), (stl.name, one, other)
            boxes[stl.name] = checker.bounds(printed)
    (base_low, base_high), (lid_low, lid_high) = boxes[BASE_STL.name], boxes[LID_STL.name]
    assert export.PLATE_GAP == 20.0
    assert max(base_low[1] - lid_high[1], lid_low[1] - base_high[1]) == pytest.approx(20.0, abs=0.01)
    assert (base_low[0], base_high[0]) == pytest.approx((lid_low[0], lid_high[0]), abs=0.01)


def test_retired_outputs_are_gone_and_not_written(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The output folder holds only the controller case's files, and the generator writes only its three, there.

    Args:
        monkeypatch: Installs the Blender stand-ins.
        tmp_path: Output folder for the generator run.

    """
    assert {path.name for path in CASE_OUTPUT.iterdir()} == OUTPUT_FILES
    assert not OLD_OUTPUT.exists()
    # Run as a script, the generator writes into enclosure/output/case.
    assert 'generate(Path(__file__).resolve().parent / "output" / "case")' in CASE_SCRIPT.read_text(encoding="utf-8")
    for path in (CASE_SCRIPT, EXPORT_SCRIPT):
        source: str = path.read_text(encoding="utf-8")
        for retired in RETIRED_FILES:
            assert retired not in source, (path.name, retired)

    script, _ = _load_case(monkeypatch)
    written: list[tuple[list[str], Path]] = []
    verified: list[str] = []

    def export_stl_binary(objects: list[object], filepath: Path) -> None:
        """Record an STL export instead of writing it.

        Args:
            objects: Solids exported together.
            filepath: Destination.

        """
        written.append(([str(obj) for obj in objects], filepath))

    monkeypatch.setattr(script.cad, "export_stl_binary", export_stl_binary, raising=False)
    monkeypatch.setattr(script.cad, "clear_scene", lambda: None, raising=False)
    monkeypatch.setattr(script, "verify_mesh", lambda obj: verified.append(str(obj)))
    blender: MagicMock = MagicMock()
    monkeypatch.setattr(script, "bpy", blender)
    script.generate(tmp_path)

    assert written == [([BASE], tmp_path / BASE_STL.name), ([LID], tmp_path / LID_STL.name)]
    assert verified == [BASE, LID]
    saved: list[str] = [call.kwargs["filepath"] for call in blender.ops.wm.save_as_mainfile.call_args_list]
    assert saved == [str(tmp_path / "case.blend")]
    assert list(tmp_path.iterdir()) == []


# Home folders on macOS and Linux. A committed output must name neither: the repository is public.
HOME_PATHS: tuple[bytes, ...] = (b"/Users/", b"/home/")


def _home_paths(path: Path) -> list[str]:
    """Find home-folder paths in one generated file, looking inside a zstd-compressed .blend and inside a 3MF's parts.

    Args:
        path: A .blend, .3mf, .stl or picture.

    Returns:
        A description of every hit, empty when there is none.

    """
    data: bytes = path.read_bytes()
    # Blender writes a compressed .blend as a zstd frame, which starts with these four bytes.
    if path.suffix == ".blend" and data[:4] == b"\x28\xb5\x2f\xfd":
        data = zstd.decompress(data)
    parts: dict[str, bytes] = {path.name: data}
    if path.suffix == ".3mf":
        with ZipFile(path) as archive:
            parts = {f"{path.name}:{name}": archive.read(name) for name in archive.namelist()}
    return [f"{name} contains {home!r}" for name, content in parts.items() for home in HOME_PATHS if home in content]


def _generated_files() -> list[Path]:
    """List every committed .blend, 3MF, STL and picture under enclosure/output.

    Returns:
        The files.

    """
    suffixes: set[str] = {".blend", ".3mf", ".stl", ".jpg", ".jpeg", ".png"}
    return sorted(path for path in ENCLOSURE_OUTPUT.rglob("*") if path.suffix.lower() in suffixes)


def test_generated_files_carry_no_home_folder_path() -> None:
    """No committed .blend, 3MF, STL or picture names a home folder, so no account name goes public with them."""
    files: list[Path] = _generated_files()
    assert {path.name for path in files} >= {
        "case.blend",
        "ac_control_case.3mf",
        "case_base.stl",
        "case_lid.stl",
        "case-assembled.jpg",
        "case-plate.jpg",
    }
    found: list[str] = [hit for path in files for hit in _home_paths(path)]
    assert found == []


@pytest.mark.parametrize(
    ("name", "content"),
    [
        # Compressed so that the path is in the file only after decompression: "/Us" and "ers/" come first, and
        # zstd writes the later "/Users/" as two back-references.
        (
            "scene.blend",
            zstd.compress((b"/Us" + bytes(range(40, 90)) + b"ers/" + bytes(range(90, 140)) + b"/Users/x/") * 3),
        ),
        ("scene.blend", b"BLENDER-v405 /home/someone/.config/blender/"),
        ("picture.jpg", b"\xff\xd8\xff\xfe Blender:File:/Users/someone/case.blend"),
    ],
)
def test_home_path_search_finds_a_planted_path(tmp_path: Path, name: str, content: bytes) -> None:
    """The search looks inside compressed .blend files and pictures, so a clean result above means something.

    Args:
        tmp_path: Folder for the planted file.
        name: File name, whose suffix selects how it is read.
        content: The file's bytes, with a home path planted in them.

    """
    planted: Path = tmp_path / name
    planted.write_bytes(content)
    if content[:4] == b"\x28\xb5\x2f\xfd":
        assert not any(home in content for home in HOME_PATHS), "The planted .blend must hide its path."
    assert _home_paths(planted)


def test_home_path_search_looks_inside_a_project(tmp_path: Path) -> None:
    """A home path in one part of a 3MF is found, though the 3MF itself is a compressed zip.

    Args:
        tmp_path: Folder for the planted project.

    """
    planted: Path = tmp_path / "project.3mf"
    with ZipFile(planted, "w", compression=8) as archive:
        archive.writestr("3D/3dmodel.model", "<model/>")
        archive.writestr("Metadata/project_settings.config", json.dumps({"datadir": "/Users/someone/Library"}))
    assert _home_paths(planted) == ["project.3mf:Metadata/project_settings.config contains b'/Users/'"]


def test_shell_helpers_hide_the_home_folder_from_blender(monkeypatch: pytest.MonkeyPatch) -> None:
    """While Blender reloads its factory start-up file, HOME is "/"; afterwards it is back as it was.

    Blender fills the start-up file's File Browser folder from HOME during that load, and a saved .blend keeps it.

    Args:
        monkeypatch: Installs a stand-in for Blender and restores HOME.

    """
    seen: list[str | None] = []
    blender: MagicMock = MagicMock()
    blender.ops.wm.read_factory_settings.side_effect = lambda **_: seen.append(__import__("os").environ.get("HOME"))
    spec: ModuleSpec | None = importlib.util.spec_from_file_location("shell_under_test", SHELL_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    shell: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shell)
    monkeypatch.setattr(shell, "bpy", blender)
    for home in ("/Users/someone", None):
        if home is None:
            monkeypatch.delenv("HOME", raising=False)
        else:
            monkeypatch.setenv("HOME", home)
        seen.clear()
        shell.clear_scene()
        assert seen == ["/"]
        assert __import__("os").environ.get("HOME") == home
    # Both generators reach Blender's factory reset only through this helper, and the shell saves no .blend1 backup.
    assert CASE_SCRIPT.read_text(encoding="utf-8").count("read_factory_settings") == 0
    assert "cad.clear_scene()" in CASE_SCRIPT.read_text(encoding="utf-8")
    assert "save_version = 0" in SHELL_SCRIPT.read_text(encoding="utf-8")
    assert not list(ENCLOSURE_OUTPUT.rglob("*.blend1"))


def test_no_make_target_builds_the_superseded_shell() -> None:
    """Blender runs only the case's generator and its picture script; no target builds the earlier Pi-only shell.

    That shell's lid has a switch pocket, and the design has no physical switch. Its files left the repository, and
    `generate_shell.py` stays for the helpers the case scripts import.

    """
    makefile: str = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert [line.strip() for line in makefile.splitlines() if "$(BLENDER_BIN)" in line] == [
        '"$(BLENDER_BIN)" -b --python-exit-code 1 -P enclosure/generate_case.py',
        '"$(BLENDER_BIN)" -b --python-exit-code 1 -P enclosure/render_pictures.py',
    ]
    assert "generate_shell" not in makefile
    phony: list[str] = next(line for line in makefile.splitlines() if line.startswith(".PHONY:")).split()[1:]
    assert "enclosure" not in phony
    assert re.search(r"^enclosure\s*:", makefile, flags=re.MULTILINE) is None


def _load_checker() -> ModuleType:
    """Import the printability checker from its file path; it needs only the standard library.

    Returns:
        The loaded `check_printability` module.

    """
    spec: ModuleSpec | None = importlib.util.spec_from_file_location("check_printability", CHECK_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    # Registered for the run, so that its NamedTuples can find their module.
    sys.modules["check_printability"] = module
    spec.loader.exec_module(module)
    return module


def _box(low: Vertex, high: Vertex) -> list[Triangle]:
    """Make the twelve outward-wound triangles of an axis-aligned box.

    Args:
        low: Lowest corner.
        high: Highest corner.

    Returns:
        The triangles.

    """
    (x0, y0, z0), (x1, y1, z1) = low, high
    c: list[Vertex] = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
    quads: list[tuple[int, int, int, int]] = [
        (0, 2, 3, 1),  # bottom, facing -Z
        (4, 5, 7, 6),  # top, facing +Z
        (0, 1, 5, 4),  # front, facing -Y
        (2, 6, 7, 3),  # back, facing +Y
        (0, 4, 6, 2),  # left, facing -X
        (1, 3, 7, 5),  # right, facing +X
    ]
    return [tri for a, b, d, e in quads for tri in ((c[a], c[b], c[d]), (c[a], c[d], c[e]))]


def _ears(section: list[Point]) -> list[tuple[int, int, int]]:
    """Cut a simple polygon into triangles by clipping ears.

    Args:
        section: The polygon's corners, counterclockwise.

    Returns:
        Triangles as corner indices, each counterclockwise.

    """

    def cross(o: Point, a: Point, b: Point) -> float:
        """Give the z component of (a - o) x (b - o).

        Args:
            o: Origin.
            a: First point.
            b: Second point.

        Returns:
            Twice the signed area of the triangle o, a, b.

        """
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    left: list[int] = list(range(len(section)))
    triangles: list[tuple[int, int, int]] = []
    while len(left) > 3:
        for k, current in enumerate(left):
            before, after = left[k - 1], left[(k + 1) % len(left)]
            a, b, c = section[before], section[current], section[after]
            if cross(a, b, c) <= 0:
                continue
            others: list[Point] = [section[i] for i in left if i not in (before, current, after)]
            if any(cross(a, b, p) >= 0 and cross(b, c, p) >= 0 and cross(c, a, p) >= 0 for p in others):
                continue
            triangles.append((before, current, after))
            left.remove(current)
            break
    triangles.append((left[0], left[1], left[2]))
    return triangles


def _prism(section: list[Point], y0: float, y1: float) -> list[Triangle]:
    """Make an outward-wound prism along Y from a section in the X-Z plane, counterclockwise seen from -Y.

    Args:
        section: The section's corners as (x, z).
        y0: Start of the prism.
        y1: End of the prism.

    Returns:
        The triangles.

    """
    n: int = len(section)
    front: list[Vertex] = [(x, y0, z) for x, z in section]
    back: list[Vertex] = [(x, y1, z) for x, z in section]
    triangles: list[Triangle] = [(front[a], front[b], front[c]) for a, b, c in _ears(section)]
    triangles += [(back[a], back[c], back[b]) for a, b, c in _ears(section)]
    for i in range(n):
        j: int = (i + 1) % n
        triangles += [(front[i], back[i], back[j]), (front[i], back[j], front[j])]
    return triangles


def _floating_pyramid() -> list[Triangle]:
    """Make a 30 x 30 x 2 mm plate with a separate upside-down pyramid over it, its tip floating 3 mm above the plate.

    The pyramid's four faces lean 45 degrees, so no slope is too flat: only its tip, hanging in the air, needs support.

    Returns:
        The triangles of both bodies.

    """
    tip: Vertex = (15.0, 15.0, 5.0)
    top: list[Vertex] = [(5.0, 5.0, 15.0), (25.0, 5.0, 15.0), (25.0, 25.0, 15.0), (5.0, 25.0, 15.0)]
    sides: list[Triangle] = [(tip, top[(k + 1) % 4], top[k]) for k in range(4)]
    return _box((0, 0, 0), (30, 30, 2)) + sides + [(top[0], top[1], top[2]), (top[0], top[2], top[3])]


def _write(tmp_path: Path, name: str, triangles: list[Triangle]) -> Path:
    """Write a shape as a binary STL for the checker.

    Args:
        tmp_path: Folder.
        name: File name.
        triangles: The shape.

    Returns:
        The STL's path.

    """
    path: Path = tmp_path / name
    data: bytes = b"".join(struct.pack("<12fH", 0, 0, 0, *a, *b, *c, 0) for a, b, c in triangles)
    path.write_bytes(b"test".ljust(80, b"\0") + struct.pack("<I", len(triangles)) + data)
    return path


def test_printability_checker_passes_the_committed_parts(capsys: pytest.CaptureFixture[str]) -> None:
    """The checker places both committed parts as the project does and finds that they print without supports.

    The base's only faces that look down off the bed are the tie groove's two 45 degree slopes and its 0.4 mm top;
    the lid lies on its outer face and has none. Both parts lie where both of the H2C's nozzles reach.

    Args:
        capsys: Captures the report.

    """
    checker: ModuleType = _load_checker()
    assert checker.main([]) == 0
    report: str = capsys.readouterr().out
    assert "All parts print without supports." in report

    placements: dict[str, list[float]] = checker.read_placements(PROJECT_3MF)
    base = checker.check_part("case_base.stl", checker.place(checker.read_stl(BASE_STL), placements["case_base.stl"]))
    lid = checker.check_part("case_lid.stl", checker.place(checker.read_stl(LID_STL), placements["case_lid.stl"]))
    for part in (base, lid):
        assert part.passed and part.fits and part.closed
        # Floor down and outer face down: the parts' largest faces lie on the bed.
        assert part.low[2] == pytest.approx(0.0, abs=1e-4)
        assert part.bed_area > 6000.0
    real = [overhang for overhang in base.overhangs if not overhang.sliver]
    assert sorted(round(overhang.flattest, 2) for overhang in real) == [0.0, 45.0, 45.0]
    (top,) = [overhang for overhang in real if overhang.flattest == pytest.approx(0.0, abs=0.01)]
    assert top.bridge == pytest.approx(0.4, abs=0.01)
    assert top.reach == 0.0
    assert top.low == pytest.approx(2.35, abs=1e-4)
    assert all(overhang.area < 1e-3 for overhang in base.overhangs if overhang.sliver)
    assert lid.overhangs == ()
    # Nothing hangs in the air: the groove's slopes meet upright sides that reach the bed.
    assert base.hanging == lid.hanging == ()
    # The thinnest wall is the 0.85 mm of floor above the groove's top; the smallest gap a 2.1 mm pilot hole (as a
    # 48-sided polygon, 2.096 mm across its flats) in the base and a 2.3 mm vent in the lid.
    assert base.wall.distance == pytest.approx(0.85, abs=0.01)
    assert base.gap.distance == pytest.approx(2.1 * math.cos(math.pi / 48), abs=0.01)
    assert lid.wall.distance == pytest.approx(2.4, abs=0.01)
    assert lid.gap.distance == pytest.approx(2.3, abs=0.01)


@pytest.mark.parametrize(
    ("shape", "passes", "why"),
    [
        # A 10 mm cube under a 30 x 30 mm plate: the plate reaches 10 mm out with nothing under it.
        ("mushroom", False, "needs support"),
        # Two posts 20 mm apart with a beam across: a 20 mm bridge.
        ("long bridge", False, "needs support"),
        # The same with the posts 3 mm apart: a short bridge.
        ("short bridge", True, ""),
        # A block that widens upwards at 45 degrees on both sides, like the groove's slopes.
        ("45 degree roof", True, ""),
        # A 30 degree slope from the horizontal, flatter than 45.
        ("30 degree slope", False, "needs support"),
        # A plate 400 mm long, larger than the H2C's bed.
        ("too long", False, "does not fit"),
        # A fin 0.3 mm thick: thinner than one line of the 0.4 mm nozzle.
        ("thin fin", False, "too thin"),
        # An upside-down pyramid with 45 degree faces floating over a plate: its tip starts in mid-air.
        ("floating pyramid", False, "hangs"),
        # A roof on two posts with a 45 degree V hanging from it between them: the V's bottom edge is in mid-air.
        ("hanging V", False, "hangs"),
    ],
)
def test_printability_checker_judges_made_up_shapes(tmp_path: Path, shape: str, passes: bool, why: str) -> None:
    """The checker fails a shape that needs supports, does not fit or is too thin, and passes the ones that print.

    Args:
        tmp_path: Folder for the STL.
        shape: Which shape.
        passes: Whether it must pass.
        why: What must fail, for the shapes that fail.

    """
    checker: ModuleType = _load_checker()
    root3: float = math.sqrt(3)
    shapes: dict[str, list[Triangle]] = {
        "mushroom": _prism([(-5, 0), (5, 0), (5, 10), (15, 10), (15, 12), (-15, 12), (-15, 10), (-5, 10)], -15, 15),
        "long bridge": _prism([(-12, 0), (-10, 0), (-10, 8), (10, 8), (10, 0), (12, 0), (12, 10), (-12, 10)], -5, 5),
        "short bridge": _prism(
            [(-3.5, 0), (-1.5, 0), (-1.5, 8), (1.5, 8), (1.5, 0), (3.5, 0), (3.5, 10), (-3.5, 10)], -5, 5
        ),
        "45 degree roof": _prism([(-2, 0), (2, 0), (12, 10), (-12, 10)], -5, 5),
        "30 degree slope": _prism([(-2, 0), (2, 0), (2 + 10 * root3, 10), (-2, 10)], -5, 5),
        "too long": _box((0, 0, 0), (400, 10, 2)),
        "thin fin": _box((0, 0, 0), (20, 0.3, 10)),
        "floating pyramid": _floating_pyramid(),
        "hanging V": _prism(
            [(-12, 0), (-10, 0), (-10, 20), (0, 10), (10, 20), (10, 0), (12, 0), (12, 22), (-12, 22)], -5, 5
        ),
    }
    path: Path = _write(tmp_path, f"{shape}.stl", shapes[shape])
    triangles: list[Triangle] = checker.read_stl(path)
    low, high = checker.bounds(triangles)
    centre: list[float] = [
        1,
        0,
        0,
        0,
        1,
        0,
        0,
        0,
        1,
        175 - (low[0] + high[0]) / 2,
        160 - (low[1] + high[1]) / 2,
        -low[2],
    ]
    report = checker.check_part(path.name, checker.place(triangles, centre))
    assert report.passed is passes, report
    if why == "needs support":
        assert any(overhang.needs_support for overhang in report.overhangs), report
    elif why == "does not fit":
        assert not report.fits
    elif why == "too thin":
        assert report.wall.distance < checker.MIN_WALL
    elif why == "hangs":
        assert report.hanging, report
        assert not any(overhang.needs_support for overhang in report.overhangs), report
    if passes or why != "hangs":
        assert report.hanging == (), report
    assert checker.main([str(path)]) == (0 if passes else 1)


# What the project must name: Bambu Studio 02.09.02.62's own system presets for the H2C, as typed here from the
# installed preset folders, and the plate the H2C's machine model names as its default.
H2C_PROJECT: dict[str, object] = {
    "printer_model": "Bambu Lab H2C",
    "printer_settings_id": "Bambu Lab H2C 0.4 nozzle",
    "print_settings_id": "0.20mm High Quality @BBL H2C",
    "filament_settings_id": ["Generic PETG @BBL H2C 0.4 nozzle"],
    "filament_type": ["PETG"],
    "nozzle_diameter": ["0.4", "0.4"],
    "curr_bed_type": "Textured PEI Plate",
    "enable_support": "0",
}
# The H2C's build volume as Bambu Studio's machine preset gives it: what both nozzles reach is X 25-325 mm, Y 0-320
# mm and 320 mm high.
H2C_BOTH_NOZZLES: tuple[tuple[float, float], tuple[float, float], float] = ((25.0, 325.0), (0.0, 320.0), 320.0)


def _project_settings() -> dict[str, Any]:
    """Read the committed project's settings.

    Returns:
        The project's settings.

    """
    with ZipFile(PROJECT_3MF) as archive:
        return json.loads(archive.read("Metadata/project_settings.config"))


def test_project_is_set_up_for_the_h2c_with_petg() -> None:
    """The project names the H2C, a 0.4 mm nozzle, Generic PETG and the textured PEI plate, with supports off.

    Both parts are on its one plate, lying where both nozzles reach.

    """
    settings: dict[str, Any] = _project_settings()
    assert {key: settings.get(key) for key in H2C_PROJECT} == H2C_PROJECT
    checker: ModuleType = _load_checker()
    assert (checker.BED_X, checker.BED_Y, checker.BUILD_HEIGHT) == H2C_BOTH_NOZZLES
    placements: dict[str, list[float]] = checker.read_placements(PROJECT_3MF)
    assert set(placements) == {BASE_STL.name, LID_STL.name}
    (x_range, y_range, height) = H2C_BOTH_NOZZLES
    for stl, placement in placements.items():
        # Placed, not turned: the rotation part of each placement is the identity.
        assert placement[:9] == [1, 0, 0, 0, 1, 0, 0, 0, 1], stl
        low, high = checker.bounds(checker.place(checker.read_stl(CASE_OUTPUT / stl), placement))
        assert x_range[0] <= low[0] and high[0] <= x_range[1], stl
        assert y_range[0] <= low[1] and high[1] <= y_range[1], stl
        assert low[2] == pytest.approx(0.0, abs=1e-4) and high[2] <= height, stl


def _preset(kind: str, name: str) -> dict[str, Any]:
    """Read one of the installed Bambu Studio's system presets, with what it inherits.

    Args:
        kind: `machine`, `process` or `filament`.
        name: The preset's name.

    Returns:
        Its settings.

    """
    settings: dict[str, Any] = json.loads((STUDIO_PROFILES / kind / f"{name}.json").read_text(encoding="utf-8"))
    parent: object = settings.get("inherits")
    return {**(_preset(kind, parent) if isinstance(parent, str) else {}), **settings}


@pytest.mark.skipif(not STUDIO_PROFILES.is_dir(), reason="Bambu Studio is not installed here")
def test_project_presets_exist_in_the_installed_bambu_studio() -> None:
    """The presets the project names are system presets of the installed Bambu Studio, and they fit together.

    The checker's build volume is the one the H2C's machine preset gives.

    """
    settings: dict[str, Any] = _project_settings()
    machine: dict[str, Any] = _preset("machine", str(settings["printer_settings_id"]))
    process: dict[str, Any] = _preset("process", str(settings["print_settings_id"]))
    (filament_name,) = settings["filament_settings_id"]
    filament: dict[str, Any] = _preset("filament", str(filament_name))
    for preset in (machine, process, filament):
        assert preset["from"] == "system"
        assert preset["instantiation"] == "true"
    assert machine["printer_model"] == "Bambu Lab H2C"
    assert machine["nozzle_diameter"] == ["0.4", "0.4"]
    assert settings["printer_settings_id"] in process["compatible_printers"]
    assert settings["printer_settings_id"] in filament["compatible_printers"]
    assert filament["filament_type"] == ["PETG"]
    # The plate: the H2C's machine model names it as its default, does not list it as unsupported, and the filament
    # has a bed temperature for it.
    model: dict[str, Any] = json.loads((STUDIO_PROFILES / "machine" / "Bambu Lab H2C.json").read_text("utf-8"))
    assert model["default_bed_type"] == settings["curr_bed_type"] == "Textured PEI Plate"
    assert "Textured PEI Plate" not in str(model["not_support_bed_type"]).split(";")
    assert int(filament["textured_plate_temp"][0]) > 0
    # The build volume the checker uses is what both nozzles reach in this preset.
    assert machine["printable_area"] == ["0x0", "330x0", "330x320", "0x320"]
    assert machine["extruder_printable_area"] == ["0x0,325x0,325x320,0x320", "25x0,330x0,330x320,25x320"]
    assert machine["extruder_printable_height"] == ["320", "325"]
    checker: ModuleType = _load_checker()
    assert checker.read_preset_volume()["extruder_printable_height"] == ["320", "325"]


def test_pictures_are_rebuilt_by_the_render_script() -> None:
    """The two pictures in the README come from render_pictures.py, which writes exactly them, without a stamp."""
    source: str = RENDER_SCRIPT.read_text(encoding="utf-8")
    pictures: set[str] = {name for name in OUTPUT_FILES if name.endswith(".jpg")}
    assert pictures == {"case-assembled.jpg", "case-plate.jpg"}
    for name in pictures:
        assert f'OUTPUT / "{name}"' in source
        assert (CASE_OUTPUT / name).read_bytes()[:3] == b"\xff\xd8\xff"
    assert source.count("render(OUTPUT / ") == 2
    # The assembled picture shows the LED where the generator puts it, and no stamp carries the scene's path.
    assert "case.build_led_reference()" in source
    # The LED sits low, so the picture looks straight into the opening: the camera is within the 15.4 degrees off the
    # lid's normal (from the opening's centre at the lid's top, 38.0 mm up) in which the LED's tip is seen.
    assembled: str = source[source.index("def assembled(") : source.index("def plate(")]
    (call,) = re.findall(r"aim_camera\(\(([^)]*)\), \(([^)]*)\), ([\d.]+)\)", assembled)
    camera: list[float] = [float(value) for value in call[0].split(",")]
    aim: list[float] = [float(value) for value in call[1].split(",")]
    off: float = math.hypot(camera[0] - LED_OPENING_CENTRE[0], camera[1] - LED_OPENING_CENTRE[1])
    assert math.degrees(math.atan2(off, camera[2] - 38.0)) < 15.4
    # Camera and target share X, so the picture is not rolled: the front wall stays at its bottom.
    assert camera[0] == aim[0]
    assert 'attribute.startswith("use_stamp")' in source
    makefile: str = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert '"$(BLENDER_BIN)" -b --python-exit-code 1 -P enclosure/render_pictures.py' in makefile
    for target in ("case-pictures:", "printability:", "slice-check:"):
        assert f"\n{target}" in makefile, target


def _load_slice_script() -> ModuleType:
    """Import the slicing script from its file path; it needs only the standard library to load.

    Returns:
        The loaded `slice_project` module.

    """
    spec: ModuleSpec | None = importlib.util.spec_from_file_location("slice_project", SLICE_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    sys.modules["slice_project"] = module
    spec.loader.exec_module(module)
    return module


def test_slice_script_reads_features_and_header_from_gcode(tmp_path: Path) -> None:
    """The slicing script adds up the filament under each feature label and finds the bridges and the header figures.

    Args:
        tmp_path: Folder for a made-up G-code file.

    """
    slicer: ModuleType = _load_slice_script()
    gcode: Path = tmp_path / "plate_1.gcode"
    gcode.write_text(
        "; HEADER_BLOCK_START\n"
        "; model printing time: 1h 2m 3s; total estimated time: 1h 7m 8s\n"
        "; total filament length [mm] : 1234.50\n"
        "; total filament weight [g] : 3.70\n"
        "M83\n"
        "; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n"
        "; FEATURE: Outer wall\nG1 X1 Y1 E0.5\nG1 X2 Y1 E0.25\nG1 X3 Y1 E-0.8\n"
        "; Z_HEIGHT: 2.6\n"
        "; FEATURE: Bridge\nG1 X10 Y20 E0.1\nG1 X12.5 Y21 E0.2\n"
        "; FEATURE: Support interface\nG1 X5 Y5 E0.3\n",
        encoding="utf-8",
    )
    header, features, bridges = slicer.read_gcode(gcode)
    assert header == {"model_time": "1h 2m 3s", "total_time": "1h 7m 8s", "length_mm": "1234.50", "weight_g": "3.70"}
    assert features == pytest.approx({"Outer wall": 0.75, "Bridge": 0.3, "Support interface": 0.3})
    assert bridges == [(2.6, [10.0, 20.0, 12.5, 21.0], pytest.approx(0.3))]

    done = slicer.Slice("made up", 0, "Success.", "", (), 3.7, 1.2345, "", "", features, (), (), True)
    assert done.support == pytest.approx(0.3)


def test_slice_script_switches_supports_on_in_a_copy(tmp_path: Path) -> None:
    """The supports-on slices change only the support settings, in a copy of the project, and are judged at 30 degrees.

    Args:
        tmp_path: Folder for the copy.

    """
    slicer: ModuleType = _load_slice_script()
    copy: Path = tmp_path / "supports.3mf"
    judged = [supports for supports in slicer.SUPPORTS_ON if supports.judged]
    assert {supports.changes["support_type"] for supports in judged} == {"tree(auto)", "normal(auto)"}
    assert all("support_threshold_angle" not in supports.changes for supports in judged)
    slicer.project_variant(PROJECT_3MF, copy, judged[0].changes)
    with ZipFile(PROJECT_3MF) as original, ZipFile(copy) as changed:
        assert original.namelist() == changed.namelist()
        before: dict[str, object] = json.loads(original.read("Metadata/project_settings.config"))
        after: dict[str, object] = json.loads(changed.read("Metadata/project_settings.config"))
        for name in original.namelist():
            if name != "Metadata/project_settings.config":
                assert original.read(name) == changed.read(name), name
    assert {key for key in after if after[key] != before.get(key)} == {"enable_support"}
    assert (after["enable_support"], after["support_type"]) == ("1", "tree(auto)")
    assert slicer.instances(PROJECT_3MF).keys() == {BASE_STL.name, LID_STL.name}
