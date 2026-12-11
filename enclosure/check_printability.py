"""Check from their meshes that the case's two printed parts print on a Bambu Lab H2C without supports.

The check reads the committed STLs and places each part as the Bambu Studio project places it on the plate: the base
floor down and the lid outer face down. For each part it reports:

- its size and its place on the plate against the H2C's build volume;
- every surface that faces down and is not on the bed, grouped, with its angle from the horizontal and the span it
  bridges, or how far it reaches out with nothing under it;
- every point that hangs in the air: a lowest point of the part above the bed, alone or along a level edge or face,
  with nothing but downward-facing or upright faces round it and nothing lower beside it, such as the tip of a body
  floating over the plate or the bottom edge of a ridge hanging from a roof, which no slope angle shows;
- the thinnest wall and the smallest gap, measured straight across the part from the middle of every triangle.

It exits with status 1 when a part does not fit, needs supports (a surface facing down that leans more than 45
degrees from the vertical and is not a bridge of at most `BRIDGE_LIMIT`, or a point that hangs in the air), or has a
wall or a gap that the 0.4 mm nozzle cannot make. Nothing here replaces a test print: it reads geometry only.

Run with any Python 3.14 and the standard library only, from the repository root:

    python enclosure/check_printability.py [--project PROJECT.3mf] [PART.stl ...]

"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import xml.etree.ElementTree as ET  # nosec B405
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple, TypeAlias
from zipfile import ZipFile

OUTPUT: Path = Path(__file__).resolve().parent / "output" / "case"
PROJECT: Path = OUTPUT / "ac_control_case.3mf"
PARTS: tuple[Path, ...] = (OUTPUT / "case_base.stl", OUTPUT / "case_lid.stl")
# Bambu Studio 02.09.02.62's own H2C preset, read on macOS from
# BambuStudio.app/Contents/Resources/profiles/BBL/machine/"Bambu Lab H2C 0.4 nozzle.json" and the
# "fdm_bbl_3dp_002_common.json" it inherits: printable_area 0-330 x 0-320 mm and printable_height 325 mm, but the two
# nozzles reach less (extruder_printable_area 0-325 x 0-320 mm and 25-330 x 0-320 mm, extruder_printable_height 320
# and 325 mm). A part must lie where both nozzles reach, so that either may print it.
STUDIO_PROFILES: Path = Path("/Applications/BambuStudio.app/Contents/Resources/profiles/BBL")
H2C_MACHINE: str = "Bambu Lab H2C 0.4 nozzle"
BED_X: tuple[float, float] = (25.0, 325.0)
BED_Y: tuple[float, float] = (0.0, 320.0)
BUILD_HEIGHT: float = 320.0
# A slicer prints a surface down to 45 degrees from the horizontal without supports. A face drawn at exactly 45 degrees
# can come out of the STL's single-precision corners a few millionths of a degree flatter, hence the tolerance.
SELF_SUPPORTING: float = 45.0
ANGLE_TOLERANCE: float = 0.01
# The longest bridge accepted: "no bridges longer than a few millimetres" (round 3 specification, section 2.2).
BRIDGE_LIMIT: float = 5.0
# How far a surface flatter than 45 degrees may reach out past the wall under it: half of a 0.42 mm line.
REACH_LIMIT: float = 0.2
# The 0.4 mm nozzle lays lines 0.42 mm wide (the H2C process preset's line_width): it cannot make a wall thinner than
# one line, and a gap narrower than one line closes up.
MIN_WALL: float = 0.42
MIN_GAP: float = 0.42
# Surfaces closer than this to vertical count as walls, not as surfaces facing down: 0.5 degrees.
NEAR_VERTICAL: float = math.sin(math.radians(0.5))
# Blender's booleans leave a few needle-thin triangles along edges where two cutters' faces meet. A triangle or a group
# of triangles facing down with less area than this, in square mm, is far below anything a 0.4 mm nozzle lays down: it
# is listed as a sliver and never fails the check. Slivers are also left out of the wall and gap measurements.
SLIVER_AREA: float = 1e-3
# A wall or a gap is measured between two faces that face away from or towards each other, within 30 degrees. A ray
# that first meets a face at a steeper angle has run into a corner, which is not a wall or a gap.
FACING: float = math.cos(math.radians(30.0))
# Two positions closer than this are the same, in mm.
EPS: float = 1e-4
# Walls and gaps are measured up to this far; anything wider is reported as wider.
RAY_REACH: float = 25.0
GRID: float = 2.0
CORE_3MF: str = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"

Vector: TypeAlias = tuple[float, float, float]
Triangle: TypeAlias = tuple[Vector, Vector, Vector]
Point: TypeAlias = tuple[float, float]
Edge: TypeAlias = tuple[Vector, Vector]


class Overhang(NamedTuple):
    """One connected group of triangles that face down and are not on the bed.

    Attributes:
        triangles: How many triangles the group has.
        area: Its area in square mm.
        low: Lowest Z of the group.
        high: Highest Z of the group.
        flattest: Smallest angle from the horizontal of its triangles, in degrees (0 is a flat ceiling).
        steepest: Largest angle from the horizontal of its triangles, in degrees.
        centre: Plan position of its middle, X and Y.
        size: Plan size of its bounding box, X and Y.
        bridge: Longest span across the group between two supported edges, in mm, or 0.0 when it has none.
        reach: Farthest a point of the group lies from a supported edge when no bridge crosses it, in mm.
        sliver: Whether the group has less area than `SLIVER_AREA`, so that nothing is printed there.
        needs_support: Whether a slicer would need support material under it.

    """

    triangles: int
    area: float
    low: float
    high: float
    flattest: float
    steepest: float
    centre: Point
    size: Point
    bridge: float
    reach: float
    sliver: bool
    needs_support: bool


class Thickness(NamedTuple):
    """The narrowest distance across solid material or across air, and where it was measured.

    Attributes:
        distance: Distance in mm, or `math.inf` when nothing lies within `RAY_REACH`.
        where: Middle of the triangle it was measured from.
        smallest: The five smallest different distances, rounded to 0.01 mm, each with one place it occurs.

    """

    distance: float
    where: Vector
    smallest: tuple[tuple[float, Vector], ...]


class PartReport(NamedTuple):
    """Everything the check found for one part on the plate.

    Attributes:
        name: The STL's file name.
        triangles: Triangle count.
        closed: Whether every edge is shared by exactly two triangles.
        low: Lowest corner of the part on the plate.
        high: Highest corner of the part on the plate.
        bed_area: Area of the part's faces lying on the bed, in square mm.
        fits: Whether the part lies inside the volume both H2C nozzles reach.
        overhangs: Every group of downward-facing triangles off the bed.
        hanging: One corner of each group of points that hang in the air (see `find_hanging_points`).
        wall: The thinnest wall.
        gap: The smallest gap.

    """

    name: str
    triangles: int
    closed: bool
    low: Vector
    high: Vector
    bed_area: float
    fits: bool
    overhangs: tuple[Overhang, ...]
    hanging: tuple[Vector, ...]
    wall: Thickness
    gap: Thickness

    @property
    def passed(self) -> bool:
        """Tell whether the part prints as it lies: it fits, needs no support and has no wall or gap too thin.

        Returns:
            True when every check passed.

        """
        return (
            self.fits
            and self.closed
            and not any(overhang.needs_support for overhang in self.overhangs)
            and not self.hanging
            and self.wall.distance >= MIN_WALL
            and self.gap.distance >= MIN_GAP
        )


def read_stl(path: Path) -> list[Triangle]:
    """Read every triangle of a binary STL.

    Args:
        path: STL file.

    Returns:
        The triangles, each as its three corners in file order.

    Raises:
        ValueError: The file is not a binary STL.

    """
    data: bytes = path.read_bytes()
    count: int = int.from_bytes(data[80:84], "little") if len(data) >= 84 else -1
    if len(data) != 84 + 50 * count:
        raise ValueError(f"{path} is not a binary STL.")
    triangles: list[Triangle] = []
    # Each record is the stored normal, the three corners and a two-byte attribute; the normal is worked out again.
    for record in struct.iter_unpack("<12fH", data[84:]):
        values: tuple[float, ...] = record[3:12]
        triangles.append(
            ((values[0], values[1], values[2]), (values[3], values[4], values[5]), (values[6], values[7], values[8]))
        )
    return triangles


def _sub(a: Vector, b: Vector) -> Vector:
    """Subtract two vectors.

    Args:
        a: First vector.
        b: Second vector.

    Returns:
        a - b.

    """
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _cross(a: Vector, b: Vector) -> Vector:
    """Take the cross product of two vectors.

    Args:
        a: First vector.
        b: Second vector.

    Returns:
        a x b.

    """
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def _dot(a: Vector, b: Vector) -> float:
    """Take the dot product of two vectors.

    Args:
        a: First vector.
        b: Second vector.

    Returns:
        a . b.

    """
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def area(triangle: Triangle) -> float:
    """Measure a triangle's area.

    Args:
        triangle: Its three corners.

    Returns:
        The area in square mm.

    """
    return math.hypot(*_cross(_sub(triangle[1], triangle[0]), _sub(triangle[2], triangle[0]))) / 2


def unit_normal(triangle: Triangle) -> Vector:
    """Work out a triangle's outward unit normal from the order of its corners.

    Args:
        triangle: Corners wound counterclockwise seen from outside.

    Returns:
        The unit normal, or the zero vector for a triangle with no area.

    """
    normal: Vector = _cross(_sub(triangle[1], triangle[0]), _sub(triangle[2], triangle[0]))
    length: float = math.hypot(*normal)
    return (0.0, 0.0, 0.0) if length == 0 else (normal[0] / length, normal[1] / length, normal[2] / length)


def centroid(triangle: Triangle) -> Vector:
    """Find the middle of a triangle.

    Args:
        triangle: Its three corners.

    Returns:
        The average of the corners.

    """
    a, b, c = triangle
    return (a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3, (a[2] + b[2] + c[2]) / 3


def read_placements(project: Path) -> dict[str, list[float]]:
    """Read where a Bambu Studio project puts each part on its plate.

    Args:
        project: The 3MF project.

    Returns:
        Each part's STL name to its placement: a 3 x 3 rotation row by row, then the translation, as the project
        writes it.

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
    placements: dict[str, list[float]] = {}
    for item in model.iter(f"{CORE_3MF}item"):
        placements[names[item.get("objectid", "")]] = [float(value) for value in item.get("transform", "").split()]
    return placements


