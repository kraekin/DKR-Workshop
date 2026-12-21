"""Track segment visibility (the PVS rows): read, write, measure and bake. No Qt or OpenGL.

The game keeps one row of bits per segment (LevelModel 0x10, row offset at
segment 0x28; tracks.c:2034 add_segment_to_order). While the camera is in a
segment, only segments whose bit is set in that segment's row are drawn, and
objects in the others are skipped too (tracks.c:1751). The camera's segment
comes from its position: the segment whose box contains it in X/Z, nearest in
height (tracks.c:2079 get_level_segment_index_from_position). Outside every
box, all segments are drawn.

Stock rows are laid out canonically (row i at i * ceil(n/8)), never shared,
and always include their own segment. Imported tracks start with every bit
set; `bake_visibility` works out which segments can be seen from where the
camera can be.

The bake renders a small cube map of segment IDs from sample camera
positions in software: opaque, front-facing triangles hide what is behind
them; translucent, cutout and water surfaces are seen but hide nothing.
Anything the sampling misses errs towards "visible" where it can: occluders
crossing the camera's near plane are left out. Segments touching a visible
segment are added as a safety margin.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any
from dataclasses import dataclass
import struct

import numpy as np

from src.core.level_model import SEGMENT_SIZE, LevelModel

HIDDEN, CUTOUT, WATER, DECAL = 0x100, 0x10, 0x2000, 0x800
TWO_SIDED = 0x40  # Triangle flag BACKFACE_DRAW (structs.h:595).
UNTEXTURED = 255
NEAR = 4.0  # Units: occluders closer than this to the camera plane are left out.


@dataclass(frozen=True)
class VisibilityLayout:
    start: int  # Bitfield pointer (LevelModel 0x10).
    width: int  # Bytes per row: ceil(segments / 8).
    offsets: tuple[int, ...]  # Row offset of each segment (segment 0x28).

    @property
    def end(self) -> int:
        return self.start + max(self.offsets, default=0) + self.width


def visibility_layout(raw: bytes) -> VisibilityLayout | None:
    """Where the rows live; None for single-segment tracks (no rows are read)."""
    count = struct.unpack_from(">h", raw, 0x1A)[0]
    if count < 2:
        return None
    segments, start = struct.unpack_from(">I", raw, 4)[0], struct.unpack_from(">I", raw, 0x10)[0]
    width = (count + 7) // 8
    offsets = tuple(struct.unpack_from(">h", raw, segments + i * SEGMENT_SIZE + 0x28)[0] for i in range(count))
    if any(o < 0 for o in offsets) or start + max(offsets) + width > struct.unpack_from(">i", raw, 0x48)[0]:
        raise ValueError("Visibility rows lie outside the model")
    return VisibilityLayout(start, width, offsets)


def read_visibility(raw: bytes) -> np.ndarray:
    """rows[camera segment, segment]: True where that segment is drawn."""
    layout = visibility_layout(raw)
    if layout is None:
        return np.ones((1, 1), bool)
    count = len(layout.offsets)
    rows = np.zeros((count, count), bool)
    for i, offset in enumerate(layout.offsets):
        bits = np.unpackbits(np.frombuffer(raw, np.uint8, layout.width, layout.start + offset), bitorder="little")
        rows[i] = bits[:count].astype(bool)
    return rows


def write_visibility(raw: bytes, rows: np.ndarray) -> bytes:
    """The model with new rows; padding bits past the last segment keep their stored values."""
    layout = visibility_layout(raw)
    rows = np.asarray(rows, bool)
    if layout is None:
        if rows.shape != (1, 1) or not rows[0, 0]:
            raise ValueError("A single-segment track has no visibility rows")
        return raw
    count = len(layout.offsets)
    if rows.shape != (count, count):
        raise ValueError(f"Visibility needs a {count}×{count} table")
    if not rows.diagonal().all():
        raise ValueError("Each segment must stay visible from inside itself")
    if len(set(layout.offsets)) != count:
        raise ValueError("This track shares visibility rows between segments; they cannot be edited separately")
    out = bytearray(raw)
    for i, offset in enumerate(layout.offsets):
        stored = np.unpackbits(np.frombuffer(raw, np.uint8, layout.width, layout.start + offset), bitorder="little")
        stored[:count] = rows[i]
        out[layout.start + offset:layout.start + offset + layout.width] = np.packbits(stored, bitorder="little").tobytes()
    return bytes(out)


def visibility_mask(raw: bytes) -> tuple[int, int] | None:
    """Byte range a visibility edit may change (for validators)."""
    layout = visibility_layout(raw)
    return None if layout is None else (layout.start, layout.end)


def validate_visibility(original: bytes, updated: bytes) -> None:
    """Rows keep their layout and each segment stays visible from inside itself."""
    if visibility_layout(original) != visibility_layout(updated):
        raise ValueError("Visibility rows cannot move")
    if visibility_layout(updated) is not None and not read_visibility(updated).diagonal().all():
        raise ValueError("Each segment must stay visible from inside itself")


def drawn_batch_counts(model: LevelModel) -> np.ndarray:
    return np.array([sum(1 for b in s.batches if not b.flags & HIDDEN) for s in model.segments], np.int64)


def visible_batches(model: LevelModel, rows: np.ndarray) -> np.ndarray:
    """Batches drawable from each camera segment (before frustum culling)."""
    return np.asarray(rows, bool).astype(np.int64) @ drawn_batch_counts(model)


def camera_segment(model: LevelModel, point: Sequence[float] | np.ndarray) -> int:
    """tracks.c:2079: box containing X/Z, nearest box centre in height; -1 outside every box."""
    x, y, z = (int(v) for v in point)
    best, result = 1_000_000, -1
    for i, s in enumerate(model.segments):
        (x1, y1, z1), (x2, y2, z2) = (tuple(int(v) for v in s.bounds.minimum), tuple(int(v) for v in s.bounds.maximum))
        if x1 < x < x2 and z1 < z < z2:
            difference = abs(y - ((y2 + y1) >> 1))
            if difference < best:
                best, result = difference, i
    return result


def touching(model: LevelModel, margin: float = 8.0) -> np.ndarray:
    """touching[i, j]: segment boxes overlap or meet within `margin` units."""
    lo = np.array([s.bounds.minimum for s in model.segments], np.float64) - margin
    hi = np.array([s.bounds.maximum for s in model.segments], np.float64) + margin
    return np.all((lo[:, None, :] <= hi[None, :, :]) & (lo[None, :, :] <= hi[:, None, :]), axis=2)


# Bake -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class BakeOptions:
    camera_heights: tuple[float, ...] = (35.0, 110.0)  # Above each floor point.
    grid: int = 4  # Floor points per segment side.
    resolution: int = 64  # Cube-face pixels per side.
    margin: bool = True  # Add segments touching a visible one.
    # Farther than this from every camera position, nothing can be drawn: the
    # far plane is 15,000 units (camera.h:21). Smaller values may pop.
    draw_distance: float = 15000.0
    route: tuple[tuple[float, float, float], ...] = ()  # Optional: sample only near these points.
    route_radius: float = 250.0


@dataclass(frozen=True)
class BakeResult:
    rows: np.ndarray
    samples: np.ndarray  # Camera positions used, (k, 3).
    sample_segments: np.ndarray  # Camera segment of each sample.
    unsampled: tuple[int, ...]  # Segments no sample landed in (left fully visible).


_FACES = (  # (right, up, forward) for the six cube faces.
    ((0, 0, -1), (0, 1, 0), (1, 0, 0)), ((0, 0, 1), (0, 1, 0), (-1, 0, 0)),
    ((1, 0, 0), (0, 0, -1), (0, 1, 0)), ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
    ((1, 0, 0), (0, 1, 0), (0, 0, 1)), ((-1, 0, 0), (0, 1, 0), (0, 0, -1)),
)


@dataclass(frozen=True)
class _Scene:
    v0: np.ndarray
    v1: np.ndarray
    v2: np.ndarray
    normal: np.ndarray
    two_sided: np.ndarray
    occludes: np.ndarray
    segment: np.ndarray


def _scene(model: LevelModel, translucent_slots: Sequence[bool], cutout_slots: Sequence[bool]) -> _Scene:
    points = model.flat_vertices[:, :3].astype(np.float64)
    keep, occludes, two_sided, segment = [], [], [], []
    for s in model.segments:
        batches = (*s.batches, s.terminal_batch)
        for b, following in zip(batches, batches[1:]):
            count = following.faces_offset - b.faces_offset
            if count <= 0 or b.flags & HIDDEN:
                continue
            slot = b.texture_index
            see_through = slot != UNTEXTURED and slot < len(translucent_slots) and (
                translucent_slots[slot] or cutout_slots[slot])
            opaque = not (b.flags & (CUTOUT | WATER)) and (not see_through or bool(b.flags & DECAL))
            faces = np.arange(s.face_base + b.faces_offset, s.face_base + following.faces_offset)
            keep.append(faces)
            occludes.append(np.full(count, opaque))
            two_sided.append((s.triangle_flags[b.faces_offset:following.faces_offset] & TWO_SIDED) != 0)
            segment.append(np.full(count, s.index))
    faces = np.concatenate(keep) if keep else np.zeros(0, np.int64)
    tri = model.indices[faces]
    v0, v1, v2 = points[tri[:, 0]], points[tri[:, 1]], points[tri[:, 2]]
    normal = np.cross(v1 - v0, v2 - v0)
    good = np.linalg.norm(normal, axis=1) > 1e-6
    cat = (lambda parts, dtype: np.concatenate(parts).astype(dtype) if parts else np.zeros(0, dtype))
    return _Scene(v0[good], v1[good], v2[good], normal[good], cat(two_sided, bool)[good],
                  cat(occludes, bool)[good], cat(segment, np.int64)[good])


def _visible_from(scene: _Scene, camera: np.ndarray, resolution: int, draw_distance: float = 15000.0) -> np.ndarray:
    """Segment IDs with at least one pixel seen from `camera` (all directions)."""
    facing = scene.two_sided | (np.einsum("ij,ij->i", scene.normal, camera - scene.v0) > 0)
    seen: set[int] = set()
    half = resolution / 2
    for right, up, forward in _FACES:
        basis = np.array((right, up, forward), np.float64)
        corners = [(v[facing] - camera) @ basis.T for v in (scene.v0, scene.v1, scene.v2)]
        depth = np.stack([c[:, 2] for c in corners], 1)
        front = depth.min(1) > NEAR
        if not front.any():
            continue
        tri = np.stack(corners, 1)[front]  # (t, 3 corners, xyz)
        occ = scene.occludes[facing][front]
        seg = scene.segment[facing][front]
        screen = tri[:, :, :2] / tri[:, :, 2:3] * half + half  # Pixel coordinates.
        lo, hi = screen.min(1), screen.max(1)
        inside = (hi[:, 0] >= 0) & (hi[:, 1] >= 0) & (lo[:, 0] < resolution) & (lo[:, 1] < resolution)
        if not inside.any():
            continue
        tri, screen, occ, seg = tri[inside], screen[inside], occ[inside], seg[inside]
        lo, hi = lo[inside], hi[inside]
        # Rasterize: every pixel centre inside a triangle, with the triangle's exact depth there.
        x0 = np.clip(np.floor(lo[:, 0]), 0, resolution - 1).astype(np.int64)
        y0 = np.clip(np.floor(lo[:, 1]), 0, resolution - 1).astype(np.int64)
        x1 = np.clip(np.ceil(hi[:, 0]), 0, resolution - 1).astype(np.int64)
        y1 = np.clip(np.ceil(hi[:, 1]), 0, resolution - 1).astype(np.int64)
        w, h = x1 - x0 + 1, y1 - y0 + 1
        counts = w * h
        owner = np.repeat(np.arange(len(tri)), counts)
        local = np.arange(owner.size) - np.repeat(np.cumsum(counts) - counts, counts)
        px = x0[owner] + local % w[owner]
        py = y0[owner] + local // w[owner]
        cx, cy = px + 0.5, py + 0.5
        sx, sy = screen[owner, :, 0], screen[owner, :, 1]
        e = [(sx[:, (k + 1) % 3] - sx[:, k]) * (cy - sy[:, k]) - (sy[:, (k + 1) % 3] - sy[:, k]) * (cx - sx[:, k])
             for k in range(3)]
        inside = ((e[0] >= 0) & (e[1] >= 0) & (e[2] >= 0)) | ((e[0] <= 0) & (e[1] <= 0) & (e[2] <= 0))
        normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])  # View space.
        ray = np.stack(((cx - half) / half, (cy - half) / half, np.ones_like(cx)), 1)
        along = np.einsum("ij,ij->i", normal[owner], ray)
        z = np.einsum("ij,ij->i", normal[owner], tri[owner, 0]) / np.where(np.abs(along) > 1e-12, along, 1e-12)
        keep = inside & (z > 0)
        pixel = (py * resolution + px)[keep]
        z, sample_owner = z[keep], owner[keep]
        # Every triangle also counts at its centroid, so tiny far-away triangles register.
        centre = tri.mean(1)
        cpx = np.clip((centre[:, 0] / centre[:, 2] * half + half).astype(np.int64), 0, resolution - 1)
        cpy = np.clip((centre[:, 1] / centre[:, 2] * half + half).astype(np.int64), 0, resolution - 1)
        on_screen = ((centre[:, 0] / centre[:, 2]) ** 2 <= 1) & ((centre[:, 1] / centre[:, 2]) ** 2 <= 1)
        pixel = np.concatenate((pixel, (cpy * resolution + cpx)[on_screen]))
        z = np.concatenate((z, centre[on_screen, 2]))
        sample_owner = np.concatenate((sample_owner, np.flatnonzero(on_screen)))
        nearest = np.full(resolution * resolution, np.inf)
        occluding = occ[sample_owner]
        np.minimum.at(nearest, pixel[occluding], z[occluding])
        shown = z <= nearest[pixel] * 1.002 + 1.0
        ray_x = (pixel % resolution + 0.5 - half) / half
        ray_y = (pixel // resolution + 0.5 - half) / half
        shown &= z * np.sqrt(1 + ray_x ** 2 + ray_y ** 2) <= draw_distance
        seen.update(np.unique(seg[sample_owner[shown]]).tolist())
    return np.array(sorted(seen), np.int64)


def _floor_heights(model: LevelModel, segment: int, x: float, z: float) -> list[float]:
    """Heights where a vertical line at (x, z) crosses the segment's drawn or solid triangles."""
    s = model.segments[segment]
    points = model.flat_vertices[:, :3]
    tri = points[model.indices[s.face_base:s.face_base + s.triangle_count]]
    if not len(tri):
        return []
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    d = (b[:, 2] - c[:, 2]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 2] - c[:, 2])
    ok = np.abs(d) > 1e-9
    d = np.where(ok, d, 1.0)
    l1 = ((b[:, 2] - c[:, 2]) * (x - c[:, 0]) + (c[:, 0] - b[:, 0]) * (z - c[:, 2])) / d
    l2 = ((c[:, 2] - a[:, 2]) * (x - c[:, 0]) + (a[:, 0] - c[:, 0]) * (z - c[:, 2])) / d
    l3 = 1 - l1 - l2
    hit = ok & (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
    heights = l1 * a[:, 1] + l2 * b[:, 1] + l3 * c[:, 1]
    return sorted(set(np.round(heights[hit], 1).tolist()))


def camera_samples(model: LevelModel, options: BakeOptions = BakeOptions()) -> tuple[np.ndarray, np.ndarray]:
    """Camera positions above each segment's surfaces, with the segment the game would pick for each."""
    samples: list[tuple[float, float, float]] = []
    for s in model.segments:
        (x1, _, z1), (x2, _, z2) = s.bounds.minimum, s.bounds.maximum
        inset_x, inset_z = min(8.0, (x2 - x1) / 4), min(8.0, (z2 - z1) / 4)
        for x in np.linspace(x1 + inset_x, x2 - inset_x, options.grid):
            for z in np.linspace(z1 + inset_z, z2 - inset_z, options.grid):
                for floor in _floor_heights(model, s.index, float(x), float(z)):
                    samples.extend((float(x), floor + h, float(z)) for h in options.camera_heights)
    points = np.array(samples, np.float64).reshape(-1, 3)
    if options.route and len(points):
        route = np.asarray(options.route, np.float64)
        flat = np.linalg.norm(points[:, None, [0, 2]] - route[None, :, [0, 2]], axis=2).min(1)
        points = points[flat <= options.route_radius]
    owners = np.array([camera_segment(model, p) for p in points], np.int64)
    return points, owners


def bake_visibility(model: LevelModel, translucent_slots: Sequence[bool], cutout_slots: Sequence[bool],
                    options: BakeOptions = BakeOptions(), *,
                    progress: Callable[[int, int], None] | None = None,
                    cancelled: Callable[[], bool] | None = None) -> BakeResult:
    """Which segments each camera segment can see. Slots flag see-through textures (they hide nothing)."""
    count = len(model.segments)
    rows = np.eye(count, dtype=bool)
    if count < 2:
        return BakeResult(np.ones((1, 1), bool), np.zeros((0, 3)), np.zeros(0, np.int64), ())
    scene = _scene(model, translucent_slots, cutout_slots)
    points, owners = camera_samples(model, options)
    keep = owners >= 0
    points, owners = points[keep], owners[keep]
    for k, (point, owner) in enumerate(zip(points, owners)):
        if cancelled is not None and cancelled():
            raise InterruptedError("Visibility bake cancelled")
        rows[owner, _visible_from(scene, point, options.resolution, options.draw_distance)] = True
        if progress is not None:
            progress(k + 1, len(points))
    unsampled = tuple(i for i in range(count) if not np.any(owners == i))
    for i in unsampled:  # No camera position found: keep everything visible from there.
        rows[i] = True
    if options.margin:
        near = touching(model)
        rows = rows | (rows.astype(np.int64) @ near.astype(np.int64) > 0)
    np.fill_diagonal(rows, True)
    return BakeResult(rows, points, owners, unsampled)


def bake_track(raw: bytes, refs: Sequence[Any], options: BakeOptions = BakeOptions(), *,
               progress: Callable[[int, int], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> BakeResult | None:
    """bake_visibility for a serialized track, with see-through and cutout slots
    read from texture references (materials.TextureReference). A texture the
    references do not cover never hides anything. None for one-segment tracks."""
    model = LevelModel.from_bytes(raw)
    if len(model.segments) < 2:
        return None
    slots = [refs[t.texture_id] if 0 <= t.texture_id < len(refs) else None for t in model.textures]
    return bake_visibility(model, [r is None or bool(r.translucent) for r in slots],
                           [r is None or bool(r.header.flags & 0x10) for r in slots], options,
                           progress=progress, cancelled=cancelled)

