"""Export the editable Bambu Studio project that puts the case's base and lid on one plate.

Studio's own arrangement leaves the two parts 2 mm apart, so a brim added in Studio would join them. The lid is then
moved `PLATE_GAP` away from the base along Y, and Studio redraws the project's plate pictures for the new places.

"""

from __future__ import annotations

import json
import re
import struct
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from zipfile import ZipFile

STUDIO: Path = Path("/Applications/BambuStudio.app/Contents")
PROFILES: Path = STUDIO / "Resources/profiles/BBL"
OUTPUT_DIR: Path = Path(__file__).resolve().parent / "output/case"
PROJECT: str = "ac_control_case.3mf"
PARTS: tuple[str, str] = ("case_base.stl", "case_lid.stl")
# The gap left between the base and the lid on the plate, in mm: wide enough for a 5 mm brim round each part, or a
# 10 mm one round either, to stay apart.
PLATE_GAP: float = 20.0
MODEL_FILE: str = "3D/3dmodel.model"
ITEM_PATTERN: str = r'(<item objectid="{object_id}"[^>]*?transform=")([^"]*)(")'


def read_profile(folder: Path, name: str) -> dict[str, Any]:
    """Resolve the inherited settings and included templates of a bundled preset.

    Args:
        folder: Machine, process or filament preset directory from Bambu Studio.
        name: Name of the requested JSON preset.

    Returns:
        The complete preset for Studio's command-line importer.

    """
    settings: dict[str, Any] = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
    parent: str | None = settings.pop("inherits", None)
    result: dict[str, Any] = read_profile(folder, parent) if parent else {}
    for template in settings.pop("include", []):
        result.update(read_profile(folder, template))
    result.update(settings)
    return result


def use_printer_nozzles(project: Path) -> None:
    """Let Studio derive the nozzle inventory from the selected printer profile.

    Args:
        project: Unsliced project written by Studio's CLI.

    """
    settings_file: str = "Metadata/project_settings.config"
    updated: Path = project.with_suffix(".tmp")
    with ZipFile(project) as source:
        settings: dict[str, Any] = json.loads(source.read(settings_file))
        # Studio 2.9.1 interprets an empty inventory written by its own CLI as
        # zero available nozzles on the H2C. Absent keys use the machine profile.
        # https://github.com/bambulab/BambuStudio/issues/12956
        empty: list[str] = [
            key for key in ("extruder_nozzle_stats", "extruder_nozzle_stats_new") if settings.get(key) == []
        ]
        if not empty:
            return
        for key in empty:
            del settings[key]
        with ZipFile(updated, "w") as output:
            for entry in source.infolist():
                data = (
                    json.dumps(settings, indent=4).encode() if entry.filename == settings_file else source.read(entry)
                )
                output.writestr(entry, data)
    updated.replace(project)


def stl_depth(path: Path) -> float:
    """Measure a binary STL's size along Y.

    Args:
        path: The STL.

    Returns:
        Its largest Y minus its smallest, in mm.

    """
    data: bytes = path.read_bytes()
    (count,) = struct.unpack_from("<I", data, 80)
    ys: list[float] = [
        struct.unpack_from("<f", data, 84 + 50 * index + 12 + 12 * corner + 4)[0]
        for index in range(count)
        for corner in range(3)
    ]
    return max(ys) - min(ys)


def object_ids(project: Path) -> dict[str, str]:
    """Read which project object each STL became.

    Args:
        project: The 3MF project.

    Returns:
        Each STL's file name to its object id in `3D/3dmodel.model`.

    """
    with ZipFile(project) as archive:
        settings: str = archive.read("Metadata/model_settings.config").decode("utf-8")
    return {
        name: object_id
        for object_id, name in re.findall(r'<object id="(\d+)">\s*<metadata key="name" value="([^"]+)"/>', settings)
    }


def item_transform(model: str, object_id: str) -> list[str]:
    """Read one build item's transform from the project's model file.

    Args:
        model: The text of `3D/3dmodel.model`.
        object_id: The item's object id.

    Returns:
        The twelve numbers, as written.

    Raises:
        ValueError: If the model has no single build item for that object.

    """
    found: list[tuple[str, str, str]] = re.findall(ITEM_PATTERN.format(object_id=object_id), model)
    if len(found) != 1:
        raise ValueError(f"expected one build item for object {object_id}, found {len(found)}")
    return found[0][1].split()


