"""Local mesh previews for the HoloDesk workbench."""
from dataclasses import dataclass
from pathlib import Path
import struct

import numpy as np


@dataclass
class Part:
    name: str
    faces: np.ndarray
    total: int
    offset: np.ndarray


def _gear(teeth, inner, outer, thickness, center):
    steps = teeth * 4
    a = np.arange(steps) * (2 * np.pi / steps)
    radius = np.tile([inner, outer, outer, inner], teeth)
    outline = np.column_stack((radius * np.cos(a), radius * np.sin(a)))
    ring = np.column_stack((inner * .38 * np.cos(a), inner * .38 * np.sin(a)))

    def layer(points, z):
        return np.column_stack((points, np.full(steps, z)))

    ou, ol = layer(outline, thickness / 2), layer(outline, -thickness / 2)
    iu, il = layer(ring, thickness / 2), layer(ring, -thickness / 2)
    triangles = []
    for first, second in ((ou, iu), (il, ol), (ol, ou), (iu, il)):
        following = np.roll(first, -1, axis=0)
        next_inner = np.roll(second, -1, axis=0)
        triangles.extend((np.stack((first, following, second), axis=1),
                          np.stack((second, following, next_inner), axis=1)))
    return np.concatenate(triangles) + center


def demo_parts():
    groups = [("Drive gear", _gear(20, .66, .83, .24, (0, 0, 0)))]
    for i, angle in enumerate(np.linspace(0, 2 * np.pi, 3, endpoint=False), 1):
        center = (1.21 * np.cos(angle), 1.21 * np.sin(angle), 0)
        groups.append((f"Idler {i}", _gear(13, .40, .53, .24, center)))
    groups.append(("Rear spacer", _gear(24, .63, .68, .12, (0, 0, -.48))))
    return _prepare(groups)


def _prepare(groups):
    groups = [(name, np.asarray(faces, dtype=np.float64)) for name, faces in groups if len(faces)]
    if not groups or len(groups) > 120:
        raise ValueError("The model needs between 1 and 120 nonempty parts.")
    mins = np.array([faces.min(axis=(0, 1)) for _, faces in groups])
    maxes = np.array([faces.max(axis=(0, 1)) for _, faces in groups])
    low, high = mins.min(axis=0), maxes.max(axis=0)
    size = np.max(high - low)
    if not np.isfinite(size) or size <= 0:
        raise ValueError("The model geometry is empty or invalid.")
    center = low + (high - low) / 2
    budget = max(20, 7500 // len(groups))
    parts = []
    for index, (name, faces) in enumerate(groups):
        offset = ((mins[index] - center) / size + (maxes[index] - center) / size) * 1.9
        if np.linalg.norm(offset) < .12:
            offset = np.array([0., 0., .72])
        indices = np.linspace(0, len(faces) - 1, min(len(faces), budget), dtype=int)
        parts.append(Part(name, (faces[indices] - center) * (3.6 / size), len(faces), offset))
    return parts


def _obj(raw):
    vertices, groups, faces = [], [], []
    name = "Mesh"
    for line in raw.decode("utf-8-sig", errors="replace").splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        kind, *values = fields
        if kind == "v":
            vertices.append(tuple(float(value) for value in values[:3]))
        elif kind in ("o", "g"):
            if faces:
                groups.append((name, faces))
                faces = []
            name = " ".join(values)[:80] or "Mesh"
        elif kind == "f" and len(values) >= 3:
            polygon = []
            for value in values:
                index = int(value.split("/")[0])
                if index == 0 or abs(index) > len(vertices):
                    raise ValueError("OBJ has an invalid vertex index.")
                polygon.append(vertices[index - 1 if index > 0 else index])
            faces.extend((polygon[0], a, b) for a, b in zip(polygon[1:], polygon[2:]))
    groups.append((name, faces))
    return groups


def _stl(raw, name):
    if len(raw) >= 84:
        count = struct.unpack_from("<I", raw, 80)[0]
        if len(raw) == 84 + 50 * count:
            record = np.dtype([("normal", "<f4", 3), ("face", "<f4", (3, 3)), ("attr", "<u2")])
            return [(name, np.frombuffer(raw, record, offset=84)["face"])]
    vertices = [tuple(map(float, cols[1:4])) for line in raw.decode("ascii").splitlines()
                if (cols := line.split()) and cols[0].lower() == "vertex"]
    return [(name, np.array(vertices).reshape(-1, 3, 3))]


def load_parts(filename):
    path = Path(filename)
    if path.suffix.lower() not in (".obj", ".stl"):
        raise ValueError("Choose an OBJ or STL model.")
    with path.open("rb") as source:
        raw = source.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("This preview supports mesh files up to 16 MB.")
    return _prepare(_obj(raw) if path.suffix.lower() == ".obj" else _stl(raw, path.stem))