def place(triangles: list[Triangle], placement: Sequence[float]) -> list[Triangle]:
    """Move a part's triangles to where a 3MF placement puts them.

    A 3MF transform is written column by column: the first nine numbers are the rotation and the last three the
    translation, and a point (x, y, z) goes to (x, y, z, 1) times the 4 x 3 matrix.

    Args:
        triangles: The part as its STL has it.
        placement: Twelve numbers from the project's build item.

    Returns:
        The part on the plate.

    """
    m: Sequence[float] = placement

    def moved(v: Vector) -> Vector:
        """Place one corner.

        Args:
            v: Corner in the STL.

        Returns:
            Corner on the plate.

        """
        return (
            v[0] * m[0] + v[1] * m[3] + v[2] * m[6] + m[9],
            v[0] * m[1] + v[1] * m[4] + v[2] * m[7] + m[10],
            v[0] * m[2] + v[1] * m[5] + v[2] * m[8] + m[11],
        )

    return [(moved(a), moved(b), moved(c)) for a, b, c in triangles]


def bounds(triangles: list[Triangle]) -> tuple[Vector, Vector]:
    """Find the bounding box of a mesh.

    Args:
        triangles: The mesh.

    Returns:
        The lowest and the highest corner.

    """
    corners: list[Vector] = [corner for triangle in triangles for corner in triangle]
    low: Vector = (min(c[0] for c in corners), min(c[1] for c in corners), min(c[2] for c in corners))
    high: Vector = (max(c[0] for c in corners), max(c[1] for c in corners), max(c[2] for c in corners))
    return low, high


