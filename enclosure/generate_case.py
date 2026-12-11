"""Build the printable controller case with Blender: one base and one lid.

The base holds a Raspberry Pi Zero 2 W or Zero W on four posts and the soldered ElectroCookie mini interface board
beside it, and the five-core CN105 cable leaves through one slot in the wall at the board's row-17 end. The walls
have no other opening: the controller is powered from CN105 inside the case, never from USB.

The lid is a closed plate with seven vents over the Pi, four screw holes and one small round opening straight above
the status LED, so no adult's finger can reach the powered board once the lid is on.

Run Blender in background mode with this file as the Python script.

"""

from __future__ import annotations

import math
import sys
from importlib import import_module
from pathlib import Path
from typing import Any

import bmesh
import bpy
from mathutils import Matrix, Vector

# Blender does not put the project root on sys.path when a script is passed with -P.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
cad = import_module("enclosure.generate_shell")

LENGTH: float = 84.0
WIDTH: float = 82.0
WALL: float = 2.4
FLOOR: float = 3.2
TRAY_HEIGHT: float = 35.6
LID: float = 2.4
PI_Y: float = -21.5
POST: float = 4.6
BOARD_Y: float = 17.0
LID_SCREWS: tuple[tuple[float, float], ...] = tuple(
    (sx * (LENGTH / 2 - 5), sy * (WIDTH / 2 - 4.6)) for sx in (-1, 1) for sy in (-1, 1)
)
INCH: float = 25.4
# The ElectroCookie mini values are nominal, from the manufacturer's dimension drawing and listing text.
# No real board has been measured yet; enclosure/README.md lists the caliper checks to make before printing.
MINI_LENGTH: float = 2.0 * INCH
MINI_WIDTH: float = 1.5 * INCH
# ElectroCookie states no thickness for the mini. 1.6 mm is assumed, the thickness it gives for its snappable board.
MINI_THICKNESS: float = 1.6
MINI_CENTER_HOLE_SPAN: float = 1.6 * INCH
MINI_CENTER_HOLE_DIAMETER: float = 3.2
MINI_CORNER_HOLE_SPAN_X: float = 1.75 * INCH
MINI_CORNER_HOLE_SPAN_Y: float = 1.25 * INCH
MINI_CORNER_HOLE_DIAMETER: float = 2.2
# Same diameter and pilot as the Pi posts: an M2.5 x 6 mm screw through the board leaves 1 mm of pilot below its tip.
MINI_POST_DIAMETER: float = 5.5
MINI_PILOT_DEPTH: float = 5.4
# The posts stand 7.8 mm above the inside floor, which leaves room for the solder tails under the board. The board's
# top is then 12.6 mm above the print bed and 23.0 mm below the lid for the parts soldered on it.
MINI_POST_TOP: float = 11.0
# Long side along X, centred on X = 0, row 1 at -X and column A on the Pi's side (-Y). The 3.2 mm holes lie on the
# centre line between columns E and F, level with rows 1 and 17.
MINI_CENTER_HOLES: tuple[tuple[float, float], ...] = tuple((sx * MINI_CENTER_HOLE_SPAN / 2, BOARD_Y) for sx in (-1, 1))
MINI_CORNER_HOLES: tuple[tuple[float, float], ...] = tuple(
    (sx * MINI_CORNER_HOLE_SPAN_X / 2, BOARD_Y + sy * MINI_CORNER_HOLE_SPAN_Y / 2) for sx in (-1, 1) for sy in (-1, 1)
)
# The board's solder holes: 17 rows one pitch apart along X, and columns A to E and F to J one pitch apart across it,
# with 0.3 in between the centres of E and F on either side of the centre line.
MINI_PITCH: float = 0.1 * INCH
MINI_ROWS: int = 17
MINI_COLUMNS: str = "ABCDEFGHIJ"
MINI_CENTRE_GAP: float = 0.3 * INCH
# The status LED's anode and cathode holes, as the guide's board layout places them.
LED_HOLES: tuple[str, str] = ("H15", "H16")
# Everlight MV5754A: the drawing in the datasheet DigiKey links for the part gives the 5.84 mm rim and the height, at
# most 8.89 mm from the rim's underside to the tip. DigiKey's page gives the same height ("Height (Max) 8.89mm",
# https://www.digikey.com/en/products/detail/everlight-electronics-co-ltd/MV5754A/2675612).
# It is soldered low, with its rim 2 mm above the board, so its tip is about 12.1 mm under the lid, straight below the
# opening: its own 24 degree beam leaves through the opening without meeting the lid.
LED_RIM_DIAMETER: float = 5.84
LED_HEIGHT: float = 8.89
LED_RIM_ABOVE_BOARD: float = 2.0
# The lid's one opening over the LED: 8.0 mm across, narrower than an adult's fingertip.
LED_OPENING_DIAMETER: float = 8.0
# One pair of floor slots past the board's row-17 end, one on each side of the cable and 8.4 mm apart across it
# (along Y). Each slot is 3.6 mm along the cable and 2.8 mm across, which leaves 5.6 mm of floor between them for the
# 4.8 mm jacket. A groove under the floor joins the slots, so a tie threaded through both closes round the jacket and
# holds the cable down on the floor.
TIE_X: float = 30.7
TIE_Y: float = 4.0
TIE_SPAN: float = 8.4
TIE_SLOT: tuple[float, float] = (3.6, 2.8)
# The groove is as wide as the slots at the bed (3.6 mm along the cable), with straight sides 0.75 mm high and then
# 45 degree slopes up to a flat top 0.4 mm wide and 2.35 mm above the bed, which leaves 0.85 mm of floor above it. The
# slicer prints the slopes and the 0.4 mm top without support; a flat ceiling as wide as the tie needs support (Bambu
# Studio's automatic supports fill a 3.6 mm wide, 1.4 mm deep flat groove). A tie 2.5 mm wide and 1.1 mm thick pulled
# up into the groove rests with its edges on the slopes 1.3 mm above the bed, so it stays 0.2 mm inside the bottom.
TIE_GROOVE_SIDE: float = 0.75
TIE_GROOVE_TOP: float = 0.4
TIE_GROOVE_DEPTH: float = TIE_GROOVE_SIDE + (TIE_SLOT[0] - TIE_GROOVE_TOP) / 2
# The five-core cable (Tensility 30-01283, 4.80 +/- 0.3 mm jacket) leaves through the +X wall in line with the tie
# slots. The slot is open at the rim, so the cable is laid in from above, and its round bottom is 0.4 mm above the
# inside floor.
CABLE_SLOT_WIDTH: float = 5.4
CABLE_SLOT_Y: float = TIE_Y
CABLE_SLOT_BOTTOM: float = FLOOR + 0.4


