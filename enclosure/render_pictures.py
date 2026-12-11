"""Render the two pictures of the case that enclosure/README.md shows, from the committed STLs and project.

- `case-assembled.jpg`: the closed case seen from almost straight above, with the lid screwed on: the seven vents over
  the Pi, the four screw holes and the round opening, through which the status LED (drawn red at its soldered height,
  as the case generator's fit reference places it) shows.
- `case-plate.jpg`: the base and the lid on the H2C's plate where ac_control_case.3mf places them: the base floor down,
  open side up, and the lid outer face down, so its underside shows.

Run Blender in background mode with this file as the Python script (`make case-pictures`). Every picture is rendered
with the Workbench engine, so the result depends only on the meshes, the camera and the colours below. No metadata
stamp is written into the pictures, so they carry no file path.

"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET  # nosec B405
from importlib import import_module
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import bpy
from mathutils import Matrix, Vector

# Blender does not put the project root on sys.path when a script is passed with -P.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
case = import_module("enclosure.generate_case")

OUTPUT: Path = Path(__file__).resolve().parent / "output" / "case"
CORE_3MF: str = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
# The H2C's plate from its machine preset: printable_area 330 x 320 mm.
PLATE: tuple[float, float] = (330.0, 320.0)
CASE_GREY: tuple[float, float, float, float] = (0.42, 0.44, 0.47, 1.0)
LED_RED: tuple[float, float, float, float] = (0.9, 0.08, 0.06, 1.0)
PETG_GREEN: tuple[float, float, float, float] = (0.2, 0.5, 0.3, 1.0)
PLATE_GREY: tuple[float, float, float, float] = (0.17, 0.17, 0.19, 1.0)
GRID_GREY: tuple[float, float, float, float] = (0.3, 0.3, 0.33, 1.0)
BACKGROUND: tuple[float, float, float] = (0.93, 0.94, 0.95)


def import_stl(path: Path, name: str, color: tuple[float, float, float, float]) -> Any:
    """Load one STL as a coloured object.

    Args:
        path: The STL.
        name: Object name.
        color: Object colour, shown by the Workbench engine.

    Returns:
        The new object.

    """
    bpy.ops.wm.stl_import(filepath=str(path))
    obj: Any = bpy.context.selected_objects[0]
    obj.name = name
    obj.color = color
    return obj


def placements(project: Path) -> dict[str, Matrix]:
    """Read where the Bambu Studio project puts each part on its plate.

    Args:
        project: The 3MF project.

    Returns:
        Each part's STL name to its placement as a 4 x 4 matrix.

    """
    # Only a project file this repository commits, or one made from it, is parsed here.
    with ZipFile(project) as archive:
        settings: ET.Element = ET.fromstring(archive.read("Metadata/model_settings.config"))  # nosec B314
        model: ET.Element = ET.fromstring(archive.read("3D/3dmodel.model"))  # nosec B314
    names: dict[str, str] = {}
    for obj in settings.findall("object"):
        name: ET.Element | None = obj.find("metadata[@key='name']")
        if name is not None:
            names[obj.get("id", "")] = name.get("value", "")
    found: dict[str, Matrix] = {}
    for item in model.iter(f"{CORE_3MF}item"):
        m: list[float] = [float(value) for value in item.get("transform", "").split()]
        # A 3MF transform lists the matrix column by column, the translation last.
        found[names[item.get("objectid", "")]] = Matrix(
            ((m[0], m[3], m[6], m[9]), (m[1], m[4], m[7], m[10]), (m[2], m[5], m[8], m[11]), (0, 0, 0, 1))
        )
    return found


def add_box(name: str, size: tuple[float, float, float], centre: tuple[float, float, float], color: Any) -> Any:
    """Add a coloured box.

    Args:
        name: Object name.
        size: Size in X, Y and Z.
        centre: Centre.
        color: Object colour.

    Returns:
        The new object.

    """
    obj: Any = case.cad.create_box(name, size, centre)
    obj.color = color
    return obj


def aim_camera(location: tuple[float, float, float], target: tuple[float, float, float], lens: float) -> None:
    """Place the scene's camera and point it at a target.

    Args:
        location: Camera position.
        target: The point it looks at.
        lens: Focal length in mm.

    """
    data: Any = bpy.data.cameras.new("Camera")
    data.lens = lens
    data.clip_end = 5000
    camera: Any = bpy.data.objects.new("Camera", data)
    bpy.context.scene.collection.objects.link(camera)
    camera.location = location
    camera.rotation_euler = (Vector(target) - Vector(location)).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = camera


def setup_render() -> None:
    """Set the Workbench engine, the picture size, plain colours and no metadata stamp."""
    scene: Any = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = 1500
    scene.render.resolution_y = 1000
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "JPEG"
    scene.render.image_settings.quality = 90
    scene.view_settings.view_transform = "Standard"
    shading: Any = scene.display.shading
    shading.light = "STUDIO"
    shading.color_type = "OBJECT"
    shading.show_cavity = False
    shading.show_shadows = True
    shading.shadow_intensity = 0.4
    scene.display.render_aa = "16"
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")
    scene.world.color = BACKGROUND
    # A metadata stamp would carry the scene's file path; switch every stamp field off.
    for attribute in dir(scene.render):
        if attribute.startswith("use_stamp"):
            setattr(scene.render, attribute, False)


def render(path: Path) -> None:
    """Render the scene's camera view to a JPEG.

    Args:
        path: Destination.

    """
    bpy.context.scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


def assembled() -> None:
    """Render the closed case with the LED under the lid's opening."""
    case.cad.clear_scene()
    setup_render()
    import_stl(OUTPUT / "case_base.stl", "Base", CASE_GREY)
    lid: Any = import_stl(OUTPUT / "case_lid.stl", "Lid", CASE_GREY)
    # The lid STL lies roof down, (x, y, z) -> (x, -y, top - z); the same turn puts it back on the base.
    top: float = case.TRAY_HEIGHT + case.LID
    lid.matrix_world = Matrix.Translation((0, 0, top)) @ Matrix.Diagonal(Vector((1, -1, -1, 1)))
    led: Any = case.build_led_reference()
    led.color = LED_RED
    # Seen from almost straight above, a little towards the front wall (-Y): about 8 degrees off vertical at the
    # opening. The LED sits low, its tip about 12 mm under the lid, so it shows only to a view that looks straight in.
    # The camera and its target share X, so the front wall stays at the bottom of the picture.
    aim_camera((6.0, -2.0, 250.0), (6.0, 6.0, 18.0), 45.0)
    render(OUTPUT / "case-assembled.jpg")


