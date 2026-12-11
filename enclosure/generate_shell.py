"""Blender mesh helpers for the case scripts, and the earlier Pi-only shell they were first written for.

`generate_case.py` and `render_pictures.py` import this module's helpers. Run on its own, the script still draws
the earlier shell, an enclosure for the Pi alone that this project no longer ships, into `enclosure/output/`. Do not
print it: it has no room for the interface board, and its lid still has a switch pocket.

Builds a two-piece enclosure (`Shell_Base` and `Shell_Lid`) sized around these
mechanical dimensions (the parts' figures come from DigiKey's product pages and from the
datasheets and drawings that `docs/README.md` lists under "Sources"):
- Raspberry Pi Zero W board: 65.0 x 30.0 x 1.5 mm (M2.5 mounting holes at 58.0 x 23.0 mm)
- Everlight MV5754A 5mm (T-1 3/4) red LED: 5.2 mm lid aperture + 5.9 mm base flange seat
- TE Connectivity 1825910-6 6x6 mm tactile switch (5.0 mm actuator height):
  6.4 x 6.4 mm internal switch pocket + 4.0 mm top plunger aperture
- YAGEO CFR-25JB-52-1K 1 kOhm 1/4W axial resistors (2.4 x 6.3 mm): internal wiring bay
- Tensility 30-00394 gray cable (4.25 mm nominal OD) to PAP-05V-S CN105 plug:
  4.6 mm cable exit notch on the right wall. The black 30-01283 is 4.80 mm nominal.

Usage:
    /Applications/Blender.app/Contents/MacOS/Blender -b -P enclosure/generate_shell.py
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Tuple

try:
    import bmesh  # type: ignore
    import bpy  # type: ignore
except ImportError:
    bpy = None
    bmesh = None


# Mechanical dimensions in millimeters (1 Blender unit = 1 mm)
RPI_LENGTH = 65.0
RPI_WIDTH = 30.0
RPI_PCB_THICKNESS = 1.5
RPI_HOLE_OFFSET = 3.5
RPI_HOLE_SPACING_X = 58.0
RPI_HOLE_SPACING_Y = 23.0
RPI_MOUNT_HOLE_DIA = 2.6

CLEARANCE_XY = 1.5
WALL_THICKNESS = 2.2
FLOOR_THICKNESS = 2.0
LID_THICKNESS = 2.0

INNER_LENGTH = RPI_LENGTH + 2.0 * CLEARANCE_XY  # 68.0 mm
INNER_WIDTH = RPI_WIDTH + 2.0 * CLEARANCE_XY  # 33.0 mm
OUTER_LENGTH = INNER_LENGTH + 2.0 * WALL_THICKNESS  # 72.4 mm
OUTER_WIDTH = INNER_WIDTH + 2.0 * WALL_THICKNESS  # 37.4 mm

STANDOFF_HEIGHT = 4.0
STANDOFF_OUTER_DIA = 5.8
BASE_INNER_DEPTH = 14.0
BASE_TOTAL_HEIGHT = FLOOR_THICKNESS + BASE_INNER_DEPTH  # 16.0 mm

LID_LIP_DEPTH = 2.0
LID_LIP_CLEARANCE = 0.25

# BOM Component Dimensions (from DigiKey's product pages and from the datasheets and drawings docs/README.md lists)
LED_MV5754A_HOLE_DIA = 5.2  # 5.0 mm T-1 3/4 dome + 0.2 mm tolerance
BUTTON_1825910_PLUNGER_DIA = 4.0  # Top actuator hole for 6x6 mm tactile switch
BUTTON_1825910_BODY_SIZE = 6.4  # 6.0 x 6.0 mm switch body + 0.4 mm clearance
CABLE_30_00394_DIA = 4.6  # 4.25 mm jacket OD (Tensility's drawing of the 30-00394) + 0.35 mm tolerance


def clear_scene() -> None:
    """Remove all existing objects and meshes from the active Blender scene.

    Blender's factory start-up file has a File Browser in its Shading workspace, and Blender fills that browser's
    folder from the HOME variable while it loads the file; a saved .blend keeps the folder. So HOME is "/" for that
    load only, and no account's home folder is written into the generated .blend files.

    """
    home: str | None = os.environ.get("HOME")
    os.environ["HOME"] = "/"
    try:
        bpy.ops.wm.read_factory_settings(use_empty=True)
    finally:
        if home is None:
            del os.environ["HOME"]
        else:
            os.environ["HOME"] = home
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 0.001


def create_box(name: str, size: Tuple[float, float, float], location: Tuple[float, float, float]) -> Any:
    """Create a rectangular mesh object with given dimensions and center location.

    Args:
        name: Name for the Blender object.
        size: Tuple of (width_x, depth_y, height_z) in mm.
        location: Tuple of (x, y, z) center coordinates in mm.

    Returns:
        The created Blender Mesh Object.

    """
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=location)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = (size[0], size[1], size[2])
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    return obj


def create_cylinder(
    name: str,
    radius: float,
    depth: float,
    location: Tuple[float, float, float],
    rotation: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    vertices: int = 48,
) -> Any:
    """Create a cylindrical mesh object.

    Args:
        name: Name for the Blender object.
        radius: Cylinder radius in mm.
        depth: Cylinder length/height in mm.
        location: Center coordinates (x, y, z) in mm.
        rotation: Euler rotation (rx, ry, rz) in radians.
        vertices: Circumferential vertex count.

    Returns:
        The created Blender Mesh Object.

    """
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=vertices,
        radius=radius,
        depth=depth,
        location=location,
        rotation=rotation,
    )
    obj = bpy.context.active_object
    obj.name = name
    return obj


def apply_boolean(target: Any, cutter: Any, operation: str = "DIFFERENCE") -> None:
    """Apply a boolean modifier on target using cutter and delete the cutter object.

    Args:
        target: Target mesh object to modify.
        cutter: Cutter/union mesh object.
        operation: Boolean mode ('DIFFERENCE' or 'UNION').

    """
    mod = target.modifiers.new(name=f"Bool_{cutter.name}", type="BOOLEAN")
    mod.operation = operation
    mod.solver = "EXACT"
    mod.object = cutter
    bpy.context.view_layer.objects.active = target
    bpy.ops.object.modifier_apply(modifier=mod.name)
    bpy.data.objects.remove(cutter, do_unlink=True)


def build_shell_base() -> Any:
    """Construct the bottom enclosure shell with RPi Zero W standoffs and cable port.

    Returns:
        The completed `Shell_Base` Blender object.

    """
    base = create_box(
        "Shell_Base",
        (OUTER_LENGTH, OUTER_WIDTH, BASE_TOTAL_HEIGHT),
        (0.0, 0.0, BASE_TOTAL_HEIGHT / 2.0),
    )
    inner_cavity = create_box(
        "Base_Cavity",
        (INNER_LENGTH, INNER_WIDTH, BASE_INNER_DEPTH + 2.0),
        (0.0, 0.0, FLOOR_THICKNESS + (BASE_INNER_DEPTH + 2.0) / 2.0),
    )
    apply_boolean(base, inner_cavity, "DIFFERENCE")

    # 4 x RPi Zero W PCB standoffs (58.0 mm x 23.0 mm hole centers)
    standoff_z = FLOOR_THICKNESS + STANDOFF_HEIGHT / 2.0
    for sx in (-RPI_HOLE_SPACING_X / 2.0, RPI_HOLE_SPACING_X / 2.0):
        for sy in (-RPI_HOLE_SPACING_Y / 2.0, RPI_HOLE_SPACING_Y / 2.0):
            outer_post = create_cylinder(
                f"Standoff_{sx}_{sy}",
                radius=STANDOFF_OUTER_DIA / 2.0,
                depth=STANDOFF_HEIGHT,
                location=(sx, sy, standoff_z),
            )
            apply_boolean(base, outer_post, "UNION")
            pilot_hole = create_cylinder(
                f"Pilot_{sx}_{sy}",
                radius=RPI_MOUNT_HOLE_DIA / 2.0,
                depth=STANDOFF_HEIGHT + 1.0,
                location=(sx, sy, standoff_z + 0.5),
            )
            apply_boolean(base, pilot_hole, "DIFFERENCE")

    # CN105 26 AWG cable exit slot (Ø4.6 mm for Tensility 30-00394 4.25 mm jacket)
    cable_z = BASE_TOTAL_HEIGHT - CABLE_30_00394_DIA / 2.0 - 1.5
    cable_hole = create_cylinder(
        "CN105_Cable_Exit_Cylinder",
        radius=CABLE_30_00394_DIA / 2.0,
        depth=WALL_THICKNESS * 3.0,
        location=(OUTER_LENGTH / 2.0 - WALL_THICKNESS / 2.0, 0.0, cable_z),
        rotation=(0.0, math.pi / 2.0, 0.0),
    )
    apply_boolean(base, cable_hole, "DIFFERENCE")
    cable_slot = create_box(
        "CN105_Cable_Exit_Slot",
        (WALL_THICKNESS * 3.0, CABLE_30_00394_DIA, BASE_TOTAL_HEIGHT - cable_z + 1.0),
        (
            OUTER_LENGTH / 2.0 - WALL_THICKNESS / 2.0,
            0.0,
            cable_z + (BASE_TOTAL_HEIGHT - cable_z + 1.0) / 2.0,
        ),
    )
    apply_boolean(base, cable_slot, "DIFFERENCE")

    # MicroSD card access cutout on left wall (-X)
    sd_z = FLOOR_THICKNESS + STANDOFF_HEIGHT + 1.0
    sd_cutout = create_box(
        "MicroSD_Cutout",
        (WALL_THICKNESS * 3.0, 14.0, 3.5),
        (-OUTER_LENGTH / 2.0 + WALL_THICKNESS / 2.0, 1.9, sd_z),
    )
    apply_boolean(base, sd_cutout, "DIFFERENCE")

    # Side ventilation slots on front/back walls
    for vx in (-20.0, -10.0, 0.0, 10.0, 20.0):
        vent = create_box(
            f"Base_Vent_{vx}",
            (2.2, OUTER_WIDTH + 4.0, 6.0),
            (vx, 0.0, FLOOR_THICKNESS + STANDOFF_HEIGHT + 5.0),
        )
        apply_boolean(base, vent, "DIFFERENCE")

    return base


def build_shell_lid() -> Any:
    """Construct the top snap-fit lid with MV5754A LED and 1825910-6 button mounts.

    Returns:
        The completed `Shell_Lid` Blender object positioned above the base.

    """
    lid_z_center = BASE_TOTAL_HEIGHT + LID_THICKNESS / 2.0
    lid = create_box(
        "Shell_Lid",
        (OUTER_LENGTH, OUTER_WIDTH, LID_THICKNESS),
        (0.0, 0.0, lid_z_center),
    )

    # Inner recessed lip that nests inside Shell_Base
    lip_len = INNER_LENGTH - 2.0 * LID_LIP_CLEARANCE
    lip_wid = INNER_WIDTH - 2.0 * LID_LIP_CLEARANCE
    lip_z = BASE_TOTAL_HEIGHT - LID_LIP_DEPTH / 2.0
    lip_outer = create_box("Lid_Lip_Outer", (lip_len, lip_wid, LID_LIP_DEPTH), (0.0, 0.0, lip_z))
    apply_boolean(lid, lip_outer, "UNION")
    lip_inner = create_box(
        "Lid_Lip_Inner",
        (lip_len - 3.2, lip_wid - 3.2, LID_LIP_DEPTH + 1.0),
        (0.0, 0.0, lip_z),
    )
    apply_boolean(lid, lip_inner, "DIFFERENCE")

    # Notch the lid lip on the +X side so it doesn't pinch the 4.25 mm CN105 cable
    lip_cable_notch = create_box(
        "Lid_Cable_Notch",
        (8.0, CABLE_30_00394_DIA + 1.0, LID_LIP_DEPTH + 2.0),
        (OUTER_LENGTH / 2.0 - WALL_THICKNESS, 0.0, lip_z),
    )
    apply_boolean(lid, lip_cable_notch, "DIFFERENCE")

    # Internal cradle collar for TE 1825910-6 (6x6 mm tactile switch)
    btn_x, btn_y = 14.0, -4.0
    collar_height = 3.5
    collar_z = BASE_TOTAL_HEIGHT - collar_height / 2.0
    switch_collar = create_box(
        "Switch_1825910_Collar",
        (BUTTON_1825910_BODY_SIZE + 3.2, BUTTON_1825910_BODY_SIZE + 3.2, collar_height),
        (btn_x, btn_y, collar_z),
    )
    apply_boolean(lid, switch_collar, "UNION")
    switch_pocket = create_box(
        "Switch_1825910_Pocket",
        (BUTTON_1825910_BODY_SIZE, BUTTON_1825910_BODY_SIZE, collar_height + 0.5),
        (btn_x, btn_y, collar_z - 0.25),
    )
    apply_boolean(lid, switch_pocket, "DIFFERENCE")

    # Through-hole on top lid for 1825910-6 tactile button actuator
    btn_hole = create_cylinder(
        "Button_1825910_Hole",
        radius=BUTTON_1825910_PLUNGER_DIA / 2.0,
        depth=LID_THICKNESS + collar_height + 2.0,
        location=(btn_x, btn_y, BASE_TOTAL_HEIGHT),
    )
    apply_boolean(lid, btn_hole, "DIFFERENCE")

    # Through-hole + bezel collar for Everlight MV5754A 5mm Red Diffused LED
    led_x, led_y = 2.0, -4.0
    led_boss = create_cylinder(
        "LED_MV5754A_Boss",
        radius=(LED_MV5754A_HOLE_DIA + 3.0) / 2.0,
        depth=collar_height,
        location=(led_x, led_y, collar_z),
    )
    apply_boolean(lid, led_boss, "UNION")
    led_hole = create_cylinder(
        "LED_MV5754A_Hole",
        radius=LED_MV5754A_HOLE_DIA / 2.0,
        depth=LID_THICKNESS + collar_height + 4.0,
        location=(led_x, led_y, BASE_TOTAL_HEIGHT),
    )
    apply_boolean(lid, led_hole, "DIFFERENCE")

    # Top lid ventilation slots over RPi Zero CPU region
    for vx in (-24.0, -19.0, -14.0, -9.0):
        vent_slot = create_box(
            f"Lid_Vent_{vx}",
            (2.0, 16.0, LID_THICKNESS + 4.0),
            (vx, -2.0, lid_z_center),
        )
        apply_boolean(lid, vent_slot, "DIFFERENCE")

    return lid


def build_reference_parts() -> list[Any]:
    """Create visual reference models of the RPi Zero W and BOM parts inside the shell.

    Returns:
        List of reference Blender objects stored in the `.blend` file.

    """
    pcb_z = FLOOR_THICKNESS + STANDOFF_HEIGHT + RPI_PCB_THICKNESS / 2.0
    rpi_pcb = create_box(
        "Ref_RPi_Zero_W_PCB",
        (RPI_LENGTH, RPI_WIDTH, RPI_PCB_THICKNESS),
        (0.0, 0.0, pcb_z),
    )
    led_ref = create_cylinder(
        "Ref_LED_MV5754A",
        radius=2.5,
        depth=8.89,
        location=(2.0, -4.0, BASE_TOTAL_HEIGHT - 2.0),
    )
    sw_ref = create_box(
        "Ref_Switch_1825910_6",
        (6.0, 6.0, 5.0),
        (14.0, -4.0, BASE_TOTAL_HEIGHT - 2.0),
    )
    cable_ref = create_cylinder(
        "Ref_Cable_30_00394_CN105",
        radius=4.24 / 2.0,
        depth=22.0,
        location=(OUTER_LENGTH / 2.0 + 4.0, 0.0, BASE_TOTAL_HEIGHT - 3.8),
        rotation=(0.0, math.pi / 2.0, 0.0),
    )
    return [rpi_pcb, led_ref, sw_ref, cable_ref]


def export_stl_binary(objects: list[Any], filepath: Path) -> None:
    """Export one or more Blender mesh objects to a standard binary STL file.

    Args:
        objects: List of Blender mesh objects to triangulate and export.
        filepath: Destination `.stl` path.

    """
    import struct

    depsgraph = bpy.context.evaluated_depsgraph_get()
    triangles: list[Tuple[Tuple[float, float, float], list[Tuple[float, float, float]]]] = []

    for obj in objects:
        eval_obj = obj.evaluated_get(depsgraph)
        mesh = eval_obj.to_mesh()
        bm = bmesh.new()
        bm.from_mesh(mesh)
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bm.transform(obj.matrix_world)
        bm.normal_update()

        for face in bm.faces:
            n = (float(face.normal.x), float(face.normal.y), float(face.normal.z))
            verts = [(float(v.co.x), float(v.co.y), float(v.co.z)) for v in face.verts]
            triangles.append((n, verts))

        bm.free()
        eval_obj.to_mesh_clear()

    header = b"Mitsubishi CN105 RPi Zero W Enclosure Shell".ljust(80, b"\x00")
    with filepath.open("wb") as f:
        f.write(header)
        f.write(struct.pack("<I", len(triangles)))
        for normal, verts in triangles:
            f.write(struct.pack("<3f", *normal))
            for v in verts:
                f.write(struct.pack("<3f", *v))
            f.write(struct.pack("<H", 0))


def generate_all(output_dir: Path) -> dict[str, Path]:
    """Generate the enclosure meshes, export `.stl` files, and save the `.blend` file.

    Args:
        output_dir: Directory where `.stl` and `.blend` artifacts are written.

    Returns:
        Dictionary mapping artifact names to their generated file paths.

    """
    output_dir.mkdir(parents=True, exist_ok=True)
    clear_scene()

    base = build_shell_base()
    lid = build_shell_lid()
    export_stl_binary([base], output_dir / "ac_control_base.stl")
    export_stl_binary([lid], output_dir / "ac_control_lid.stl")
    export_stl_binary([base, lid], output_dir / "ac_control_assembly.stl")

    build_reference_parts()
    blend_path = output_dir / "ac_control_shell.blend"
    # Overwrite the committed scene without leaving a .blend1 backup beside it.
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

    return {
        "base_stl": output_dir / "ac_control_base.stl",
        "lid_stl": output_dir / "ac_control_lid.stl",
        "assembly_stl": output_dir / "ac_control_assembly.stl",
        "blend": blend_path,
    }


if __name__ == "__main__":
    if bpy is not None:
        out = Path(__file__).resolve().parent / "output"
        artifacts = generate_all(out)
        for key, path in artifacts.items():
            print(f"Generated {key}: {path} ({path.stat().st_size} bytes)")