def shell_blank(name: str, length: float, width: float, corner: float, bottom: float, top: float) -> Any:
    """Build a chamfered rectangular prism on the Z axis.

    Args:
        name: Object name.
        length: Overall length in X.
        width: Overall width in Y.
        corner: Setback of the corner chamfers.
        bottom: Lower Z coordinate.
        top: Upper Z coordinate.

    Returns:
        Mesh object with its origin at the assembly origin.

    """
    x, y = length / 2, width / 2
    ring = (
        (-x + corner, -y),
        (x - corner, -y),
        (x, -y + corner),
        (x, y - corner),
        (x - corner, y),
        (-x + corner, y),
        (-x, y - corner),
        (-x, -y + corner),
    )
    verts = [(px, py, z) for z in (bottom, top) for px, py in ring]
    faces: list[tuple[int, ...]] = [tuple(reversed(range(8))), tuple(range(8, 16))]
    faces.extend((i, (i + 1) % 8, 8 + (i + 1) % 8, 8 + i) for i in range(8))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def solid_post(base: Any, name: str, x: float, y: float, top: float, diameter: float) -> None:
    """Fuse a solid round post to the floor of the base.

    Args:
        base: Base mesh.
        name: Object name of the post before it is fused.
        x: Horizontal X center.
        y: Horizontal Y center.
        top: Post top measured from the print bed.
        diameter: Outside diameter.

    """
    # Starting 0.4 mm inside the floor gives the union overlapping volume instead of coincident faces.
    lower: float = FLOOR - 0.4
    stud: Any = cad.create_cylinder(name, diameter / 2, top - lower, (x, y, (top + lower) / 2))
    cad.apply_boolean(base, stud, "UNION")


def screw_post(base: Any, x: float, y: float, top: float, diameter: float, pilot_depth: float) -> None:
    """Fuse a screw boss to the base and bore a blind 2.1 mm pilot.

    Args:
        base: Base mesh.
        x: Horizontal X center.
        y: Horizontal Y center.
        top: Boss top measured from the print bed.
        diameter: Outside diameter.
        pilot_depth: Depth of the pilot below the boss top.

    """
    solid_post(base, "Boss", x, y, top, diameter)
    hole = cad.create_cylinder("Pilot", 1.05, pilot_depth + 1, (x, y, top + (1 - pilot_depth) / 2))
    cad.apply_boolean(base, hole)