def rewrite(project: Path, changes: dict[str, bytes], drop: tuple[str, ...] = ()) -> None:
    """Replace entries of a 3MF archive, and leave some out, keeping every other entry as it is.

    Args:
        project: The archive, rewritten in place.
        changes: Entry name to its new content.
        drop: Names of entries to leave out.

    """
    updated: Path = project.with_suffix(".tmp")
    with ZipFile(project) as source, ZipFile(updated, "w") as output:
        for entry in source.infolist():
            if entry.filename in drop:
                continue
            output.writestr(entry, changes.get(entry.filename, source.read(entry)))
    updated.replace(project)


def space_parts(project: Path, gap: float = PLATE_GAP) -> None:
    """Move the lid along Y so that `gap` mm of plate lies between it and the base.

    The base keeps Studio's place. The lid keeps its X and goes to the side of the base Studio put it on.

    Args:
        project: The 3MF project Studio wrote.
        gap: The gap between the two parts, in mm.

    """
    ids: dict[str, str] = object_ids(project)
    base_name, lid_name = PARTS
    with ZipFile(project) as archive:
        model: str = archive.read(MODEL_FILE).decode("utf-8")
    base: list[str] = item_transform(model, ids[base_name])
    lid: list[str] = item_transform(model, ids[lid_name])
    distance: float = (stl_depth(OUTPUT_DIR / base_name) + stl_depth(OUTPUT_DIR / lid_name)) / 2 + gap
    side: float = 1.0 if float(lid[10]) > float(base[10]) else -1.0
    lid[10] = f"{float(base[10]) + side * distance:g}"
    model = re.sub(
        ITEM_PATTERN.format(object_id=ids[lid_name]),
        lambda match: match.group(1) + " ".join(lid) + match.group(3),
        model,
    )
    rewrite(project, {MODEL_FILE: model.encode("utf-8")})


def redraw_plate_pictures(project: Path, config: Path) -> None:
    """Have Studio draw the project's plate pictures again for the parts' places.

    Studio keeps the pictures a project already has, so a copy without them is opened and saved again, and its new
    pictures are put in the project. Nothing else of that copy is used: Studio also rewrites the transforms.

    Args:
        project: The 3MF project.
        config: Studio's scratch data folder.

    """
    with TemporaryDirectory(dir=project.parent) as redraw_dir:
        folder: Path = Path(redraw_dir)
        bare: Path = folder / "bare.3mf"
        with ZipFile(project) as source:
            pictures: list[str] = [name for name in source.namelist() if name.endswith(".png")]
        bare.write_bytes(project.read_bytes())
        rewrite(bare, {}, drop=tuple(pictures))
        # Studio runs locally with a fixed executable and argument list.
        subprocess.run(  # nosec B603
            [
                str(STUDIO / "MacOS/BambuStudio"),
                "--datadir",
                str(config),
                "--arrange",
                "0",
                "--outputdir",
                str(folder),
                "--export-3mf",
                "redrawn.3mf",
                str(bare),
            ],
            cwd=folder,
            check=True,
        )
        with ZipFile(folder / "redrawn.3mf") as redrawn:
            drawn: dict[str, bytes] = {name: redrawn.read(name) for name in pictures}
    rewrite(project, drawn)


def export_project() -> Path:
    """Arrange the base and the lid on one plate and save them as a single-plate project.

    Returns:
        The path to the local, unsliced 3MF project.

    """
    presets: dict[str, str] = {
        "machine": "Bambu Lab H2C 0.4 nozzle",
        "process": "0.20mm High Quality @BBL H2C",
        "filament": "Generic PETG @BBL H2C 0.4 nozzle",
    }
    with TemporaryDirectory() as temp_dir, TemporaryDirectory(dir=OUTPUT_DIR) as staging_dir:
        scratch: Path = Path(temp_dir)
        for kind, name in presets.items():
            profile: dict[str, Any] = read_profile(PROFILES / kind, name)
            if kind == "process":
                profile["curr_bed_type"] = "Textured PEI Plate"
            (scratch / f"{kind}.json").write_text(json.dumps(profile), encoding="utf-8")
        # Studio runs locally with a fixed executable and argument list.
        subprocess.run(  # nosec B603
            [
                str(STUDIO / "MacOS/BambuStudio"),
                "--datadir",
                str(scratch / "config"),
                "--arrange",
                "1",
                "--orient",
                "0",
                "--load-settings",
                f"{scratch}/machine.json;{scratch}/process.json",
                "--load-filaments",
                str(scratch / "filament.json"),
                "--outputdir",
                staging_dir,
                "--export-3mf",
                PROJECT,
                *PARTS,
            ],
            cwd=OUTPUT_DIR,
            check=True,
        )
        staged: Path = Path(staging_dir) / PROJECT
        space_parts(staged)
        redraw_plate_pictures(staged, scratch / "config")
        use_printer_nozzles(staged)
        return staged.replace(OUTPUT_DIR / PROJECT)


if __name__ == "__main__":
    print(export_project())