def plate() -> None:
    """Render both parts on the plate where the project puts them."""
    case.cad.clear_scene()
    setup_render()
    placed: dict[str, Matrix] = placements(OUTPUT / "ac_control_case.3mf")
    for stl, name in (("case_base.stl", "Base"), ("case_lid.stl", "Lid")):
        obj: Any = import_stl(OUTPUT / stl, name, PETG_GREEN)
        obj.matrix_world = placed[stl]
    add_box("Plate", (PLATE[0], PLATE[1], 1.0), (PLATE[0] / 2, PLATE[1] / 2, -0.5), PLATE_GREY)
    for x in range(10, int(PLATE[0]), 10):
        add_box("Grid", (0.5, PLATE[1], 0.02), (x, PLATE[1] / 2, 0.01), GRID_GREY)
    for y in range(10, int(PLATE[1]), 10):
        add_box("Grid", (PLATE[0], 0.5, 0.02), (PLATE[0] / 2, y, 0.01), GRID_GREY)
    # The parts lie side by side along Y. The camera looks down from beyond the base's cable-slot wall (+X), so the base
    # is on the right with its slot in the near wall and the lid on the left.
    centre: Vector = sum((matrix.translation for matrix in placed.values()), Vector()) / len(placed)
    aim_camera((centre.x + 200.0, centre.y, 230.0), (centre.x, centre.y, 5.0), 40.0)
    render(OUTPUT / "case-plate.jpg")


if __name__ == "__main__":
    assembled()
    plate()