def tie_groove_cutter(name: str, x: float, center_y: float, length: float) -> Any:
    """Build the tie groove's cutter: a prism along Y whose section has straight sides, 45 degree slopes and a flat top.

    Args:
        name: Object name.
        x: X center of the groove.
        center_y: Y center of the groove.
        length: Length of the groove along Y.

    Returns:
        Closed mesh object ready for a boolean difference operation.

    """
    half: float = TIE_SLOT[0] / 2
    # The section starts 0.4 mm below the bed, so the groove's open bottom is not coincident with the floor's face.
    # Seen from -Y the corners run counterclockwise, so the cap at the -Y end faces -Y.
    section: list[tuple[float, float]] = [
        (x - half, -0.4),
        (x + half, -0.4),
        (x + half, TIE_GROOVE_SIDE),
        (x + TIE_GROOVE_TOP / 2, TIE_GROOVE_DEPTH),
        (x - TIE_GROOVE_TOP / 2, TIE_GROOVE_DEPTH),
        (x - half, TIE_GROOVE_SIDE),
    ]
    count: int = len(section)
    verts = [(px, py, pz) for py in (center_y - length / 2, center_y + length / 2) for px, pz in section]
    faces: list[tuple[int, ...]] = [tuple(range(count)), tuple(reversed(range(count, 2 * count)))]
    faces.extend((i, count + i, count + (i + 1) % count, (i + 1) % count) for i in range(count))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def tie_anchor(base: Any, x: float, y: float, span: float) -> None:
    """Cut a pair of threading slots, one on each side of the cable, joined by a groove under the floor.

    Args:
        base: Base mesh.
        x: X center of the pair.
        y: Y center of the pair, which is the cable's center line.
        span: Center-to-center separation of the slots across the cable (along Y).

    """
    slot_length, slot_width = TIE_SLOT
    for sign in (-1, 1):
        loc = (x, y + sign * span / 2, FLOOR / 2)
        cad.apply_boolean(base, cad.create_box("Tie slot", (slot_length, slot_width, FLOOR + 1), loc))
    # The groove runs from the outer end of one slot to the outer end of the other.
    cad.apply_boolean(base, tie_groove_cutter("Tie groove", x, y, span + slot_width))


def cable_slot_cutter(
    name: str,
    center_y: float,
    width: float,
    bottom: float,
    top: float,
    x_inner: float,
    x_outer: float,
) -> Any:
    """Build a U-shaped prism along X: two straight sides and a half-round bottom.

    Args:
        name: Object name.
        center_y: Slot center in Y.
        width: Slot width in Y, which is also the diameter of the round bottom.
        bottom: Z coordinate of the lowest point of the round bottom.
        top: Z coordinate where the straight sides end, above the wall's rim.
        x_inner: X coordinate of the cutter's end inside the case.
        x_outer: X coordinate of the cutter's end outside the case.

    Returns:
        Closed mesh object ready for a boolean difference operation.

    """
    radius: float = width / 2
    center_z: float = bottom + radius
    # 24 steps per half turn, the facet size of a 48-sided cylinder from the shared helpers.
    steps: int = 24
    profile: list[tuple[float, float]] = [
        (center_y - radius * math.cos(math.pi * i / steps), center_z - radius * math.sin(math.pi * i / steps))
        for i in range(steps + 1)
    ]
    profile += [(center_y + radius, top), (center_y - radius, top)]
    count: int = len(profile)
    # The profile runs counterclockwise seen from +X, so the outer cap faces +X and the inner cap -X.
    verts = [(px, py, pz) for px in (x_outer, x_inner) for py, pz in profile]
    faces: list[tuple[int, ...]] = [tuple(range(count)), tuple(reversed(range(count, 2 * count)))]
    faces.extend((i, count + i, count + (i + 1) % count, (i + 1) % count) for i in range(count))
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def build_base() -> Any:
    """Create the base: Pi posts, lid-screw bosses, board posts and rests, the floor tie and the cable slot.

    Returns:
        Fused base mesh in print position.

    """
    base = shell_blank("01 | Base", LENGTH, WIDTH, 3.6, 0, TRAY_HEIGHT)
    cavity = shell_blank("Cavity", LENGTH - 2 * WALL, WIDTH - 2 * WALL, 2.2, FLOOR, TRAY_HEIGHT + 1)
    cad.apply_boolean(base, cavity)
    for x, y in LID_SCREWS:
        screw_post(base, x, y, TRAY_HEIGHT, 7.0, 7.5)
    for x in (-29.0, 29.0):
        for y in (PI_Y - 11.5, PI_Y + 11.5):
            screw_post(base, x, y, FLOOR + POST, 5.5, 5.4)

    # Solder tails hang below the soldered board, so it rests on posts instead of the floor. The 2.2 mm corner
    # holes do not pass an M2.5 screw, so the corners get plain rests of the same height.
    for x, y in MINI_CENTER_HOLES:
        screw_post(base, x, y, MINI_POST_TOP, MINI_POST_DIAMETER, MINI_PILOT_DEPTH)
    for x, y in MINI_CORNER_HOLES:
        solid_post(base, "Board pad", x, y, MINI_POST_TOP, MINI_POST_DIAMETER)
    tie_anchor(base, TIE_X, TIE_Y, TIE_SPAN)

    # The cutter starts 1 mm inside the cavity and ends 1 mm outside the wall, so neither face of the wall is
    # coincident with it, and it rises 1 mm above the rim, so the slot is open at the top.
    inner_face: float = LENGTH / 2 - WALL
    cable_slot: Any = cable_slot_cutter(
        "Cable slot",
        CABLE_SLOT_Y,
        CABLE_SLOT_WIDTH,
        CABLE_SLOT_BOTTOM,
        TRAY_HEIGHT + 1,
        inner_face - 1,
        LENGTH / 2 + 1,
    )
    cad.apply_boolean(base, cable_slot)
    return base