def _edges(triangle: Triangle) -> list[Edge]:
    """List a triangle's three edges, each with its corners in a fixed order so shared edges compare equal.

    Args:
        triangle: The triangle.

    Returns:
        Its edges.

    """
    a, b, c = triangle
    return [(min(p, q), max(p, q)) for p, q in ((a, b), (b, c), (c, a))]


def edge_map(triangles: list[Triangle]) -> dict[Edge, list[int]]:
    """Map every edge of a mesh to the triangles that use it.

    Args:
        triangles: The mesh.

    Returns:
        Each edge to the indices of its triangles.

    """
    users: dict[Edge, list[int]] = {}
    for index, triangle in enumerate(triangles):
        for edge in _edges(triangle):
            users.setdefault(edge, []).append(index)
    return users


def _angle_from_horizontal(normal: Vector) -> float:
    """Give a downward-facing surface's angle from the horizontal.

    Args:
        normal: Its outward unit normal, pointing down.

    Returns:
        Degrees: 0 for a flat ceiling, 90 for a wall.

    """
    return math.degrees(math.acos(min(1.0, -normal[2])))


def too_flat(angle: float) -> bool:
    """Tell whether a surface facing down is too flat to print without support, unless it is bridged.

    Args:
        angle: The surface's angle from the horizontal, in degrees.

    Returns:
        True when it is flatter than 45 degrees from the horizontal, that is, steeper than 45 degrees from the vertical.

    """
    return angle < SELF_SUPPORTING - ANGLE_TOLERANCE


