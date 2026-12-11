"""Slice the case's Bambu Studio project for the Bambu Lab H2C and report what the slicer makes of it.

Needs macOS with the Bambu Studio application installed; nothing is printed or sent to a printer. Every slice runs in
a scratch folder, so the result.json and G-code that Studio's command line writes never land in the repository. The
slices are:

- the project as shipped (supports off): it must slice with return code 0 and no warning;
- the same project with supports switched on and automatic, as tree supports (the preset's own type) and as normal
  supports, at the preset's 30 degree threshold: neither may generate support material;
- for information only, normal automatic supports at a 45 degree threshold, stricter than the preset. The tie groove's
  slopes are drawn at exactly 45 degrees, the usual limit for printing without support, and Studio supports a face at
  its threshold angle, so this slice puts support in the groove; it is reported and not judged;
- the base alone and the lid alone, for their own filament and time figures.

For each slice it reads Studio's result.json (return code, warning, grams), the error lines of its log and the
G-code: the header's filament length, weight and times, and the extrusion under each `; FEATURE:` label, so that
bridges, overhang walls and any support can be counted. It exits with status 1 when a slice fails or warns, or when a
judged slice with supports on generates any support.

    python enclosure/slice_project.py [--project PROJECT.3mf] [--keep FOLDER]

"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET  # nosec B405
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from zipfile import ZipFile

STUDIO: Path = Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio")
PROJECT: Path = Path(__file__).resolve().parent / "output" / "case" / "ac_control_case.3mf"
SETTINGS: str = "Metadata/project_settings.config"


class SupportsOn(NamedTuple):
    """One slice with supports switched on.

    Attributes:
        name: Which slice it is.
        changes: The project settings changed from the shipped project.
        judged: Whether support material in it fails the check.

    """

    name: str
    changes: dict[str, str]
    judged: bool


SUPPORTS_ON: tuple[SupportsOn, ...] = (
    SupportsOn("supports on: tree(auto), 30 deg", {"enable_support": "1", "support_type": "tree(auto)"}, True),
    SupportsOn("supports on: normal(auto), 30 deg", {"enable_support": "1", "support_type": "normal(auto)"}, True),
    SupportsOn(
        "for information, stricter than the preset: normal(auto), 45 deg",
        {"enable_support": "1", "support_type": "normal(auto)", "support_threshold_angle": "45"},
        False,
    ),
)
HEADER: dict[str, str] = {
    "model_time": r"^; model printing time: ([^;]+);",
    "total_time": r"total estimated time: (.+)$",
    "length_mm": r"^; total filament length \[mm\] : ([\d.]+)",
    "weight_g": r"^; total filament weight \[g\] : ([\d.]+)",
}


class Slice(NamedTuple):
    """What one slice produced.

    Attributes:
        name: Which slice it was.
        return_code: Studio's return code; 0 is success.
        error: Studio's error string.
        warning: Studio's warning message for the plate; empty when there is none.
        objects: The parts that were printed.
        grams: Filament weight from the G-code header.
        metres: Filament length from the G-code header.
        model_time: Printing time of the parts, from the G-code header.
        total_time: Total estimated time, with the printer's start and end, from the G-code header.
        features: Filament fed under each `; FEATURE:` label, in mm.
        bridges: Each layer that has bridge lines: its Z, the plan box of those lines and the filament they take.
        log_errors: The `[error]` lines of Studio's log, without their time stamps.
        judged: Whether support material in this slice fails the check.

    """

    name: str
    return_code: int
    error: str
    warning: str
    objects: tuple[str, ...]
    grams: float
    metres: float
    model_time: str
    total_time: str
    features: dict[str, float]
    bridges: tuple[tuple[float, tuple[float, float, float, float], float], ...]
    log_errors: tuple[str, ...]
    judged: bool

    @property
    def support(self) -> float:
        """Give the filament fed under any support label.

        Returns:
            Millimetres of filament.

        """
        return sum(length for label, length in self.features.items() if "support" in label.lower())


def instances(project: Path) -> dict[str, str]:
    """Read each part's identify id, the number Studio's `--skip-objects` takes.

    Args:
        project: The 3MF project.

    Returns:
        Each part's STL name to its identify id.

    """
    # Only a project file this repository commits, or one made from it, is parsed here.
    with ZipFile(project) as archive:
        settings: ET.Element = ET.fromstring(archive.read("Metadata/model_settings.config"))  # nosec B314
    names: dict[str, str] = {}
    for obj in settings.findall("object"):
        name: ET.Element | None = obj.find("metadata[@key='name']")
        if name is not None:
            names[obj.get("id", "")] = name.get("value", "")
    found: dict[str, str] = {}
    for instance in settings.iter("model_instance"):
        object_id: ET.Element | None = instance.find("metadata[@key='object_id']")
        identify: ET.Element | None = instance.find("metadata[@key='identify_id']")
        if object_id is not None and identify is not None:
            found[names[object_id.get("value", "")]] = identify.get("value", "")
    return found


def project_variant(source: Path, target: Path, changes: dict[str, str]) -> None:
    """Copy a project with some of its settings changed.

    Args:
        source: The shipped project.
        target: Where to write the copy.
        changes: Setting names and their new values.

    """
    with ZipFile(source) as original, ZipFile(target, "w") as copy:
        for entry in original.infolist():
            data: bytes = original.read(entry)
            if entry.filename == SETTINGS:
                settings: dict[str, object] = json.loads(data)
                settings.update(changes)
                data = json.dumps(settings, indent=4).encode()
            copy.writestr(entry, data)


def read_gcode(path: Path) -> tuple[dict[str, str], dict[str, float], list[tuple[float, list[float], float]]]:
    """Read a sliced plate's G-code: its header figures, the filament under each feature label and the bridges.

    Studio writes relative extrusion (M83), so each move's E value is the filament it feeds.

    Args:
        path: The plate's G-code.

    Returns:
        The header figures, the filament per feature label in mm, and per layer with bridge lines its Z, plan box
        `[x_min, y_min, x_max, y_max]` and the filament they take.

    """
    header: dict[str, str] = {}
    features: dict[str, float] = {}
    bridges: dict[float, tuple[list[float], float]] = {}
    feature: str = ""
    z: float = 0.0
    move = re.compile(r"^G[123] (?:[^;]*?)X([-\d.]+) Y([-\d.]+)(?:[^;]*?)E([-\d.]+)")
    extrude = re.compile(r"^G[123] [^;]*E([-\d.]+)")
    with path.open(encoding="utf-8", errors="replace") as gcode:
        for line in gcode:
            if line.startswith("; FEATURE: "):
                feature = line[len("; FEATURE: ") :].strip()
                continue
            if line.startswith("; Z_HEIGHT: "):
                z = float(line.split(":")[1])
                continue
            if line.startswith(";"):
                for key, pattern in HEADER.items():
                    match: re.Match[str] | None = re.search(pattern, line)
                    if key not in header and match:
                        header[key] = match.group(1).strip()
                continue
            found: re.Match[str] | None = extrude.match(line)
            if not found or not feature:
                continue
            fed: float = float(found.group(1))
            if fed <= 0:
                continue
            features[feature] = features.get(feature, 0.0) + fed
            position: re.Match[str] | None = move.match(line)
            if feature == "Bridge" and position:
                x, y = float(position.group(1)), float(position.group(2))
                box, total = bridges.get(z, ([x, y, x, y], 0.0))
                bridges[z] = ([min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y)], total + fed)
    return header, features, [(level, box, total) for level, (box, total) in sorted(bridges.items())]


def run_slice(name: str, project: Path, folder: Path, skip: tuple[str, ...] = (), judged: bool = True) -> Slice:
    """Slice the project's plate with Studio's command line in its own scratch folder.

    Args:
        name: Which slice this is.
        project: The project to slice.
        folder: An empty scratch folder for Studio's output.
        skip: Identify ids of parts to leave off the plate.
        judged: Whether support material in this slice fails the check.

    Returns:
        What the slice produced.

    Raises:
        RuntimeError: Studio wrote no result or no G-code.

    """
    command: list[str] = [str(STUDIO), "--datadir", str(folder / "config"), "--debug", "2"]
    if skip:
        command += ["--skip-objects", ",".join(skip)]
    command += ["--slice", "0", "--outputdir", str(folder), "--export-3mf", "sliced.3mf", str(project)]
    # Studio runs locally with a fixed executable and argument list, from the scratch folder.
    done: subprocess.CompletedProcess[bytes] = subprocess.run(  # nosec B603
        command, cwd=folder, check=False, capture_output=True
    )
    log: str = (done.stdout + done.stderr).decode("utf-8", errors="replace")
    # Each log line starts with a time stamp and a thread id in brackets, then the level.
    log_errors: tuple[str, ...] = tuple(
        re.sub(r"^\[[^]]*\] \[[^]]*\] ", "", line).strip() for line in log.splitlines() if "[error]" in line
    )
    result_file: Path = folder / "result.json"
    if not result_file.is_file():
        raise RuntimeError(f"{name}: Bambu Studio wrote no result.json")
    result: dict[str, object] = json.loads(result_file.read_text(encoding="utf-8"))
    plates: object = result.get("sliced_plates")
    plate: dict[str, object] = plates[0] if isinstance(plates, list) and plates else {}
    gcode: Path = folder / "plate_1.gcode"
    if not gcode.is_file():
        raise RuntimeError(f"{name}: Bambu Studio wrote no G-code: {result.get('error_string')}")
    header, features, bridges = read_gcode(gcode)
    objects: object = plate.get("objects", [])
    names: tuple[str, ...] = (
        tuple(str(obj.get("name", "")) for obj in objects if isinstance(obj, dict)) if isinstance(objects, list) else ()
    )
    return Slice(
        name=name,
        return_code=int(str(result.get("return_code", -1))),
        error=str(result.get("error_string", "")),
        warning=str(plate.get("warning_message", "")),
        objects=names,
        grams=float(header.get("weight_g", "nan")),
        metres=float(header.get("length_mm", "nan")) / 1000,
        model_time=header.get("model_time", "?"),
        total_time=header.get("total_time", "?"),
        features=features,
        bridges=tuple((z, (box[0], box[1], box[2], box[3]), total) for z, box, total in bridges),
        log_errors=log_errors,
        judged=judged,
    )


def slice_all(project: Path, scratch: Path) -> list[Slice]:
    """Run every slice of the project.

    Args:
        project: The shipped project.
        scratch: An empty scratch folder.

    Returns:
        The slices, the shipped project first.

    """
    shipped: Path = scratch / "shipped.3mf"
    shutil.copyfile(project, shipped)
    parts: dict[str, str] = instances(project)
    runs: list[tuple[str, Path, tuple[str, ...], bool]] = [("as shipped, supports off", shipped, (), True)]
    for index, supports in enumerate(SUPPORTS_ON):
        variant: Path = scratch / f"supports-{index}.3mf"
        project_variant(project, variant, supports.changes)
        runs.append((supports.name, variant, (), supports.judged))
    for part in parts:
        others: tuple[str, ...] = tuple(other for name, other in parts.items() if name != part)
        runs.append((f"{part} alone", shipped, others, True))
    slices: list[Slice] = []
    for index, (name, path, skip, judged) in enumerate(runs):
        folder: Path = scratch / f"slice-{index}"
        folder.mkdir()
        slices.append(run_slice(name, path, folder, skip, judged))
    return slices


def report(slices: list[Slice]) -> list[str]:
    """Write the slices' figures as lines of text.

    Args:
        slices: What the slices produced.

    Returns:
        The lines.

    """
    lines: list[str] = []
    for done in slices:
        warning: str = done.warning or "none"
        lines.append(
            f"{done.name}: return code {done.return_code} ({done.error}), warning: {warning}; "
            f"{done.grams:.2f} g, {done.metres:.2f} m, model {done.model_time}, total {done.total_time}"
        )
        fed: str = ", ".join(f"{label} {length:.1f}" for label, length in sorted(done.features.items()))
        lines.append(f"  filament per feature, mm: {fed}")
        lines.append(f"  support: {done.support:.1f} mm of filament{'' if done.judged else ' (not judged)'}")
        for error in done.log_errors:
            lines.append(f"  log: {error}")
        for z, box, total in done.bridges:
            lines.append(
                f"  bridge at z {z:.2f}: x {box[0]:.2f}-{box[2]:.2f}, y {box[1]:.2f}-{box[3]:.2f}, "
                f"{total:.1f} mm of filament"
            )
    return lines


def main(argv: list[str] | None = None) -> int:
    """Slice, print the report and judge it.

    Args:
        argv: Command-line arguments; the process's own when None.

    Returns:
        0 when every slice succeeded without a warning and no slice with supports on made any support, else 1.

    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--project", type=Path, default=PROJECT, help="the 3MF project to slice")
    parser.add_argument("--keep", type=Path, help="copy Studio's output folders here instead of deleting them")
    args: argparse.Namespace = parser.parse_args(argv)
    with TemporaryDirectory() as temp:
        slices: list[Slice] = slice_all(args.project.resolve(), Path(temp))
        if args.keep:
            shutil.copytree(temp, args.keep, dirs_exist_ok=True)
    print("\n".join(report(slices)))
    failed: list[str] = [done.name for done in slices if done.return_code != 0 or done.warning]
    supported: list[str] = [done.name for done in slices if done.judged and done.support > 0]
    for name in failed:
        print(f"FAILED or warned: {name}")
    for name in supported:
        print(f"Generated support: {name}")
    return 1 if failed or supported else 0


if __name__ == "__main__":
    sys.exit(main())