def board_hole(hole: str) -> tuple[float, float]:
    """Locate one solder hole of the mini board in case coordinates.

    Args:
        hole: Column letter A to J and row number 1 to 17, such as "H15".

    Returns:
        X and Y of the hole's centre, in mm from the case's centre.

    Raises:
        ValueError: The name is not a hole of the board.

    """
    column, row = hole[:1], hole[1:]
    if column not in MINI_COLUMNS or not row.isdigit() or not 1 <= int(row) <= MINI_ROWS:
        raise ValueError(f"Not a hole of the mini board: {hole!r}")
    # Rows count from row 1 at -X; the middle row lies on X = 0.
    x: float = (int(row) - (MINI_ROWS + 1) / 2) * MINI_PITCH
    index: int = MINI_COLUMNS.index(column)
    half: int = len(MINI_COLUMNS) // 2
    # Columns step by one pitch within a half, and the centre gap takes the place of one pitch between E and F.
    side: float = 1.0 if index >= half else -1.0
    across: float = (index - (half - 0.5)) * MINI_PITCH + side * (MINI_CENTRE_GAP - MINI_PITCH) / 2
    return x, BOARD_Y + across


def led_opening() -> tuple[float, float]:
    """Place the lid's opening straight above the LED, half way between its two leads' holes.

    Returns:
        X and Y of the opening's centre, in mm from the case's centre.

    """
    (x1, y1), (x2, y2) = (board_hole(hole) for hole in LED_HOLES)
    return (x1 + x2) / 2, (y1 + y2) / 2


def build_lid() -> Any:
    """Create the lid: a closed 2.4 mm plate on the base's rim with the LED opening, screw holes and Pi vents.

    Returns:
        Lid in its assembled position.

    """
    top = TRAY_HEIGHT + LID
    center_z = top - LID / 2
    lid = shell_blank("02 | Lid", LENGTH, WIDTH, 3.6, TRAY_HEIGHT, top)
    opening = cad.create_cylinder("LED opening", LED_OPENING_DIAMETER / 2, LID + 2, (*led_opening(), center_z))
    cad.apply_boolean(lid, opening)
    for x, y in LID_SCREWS:
        hole = cad.create_cylinder("Screw clearance", 1.5, LID + 2, (x, y, (top + TRAY_HEIGHT) / 2))
        cad.apply_boolean(lid, hole)
    for x in range(-18, 19, 6):
        cad.apply_boolean(lid, cad.create_box("Pi vent", (2.3, 19, LID + 2), (x, PI_Y, center_z)))
    return lid