def _ray_hits_segment(origin: Point, direction: Point, start: Point, end: Point) -> float | None:
    """Intersect a line through a point with a segment, in plan.

    Args:
        origin: The point.
        direction: Unit direction of the line.
        start: One end of the segment.
        end: The other end.

    Returns:
        The signed distance along the line to the crossing, or None when the line misses the segment.

    """
    sx, sy = end[0] - start[0], end[1] - start[1]
    denominator: float = direction[0] * sy - direction[1] * sx
    if abs(denominator) < 1e-12:
        return None
    qx, qy = start[0] - origin[0], start[1] - origin[1]
    along: float = (qx * sy - qy * sx) / denominator
    fraction: float = (qx * direction[1] - qy * direction[0]) / denominator
    return along if -1e-9 <= fraction <= 1 + 1e-9 else None


def _segment_distance(point: Point, start: Point, end: Point) -> float:
    """Measure the plan distance from a point to a segment.

    Args:
        point: The point.
        start: One end of the segment.
        end: The other end.

    Returns:
        The distance in mm.

    """
    sx, sy = end[0] - start[0], end[1] - start[1]
    length: float = sx * sx + sy * sy
    t: float = (
        0.0 if length == 0 else max(0.0, min(1.0, ((point[0] - start[0]) * sx + (point[1] - start[1]) * sy) / length))
    )
    return math.hypot(point[0] - start[0] - t * sx, point[1] - start[1] - t * sy)


def _samples(triangle: Triangle, steps: int = 6) -> list[Point]:
    """Spread points over the inside of a triangle, in plan.

    Args:
        triangle: The triangle.
        steps: Subdivisions along each side.

    Returns:
        The middles of the triangle's upright sub-triangles.

    """
    (ax, ay, _), (bx, by, _), (cx, cy, _) = triangle
    points: list[Point] = []
    for i in range(steps):
        for j in range(steps - i):
            u, v = (i + 1 / 3) / steps, (j + 1 / 3) / steps
            w: float = 1 - u - v
            points.append((u * ax + v * bx + w * cx, u * ay + v * by + w * cy))
    return points


def _span(points: list[Point], boundary: list[tuple[Point, Point, bool]], directions: int = 36) -> tuple[float, float]:
    """Work out the longest bridge across a flat region and how far it reaches out with nothing under it.

    For every sample point the shortest line through it that ends on a supported edge at both ends is a bridge the
    slicer can lay there; the region's bridge is the longest of these. A point that no such line crosses hangs from
    one side only, and its distance to the nearest supported edge is how far it reaches out.

    Args:
        points: Sample points inside the region, in plan.
        boundary: The region's outline in plan, each edge with whether material stands under it.
        directions: How many directions to try, spread over half a turn.

    Returns:
        The longest bridge and the farthest reach, in mm.

    """
    supported: list[tuple[Point, Point]] = [(start, end) for start, end, held in boundary if held]
    longest_bridge: float = 0.0
    farthest_reach: float = 0.0
    for point in points:
        shortest: float = math.inf
        for k in range(directions):
            angle: float = math.pi * k / directions
            direction: Point = (math.cos(angle), math.sin(angle))
            ahead: tuple[float, bool] = (math.inf, False)
            behind: tuple[float, bool] = (math.inf, False)
            for start, end, held in boundary:
                along: float | None = _ray_hits_segment(point, direction, start, end)
                if along is None:
                    continue
                if 0 < along < ahead[0]:
                    ahead = (along, held)
                elif 0 > along and -along < behind[0]:
                    behind = (-along, held)
            if ahead[1] and behind[1]:
                shortest = min(shortest, ahead[0] + behind[0])
        if shortest < math.inf:
            longest_bridge = max(longest_bridge, shortest)
        else:
            reach: float = min((_segment_distance(point, s, e) for s, e in supported), default=math.inf)
            farthest_reach = max(farthest_reach, reach)
    return longest_bridge, farthest_reach


def find_overhangs(triangles: list[Triangle], bed: float) -> list[Overhang]:
    """Group the triangles that face down and are not on the bed, and judge whether each group needs support.

    An edge of a group is supported when the part's triangle on the other side of it runs down from it, so that
    material stands under the edge, or when the edge lies on the bed.

    Args:
        triangles: The part on the plate.
        bed: Height of the bed.

    Returns:
        The groups, lowest first.

    """
    normals: list[Vector] = [unit_normal(triangle) for triangle in triangles]
    users: dict[Edge, list[int]] = edge_map(triangles)
    down: set[int] = {
        index
        for index, (triangle, normal) in enumerate(zip(triangles, normals, strict=True))
        if normal[2] < -NEAR_VERTICAL and not all(abs(corner[2] - bed) <= EPS for corner in triangle)
    }
    groups: list[list[int]] = []
    seen: set[int] = set()
    for first in sorted(down):
        if first in seen:
            continue
        group: list[int] = [first]
        seen.add(first)
        todo: list[int] = [first]
        while todo:
            current: int = todo.pop()
            for edge in _edges(triangles[current]):
                for other in users[edge]:
                    # Neighbours join a group while their normals stay within 30 degrees, so a curved surface stays
                    # one group and a ceiling next to a sloping face does not.
                    if other in down and other not in seen and _dot(normals[current], normals[other]) > 0.866:
                        seen.add(other)
                        group.append(other)
                        todo.append(other)
        groups.append(group)

    overhangs: list[Overhang] = []
    for group in groups:
        members: set[int] = set(group)
        boundary: list[tuple[Point, Point, bool]] = []
        for index in group:
            for edge in _edges(triangles[index]):
                others: list[int] = [other for other in users[edge] if other != index]
                if any(other in members for other in others):
                    continue
                low_end: float = min(edge[0][2], edge[1][2])
                held: bool = abs(edge[0][2] - bed) <= EPS and abs(edge[1][2] - bed) <= EPS
                for other in others:
                    far: Vector = next(c for c in triangles[other] if c not in edge)
                    held = held or far[2] < low_end - EPS
                boundary.append((edge[0][:2], edge[1][:2], held))
        # The group's extent and angles come from its real triangles; slivers along its edges only join it up.
        real: list[int] = [index for index in group if area(triangles[index]) >= SLIVER_AREA] or group
        angles: list[float] = [_angle_from_horizontal(normals[index]) for index in real]
        corners: list[Vector] = [corner for index in real for corner in triangles[index]]
        xs, ys, zs = ([corner[axis] for corner in corners] for axis in range(3))
        total: float = sum(area(triangles[index]) for index in group)
        sliver: bool = total < SLIVER_AREA
        bridge, reach = 0.0, 0.0
        if too_flat(min(angles)):
            flat: list[Point] = [
                point
                for index in group
                if too_flat(_angle_from_horizontal(normals[index])) and area(triangles[index]) >= SLIVER_AREA
                for point in _samples(triangles[index])
            ]
            bridge, reach = _span(flat, boundary)
        overhangs.append(
            Overhang(
                triangles=len(group),
                area=total,
                low=min(zs),
                high=max(zs),
                flattest=min(angles),
                steepest=max(angles),
                centre=((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2),
                size=(max(xs) - min(xs), max(ys) - min(ys)),
                bridge=bridge,
                reach=reach,
                sliver=sliver,
                needs_support=not sliver and too_flat(min(angles)) and (bridge > BRIDGE_LIMIT or reach > REACH_LIMIT),
            )
        )
    return sorted(overhangs, key=lambda overhang: (overhang.low, overhang.centre))


def find_hanging_points(triangles: list[Triangle], bed: float) -> list[Vector]:
    """Find the points of a part that hang in the air: printed from below, each would start in mid-air.

    Corners at the same height that share an edge are taken together, so a level edge or a level face counts as one.
    Such a group hangs when it lies above the bed, no corner next to it is lower, and every triangle touching it faces
    down or stands upright. A slope or ceiling that meets a wall running down to the bed has lower corners beside it
    and so never hangs; the tip of a body floating over the plate, or the bottom edge of a ridge hanging from a roof,
    does, whatever its slopes' angle.

    Args:
        triangles: The part on the plate.
        bed: Height of the bed.

    Returns:
        The lowest corner of each hanging group, lowest first.

    """
    normals: list[Vector] = [unit_normal(triangle) for triangle in triangles]
    neighbours: dict[Vector, set[Vector]] = {}
    touching: dict[Vector, list[int]] = {}
    for index, triangle in enumerate(triangles):
        for corner in triangle:
            touching.setdefault(corner, []).append(index)
        for start, end in _edges(triangle):
            neighbours.setdefault(start, set()).add(end)
            neighbours.setdefault(end, set()).add(start)
    hanging: list[Vector] = []
    seen: set[Vector] = set()
    for first in sorted(neighbours):
        if first in seen or first[2] <= bed + EPS:
            continue
        group: list[Vector] = [first]
        seen.add(first)
        todo: list[Vector] = [first]
        while todo:
            current: Vector = todo.pop()
            for other in neighbours[current]:
                if other not in seen and abs(other[2] - current[2]) <= EPS:
                    seen.add(other)
                    group.append(other)
                    todo.append(other)
        lower_beside: bool = any(other[2] < corner[2] - EPS for corner in group for other in neighbours[corner])
        only_down_or_upright: bool = all(normals[index][2] <= NEAR_VERTICAL for c in group for index in touching[c])
        if not lower_beside and only_down_or_upright:
            hanging.append(min(group))
    return sorted(hanging, key=lambda corner: corner[2])


class _Grid:
    """Triangles filed by the cubes of a regular grid that their bounding boxes touch, to find ray hits quickly."""

    def __init__(self, triangles: list[Triangle]) -> None:
        """File every triangle.

        Args:
            triangles: The mesh.

        """
        self.triangles: list[Triangle] = triangles
        self.cells: dict[tuple[int, int, int], list[int]] = {}
        for index, triangle in enumerate(triangles):
            # A sliver lies along the edge of real triangles, which a ray meets anyway.
            if area(triangle) < SLIVER_AREA:
                continue
            low, high = bounds([triangle])
            for i in range(self._cell(low[0]), self._cell(high[0]) + 1):
                for j in range(self._cell(low[1]), self._cell(high[1]) + 1):
                    for k in range(self._cell(low[2]), self._cell(high[2]) + 1):
                        self.cells.setdefault((i, j, k), []).append(index)

    @staticmethod
    def _cell(value: float) -> int:
        """Give the grid index of a coordinate.

        Args:
            value: Coordinate in mm.

        Returns:
            The index.

        """
        return math.floor(value / GRID)

    def nearest_hit(self, origin: Vector, direction: Vector, skip: int) -> tuple[float, int]:
        """Find how far a ray travels before it meets a triangle of the mesh.

        Args:
            origin: Start of the ray.
            direction: Unit direction.
            skip: The triangle the ray starts from.

        Returns:
            Distance to the first triangle hit and that triangle's index, or `math.inf` and -1 when none lies within
            `RAY_REACH`.

        """
        candidates: set[int] = set()
        steps: int = math.ceil(RAY_REACH / GRID)
        for step in range(steps):
            start: Vector = _along(origin, direction, step * GRID)
            end: Vector = _along(origin, direction, (step + 1) * GRID)
            for i in range(self._cell(min(start[0], end[0])), self._cell(max(start[0], end[0])) + 1):
                for j in range(self._cell(min(start[1], end[1])), self._cell(max(start[1], end[1])) + 1):
                    for k in range(self._cell(min(start[2], end[2])), self._cell(max(start[2], end[2])) + 1):
                        candidates.update(self.cells.get((i, j, k), ()))
        nearest: tuple[float, int] = (math.inf, -1)
        for index in candidates - {skip}:
            distance: float | None = _ray_triangle(origin, direction, self.triangles[index])
            if distance is not None and 1e-6 < distance < nearest[0]:
                nearest = (distance, index)
        return nearest if nearest[0] <= RAY_REACH else (math.inf, -1)


def _along(origin: Vector, direction: Vector, distance: float) -> Vector:
    """Find the point a distance along a ray.

    Args:
        origin: Start of the ray.
        direction: Unit direction.
        distance: How far along it.

    Returns:
        The point.

    """
    return (
        origin[0] + direction[0] * distance,
        origin[1] + direction[1] * distance,
        origin[2] + direction[2] * distance,
    )


def _ray_triangle(origin: Vector, direction: Vector, triangle: Triangle) -> float | None:
    """Intersect a ray with a triangle (Moller and Trumbore's method).

    Args:
        origin: Start of the ray.
        direction: Unit direction.
        triangle: The triangle.

    Returns:
        Distance along the ray to the hit, or None when the ray misses or runs parallel to the triangle.

    """
    a, b, c = triangle
    edge1: Vector = _sub(b, a)
    edge2: Vector = _sub(c, a)
    p: Vector = _cross(direction, edge2)
    det: float = _dot(edge1, p)
    if abs(det) < 1e-12:
        return None
    inverse: float = 1 / det
    t_vec: Vector = _sub(origin, a)
    u: float = _dot(t_vec, p) * inverse
    if u < -1e-9 or u > 1 + 1e-9:
        return None
    q: Vector = _cross(t_vec, edge1)
    v: float = _dot(direction, q) * inverse
    if v < -1e-9 or u + v > 1 + 1e-9:
        return None
    return _dot(edge2, q) * inverse


def measure_across(triangles: list[Triangle], inward: bool) -> Thickness:
    """Measure the part straight across from the middle of every triangle: into the material or into the air.

    A measurement counts only when the face the ray meets first faces the starting face, within 30 degrees: walls
    between two faces that face away from each other, gaps between two faces that face each other. A ray that meets a
    face at a steeper angle has run into a corner, such as where a round boss joins a wall, where any distance can
    be read near the corner's line.

    Args:
        triangles: The part.
        inward: True to measure walls (against the normal), False to measure gaps (along it).

    Returns:
        The smallest distance found.

    """
    grid: _Grid = _Grid(triangles)
    found: list[tuple[float, Vector]] = []
    for index, triangle in enumerate(triangles):
        if area(triangle) < SLIVER_AREA:
            continue
        normal: Vector = unit_normal(triangle)
        direction: Vector = (-normal[0], -normal[1], -normal[2]) if inward else normal
        middle: Vector = centroid(triangle)
        distance, hit = grid.nearest_hit(middle, direction, index)
        if distance < math.inf and _dot(normal, unit_normal(triangles[hit])) <= -FACING:
            found.append((distance, middle))
    found.sort()
    smallest: list[tuple[float, Vector]] = []
    for distance, where in found:
        if all(round(distance, 2) != value for value, _ in smallest):
            smallest.append((round(distance, 2), where))
        if len(smallest) == 5:
            break
    if not found:
        return Thickness(math.inf, (0.0, 0.0, 0.0), ())
    return Thickness(found[0][0], found[0][1], tuple(smallest))


def check_part(name: str, triangles: list[Triangle]) -> PartReport:
    """Run every check on one part as it lies on the plate.

    Args:
        name: The part's file name, for the report.
        triangles: The part on the plate.

    Returns:
        What the check found.

    """
    low, high = bounds(triangles)
    users: dict[Edge, list[int]] = edge_map(triangles)
    bed_area: float = sum(
        area(triangle)
        for triangle in triangles
        if all(abs(corner[2] - low[2]) <= EPS for corner in triangle) and unit_normal(triangle)[2] < 0
    )
    fits: bool = (
        abs(low[2]) <= EPS
        and BED_X[0] <= low[0]
        and high[0] <= BED_X[1]
        and BED_Y[0] <= low[1]
        and high[1] <= BED_Y[1]
        and high[2] <= BUILD_HEIGHT
    )
    return PartReport(
        name=name,
        triangles=len(triangles),
        closed=all(len(owners) == 2 for owners in users.values()),
        low=low,
        high=high,
        bed_area=bed_area,
        fits=fits,
        overhangs=tuple(find_overhangs(triangles, low[2])),
        hanging=tuple(find_hanging_points(triangles, low[2])),
        wall=measure_across(triangles, inward=True),
        gap=measure_across(triangles, inward=False),
    )


def read_preset_volume(profiles: Path = STUDIO_PROFILES, machine: str = H2C_MACHINE) -> dict[str, object]:
    """Read the build volume from an installed Bambu Studio's machine preset, following what it inherits.

    Args:
        profiles: Bambu Studio's `profiles/BBL` folder.
        machine: Name of the machine preset.

    Returns:
        The preset's `printable_area`, `printable_height`, `extruder_printable_area` and `extruder_printable_height`.

    """
    settings: dict[str, object] = {}
    name: str | None = machine
    chain: list[dict[str, object]] = []
    while name:
        preset: dict[str, object] = json.loads((profiles / "machine" / f"{name}.json").read_text(encoding="utf-8"))
        chain.append(preset)
        parent: object = preset.get("inherits")
        name = parent if isinstance(parent, str) else None
    for preset in reversed(chain):
        settings.update(preset)
    keys: tuple[str, ...] = (
        "printable_area",
        "printable_height",
        "extruder_printable_area",
        "extruder_printable_height",
    )
    return {key: settings[key] for key in keys}


def _format_report(report: PartReport) -> list[str]:
    """Write one part's findings as lines of text.

    Args:
        report: What the check found.

    Returns:
        The lines.

    """
    size: Vector = _sub(report.high, report.low)
    lines: list[str] = [
        f"{report.name}: {report.triangles} triangles, {'closed' if report.closed else 'NOT CLOSED'}",
        f"  size {size[0]:.2f} x {size[1]:.2f} x {size[2]:.2f} mm, on the plate from "
        f"({report.low[0]:.2f}, {report.low[1]:.2f}) to ({report.high[0]:.2f}, {report.high[1]:.2f}), "
        f"{report.bed_area:.1f} mm2 on the bed: {'fits' if report.fits else 'DOES NOT FIT'} the H2C's "
        f"{BED_X[0]:g}-{BED_X[1]:g} x {BED_Y[0]:g}-{BED_Y[1]:g} x {BUILD_HEIGHT:g} mm",
        f"  surfaces facing down off the bed: {len(report.overhangs)}",
    ]
    for overhang in report.overhangs:
        verdict: str = "NEEDS SUPPORT" if overhang.needs_support else "prints without support"
        if overhang.sliver:
            shape: str = f"sliver left by a boolean, under {SLIVER_AREA:g} mm2"
        elif not too_flat(overhang.flattest):
            shape = "self-supporting slope"
        elif overhang.reach == 0:
            shape = f"bridge of {overhang.bridge:.2f} mm" if overhang.bridge > 0 else "held all round"
        elif overhang.bridge == 0:
            shape = f"reaches out {overhang.reach:.2f} mm with nothing under it"
        else:
            shape = (
                f"bridge of {overhang.bridge:.2f} mm; elsewhere reaches out {overhang.reach:.2f} mm with nothing "
                "under it"
            )
        lines.append(
            f"    z {overhang.low:.2f}-{overhang.high:.2f} at ({overhang.centre[0]:.2f}, {overhang.centre[1]:.2f}), "
            f"{overhang.size[0]:.2f} x {overhang.size[1]:.2f} mm, {overhang.area:.2f} mm2, "
            f"{overhang.flattest:.1f}-{overhang.steepest:.1f} deg from horizontal "
            f"({90 - overhang.steepest:.1f}-{90 - overhang.flattest:.1f} deg from vertical): {shape}: {verdict}"
        )
    lines.append(
        f"  points hanging in the air: {len(report.hanging)}"
        + "".join(f"; ({c[0]:.2f}, {c[1]:.2f}, {c[2]:.2f}): NEEDS SUPPORT" for c in report.hanging)
    )
    for label, found, limit in (("thinnest wall", report.wall, MIN_WALL), ("smallest gap", report.gap, MIN_GAP)):
        where: str = (
            ", ".join(f"{value:.2f} mm at ({w[0]:.2f}, {w[1]:.2f}, {w[2]:.2f})" for value, w in found.smallest)
            or f"none within {RAY_REACH:g} mm"
        )
        verdict = "ok" if found.distance >= limit else "TOO THIN"
        lines.append(f"  {label}: {found.distance:.3f} mm (limit {limit:g} mm, {verdict}); smallest: {where}")
    lines.append(f"  {'PASS' if report.passed else 'FAIL'}")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    """Check the parts and print the report.

    Args:
        argv: Command-line arguments; the process's own when None.

    Returns:
        0 when every part passes, 1 otherwise.

    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("parts", nargs="*", type=Path, help="STL files; the committed base and lid by default")
    parser.add_argument("--project", type=Path, help="3MF project that places the parts; the committed one by default")
    args: argparse.Namespace = parser.parse_args(argv)
    parts: list[Path] = args.parts or list(PARTS)
    project: Path | None = args.project or (PROJECT if not args.parts else None)
    placements: dict[str, list[float]] = read_placements(project) if project else {}

    if STUDIO_PROFILES.is_dir():
        print(f"Bambu Studio's {H2C_MACHINE} preset: {read_preset_volume()}")
    print(f"Checked against both nozzles' reach: X {BED_X}, Y {BED_Y}, height {BUILD_HEIGHT:g} mm")
    reports: list[PartReport] = []
    for path in parts:
        triangles: list[Triangle] = read_stl(path)
        if path.name in placements:
            triangles = place(triangles, placements[path.name])
            print(f"{path.name}: placed as {project.name if project else ''} places it: {placements[path.name]}")
        else:
            # Without a project, the part lies as its STL has it, lowered onto the bed in the middle of the plate.
            low, high = bounds(triangles)
            shift: Vector = (
                (BED_X[0] + BED_X[1]) / 2 - (low[0] + high[0]) / 2,
                (BED_Y[0] + BED_Y[1]) / 2 - (low[1] + high[1]) / 2,
                -low[2],
            )
            triangles = place(triangles, [1, 0, 0, 0, 1, 0, 0, 0, 1, *shift])
        report: PartReport = check_part(path.name, triangles)
        reports.append(report)
        print("\n".join(_format_report(report)))
    passed: bool = all(report.passed for report in reports)
    print("All parts print without supports." if passed else "At least one part FAILS.")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