def build_mini_reference() -> Any:
    """Model the nominal ElectroCookie mini with its six mounting holes, seated on the board posts.

    Returns:
        Board outline with its holes, before it is made a wireframe.

    """
    mid_z: float = MINI_POST_TOP + MINI_THICKNESS / 2
    board: Any = cad.create_box(
        "ElectroCookie mini | nominal board", (MINI_LENGTH, MINI_WIDTH, MINI_THICKNESS), (0, BOARD_Y, mid_z)
    )
    for diameter, holes in (
        (MINI_CENTER_HOLE_DIAMETER, MINI_CENTER_HOLES),
        (MINI_CORNER_HOLE_DIAMETER, MINI_CORNER_HOLES),
    ):
        for x, y in holes:
            cad.apply_boolean(
                board, cad.create_cylinder("Mounting hole", diameter / 2, MINI_THICKNESS + 2, (x, y, mid_z))
            )
    return board


def build_led_reference() -> Any:
    """Model the space the status LED takes: a cylinder of its rim's diameter from the rim's underside to its tip.

    Returns:
        The LED's envelope, standing on its holes at its soldered height.

    """
    rim: float = MINI_POST_TOP + MINI_THICKNESS + LED_RIM_ABOVE_BOARD
    return cad.create_cylinder(
        "Status LED | rim to tip", LED_RIM_DIAMETER / 2, LED_HEIGHT, (*led_opening(), rim + LED_HEIGHT / 2)
    )


def add_fit_references() -> None:
    """Add the Pi, the mini board and the LED as wireframes, excluded from renders and never exported."""
    refs = bpy.data.collections.new("Fit references | excluded from print")
    bpy.context.scene.collection.children.link(refs)
    pi: Any = cad.create_box("Pi Zero 2 W or Zero W | PCB", (65, 30, 1.6), (0, PI_Y, FLOOR + POST + 0.8))
    for obj in (pi, build_mini_reference(), build_led_reference()):
        obj.users_collection[0].objects.unlink(obj)
        refs.objects.link(obj)
        obj.display_type = "WIRE"
        obj.hide_render = True


def verify_mesh(obj: Any) -> None:
    """Reject open, disjoint or inconsistently wound printable solids.

    Args:
        obj: Completed base or lid.

    Raises:
        ValueError: The printable object is not a closed, single solid.

    """
    bm = bmesh.new()
    try:
        bm.from_mesh(obj.data)
        if not all(e.is_manifold and e.is_contiguous for e in bm.edges) or bm.calc_volume(signed=True) <= 0:
            raise ValueError(f"Invalid solid: {obj.name}")
        bm.verts.ensure_lookup_table()
        seen = {bm.verts[0]}
        todo = list(seen)
        while todo:
            vert = todo.pop()
            for e in vert.link_edges:
                other = e.other_vert(vert)
                if other not in seen:
                    seen.add(other)
                    todo.append(other)
        if len(seen) != len(bm.verts):
            raise ValueError(f"Detached printable geometry: {obj.name}")
    finally:
        bm.free()


def generate(output: Path) -> None:
    """Export the base and the lid in print orientation and save the assembled case.

    Args:
        output: Destination directory for the STLs and native Blender file.

    """
    output.mkdir(parents=True, exist_ok=True)
    cad.clear_scene()
    base = build_base()
    verify_mesh(base)
    cad.export_stl_binary([base], output / "case_base.stl")
    lid = build_lid()
    verify_mesh(lid)
    top = TRAY_HEIGHT + LID
    # Roof-down rotation in exact coordinates keeps the top face flat at Z=0.
    lid.matrix_world = Matrix.Translation((0, 0, top)) @ Matrix.Diagonal(Vector((1, -1, -1, 1)))
    bpy.context.view_layer.update()
    cad.export_stl_binary([lid], output / "case_lid.stl")
    lid.matrix_world = Matrix.Identity(4)
    add_fit_references()
    for area in bpy.context.screen.areas:
        if area.type == "VIEW_3D":
            # Seen from the corner between the cable slot's wall (+X) and the closed wall in front of the Pi (-Y).
            view = area.spaces.active.region_3d
            view.view_rotation = Vector((-0.45, 0.75, -0.85)).to_track_quat("-Z", "Y")
            view.view_distance = 160
            view.view_location = (0, 0, TRAY_HEIGHT / 2)
            area.spaces.active.overlay.show_floor = False
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = base
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(output / "case.blend"), compress=True)


if __name__ == "__main__":
    generate(Path(__file__).resolve().parent / "output" / "case")
