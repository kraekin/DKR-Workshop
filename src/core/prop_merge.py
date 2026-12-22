"""Merging placed 3D props into a track model at export. No Qt/OpenGL.

Scenery has no triangle collision in the game (objects.c:10465), so a prop only becomes
solid with its real shape when its triangles are part of the track. The merge always
starts from the project's own track model, so placements stay editable.

Each prop triangle is cut along the track's BSP planes (tracks.c:2010), so every piece
belongs to exactly one segment. Only those segments' vertices, triangles, batches and
collision links are written again; every other array keeps its bytes and only moves.
Segment boxes grow just enough to hold the new pieces, because collision (collision.s),
frustum culling and the 8x8 face grids (tracks.c:3000) all start from the box.

Sources: structs.h:565-763; tracks.c:1882 render_level_segment, 2495 water lookup,
2700 collision_get_y, 2832 generate_track; collision.c:128-160.
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
import math
import struct

import numpy as np

from src.core.geometry import collision_base_planes
from src.core.level_model import BATCH_STRUCT, SEGMENT_SIZE, LevelModel, TextureInfo
from src.core.materials import (ANIM_MODE_MASK, ANIM_SUBFRAME, BACKFACE_DRAW, DECAL, HAS_WAVES_OFFSET, HELPER_BATCH_FLAGS, HIDDEN,
    NO_COLLISION, SURFACES, TEX_ANIM, UNTEXTURED, VERTEX_ALPHA, VOID_BIT, VOID_BYTE, TextureReference, batch_misc_data,
    collidable_batch, renders_opaque)
from src.core.object_models import ObjectModel, smooth_normals
from src.core.render_batches import MAX_BATCH_FACES, MAX_BATCH_VERTICES
from src.core.track_import import WATER_SURFACES, collision_facets, vertex_color, wave_tiles
from src.core.track_rebuild import runtime_track
from src.core.track_segments import MAX_QUERY_ENTRIES, QUERY_SPAN, model_query_capacity
from src.core.track_visibility import read_visibility, visibility_layout, write_visibility

SCENERY = 2  # BHV_SCENERY
# Object batch flags that mean the same thing on a track batch. Depth and anti-aliasing bits
# are added by the track renderer; environment mapping is never read for tracks.
KEPT_FLAGS = 0x4 | 0x10 | HIDDEN | NO_COLLISION | DECAL | VERTEX_ALPHA
ENVMAP = 0x8000
# collision_get_y (tracks.c:2700) writes the height of every surface above and below a point
# without a check: into 10 heights for sounds near a tunnel's echo line (audio_spatial.c:721),
# 9 for a racer placed behind the finish line (objects.c:9907), 8 for hub frogs. Seventeen stock
# tracks stack 9 to 12 surfaces somewhere else.
MAX_STACKED = 10
# get_level_segment_waves gives up at eight segment boxes around a point (tracks.c:2520).
MAX_OVERLAPPING_BOXES = 7
# The game only collides four wheels, 20 units apart on a car. A narrower part slips between them
# and holds the racer, so it gets an invisible post, as wide as the ones on the game's own trees
# (hitbox radius 20, object_functions.c:128). Longer thin walls push racers off correctly.
POST_WIDTH = 40
WALL_LENGTH = 72
WHEEL_BAND = 60  # Height above a part's base that racers can touch from the ground.
CAMERA_PITCH = 12  # Degrees the race camera looks down, for baking the light of shaded props.

Key = tuple[int, int]
Corner = tuple[tuple[float, ...], tuple[float, ...]]  # XYZ; U, V, R, G, B, A.


class MergeError(ValueError):
    """A prop cannot become part of this track."""


@dataclass(frozen=True)
class Prop:
    key: Key
    name: str
    transform: np.ndarray        # 4x4, column vectors, game units.
    model: ObjectModel
    ambient: float = 1.0         # Object header 0x28/0x2C/0x3E/0x40: the light on its smooth-shaded parts.
    diffuse: float = 0.0
    angle_y: int = 0
    angle_z: int = 0


@dataclass(frozen=True)
class _Material:
    slot: int
    flags: int
    offset: int                  # Texture frame (batch 0x07).
    opaque: bool

    @property
    def order(self) -> tuple[bool, bool]:
        return not self.opaque, bool(self.flags & DECAL)


@dataclass(frozen=True)
class _Piece:
    material: _Material
    two_sided: bool
    points: tuple[tuple[int, int, int], ...]
    attributes: tuple[tuple[float, ...], ...]


@dataclass(frozen=True)
class MergeResult:
    raw: bytes
    faces: dict[Key, int]                    # Track triangles added per prop.
    segments: dict[Key, tuple[int, ...]]     # Segments each prop is in.
    batch_map: dict[int, tuple[int, ...]]    # Changed segment -> new number of each old batch.
    old_textures: int
    new_textures: int
    notes: tuple[str, ...]


# Prop triangles ---------------------------------------------------------------------------------

def _baked_light(prop: Prop, normals: np.ndarray) -> np.ndarray:
    """Brightness (0-1) of smooth-shaded normals, averaged over where the player looks from.

    obj_shade_fast.s (calc_dynamic_lighting_for_object_2) fixes the light to the camera: the
    header angles turn (0, 0, 1), which points from the prop to the viewer, and the result is
    ambient + 2 * diffuse * cos. A track keeps one colour, so this takes the average over level
    cameras all around the prop, counting the ones that see the face most.
    """
    pitch, yaw = (a * math.tau / 65536 for a in (prop.angle_y, prop.angle_z))
    light = np.array((math.cos(pitch) * math.sin(yaw), -math.sin(pitch), math.cos(pitch) * math.cos(yaw)))
    down = math.radians(CAMERA_PITCH)
    total, weight = np.zeros(len(normals)), np.zeros(len(normals))
    for around in np.arange(16) * math.tau / 16:
        c, s = math.cos(around), math.sin(around)
        view = np.array(((c, 0, s), (0, 1, 0), (-s, 0, c))) @ np.array(
            ((1, 0, 0), (0, math.cos(down), math.sin(down)), (0, -math.sin(down), math.cos(down))))
        seen = np.maximum(0, normals @ view[:, 2]) + 1e-3
        total += seen * np.clip(prop.ambient + 2 * prop.diffuse * np.maximum(0, normals @ (view @ light)), 0, 1)
        weight += seen
    return total / weight


def _shade(prop: Prop) -> np.ndarray:
    """Vertex RGBA (0-255) as the game shows it: baked colours, or the grey its lighting gives."""
    segment = prop.model.mesh.segments[0]
    colors = segment.colors.astype(np.float64)
    groups, normals = smooth_normals(prop.model, segment.vertices)
    lit = groups >= 0
    if lit.any():
        turned = normals.astype(np.float64) @ (prop.transform[:3, :3].T.astype(np.float64))
        turned /= np.maximum(np.linalg.norm(turned, axis=1, keepdims=True), 1e-9)
        colors[lit, :3] = _baked_light(prop, turned)[groups[lit], None] * 255
        colors[lit, 3] = 255
    return colors


class _Slots:
    """Track texture slots, reusing identical ones and appending the rest."""

    def __init__(self, model: LevelModel, scrolled: Collection[int]) -> None:
        self.textures = list(model.textures)
        self.scrolled = frozenset(scrolled)  # A texture scroller would move the prop's faces too.

    def find(self, info: TextureInfo) -> int:
        for slot, existing in enumerate(self.textures):
            if existing == info and slot not in self.scrolled:
                return slot
        if len(self.textures) >= 255:
            raise MergeError('The track has no texture slot left for this prop (255 in use)')
        self.textures.append(info)
        return len(self.textures) - 1

    def plain(self) -> int:
        """Any slot with the default surface, for the collision of untextured faces."""
        for slot, info in enumerate(self.textures):
            if info.surface_type == 0:
                return slot
        if not self.textures:
            raise MergeError('This track has no texture to carry the collision of untextured faces')
        return self.find(replace(self.textures[0], surface_type=0))


def _materials(prop: Prop, slots: _Slots, refs: Sequence[TextureReference]) -> list[tuple[_Material, ...]]:
    """The track batches each model batch turns into (untextured solid faces need a second, hidden one)."""
    result: list[tuple[_Material, ...]] = []
    model = prop.model.mesh
    for batch in model.segments[0].batches:
        flags = batch.flags & KEPT_FLAGS
        if flags & HELPER_BATCH_FLAGS == HELPER_BATCH_FLAGS:
            result.append(())  # Neither seen nor touched.
            continue
        if batch.texture_index == UNTEXTURED:
            drawn = _Material(UNTEXTURED, flags | NO_COLLISION, 0, True)
            solid = _Material(slots.plain(), HIDDEN, 0, True)
            # The surface type lives in the texture, so untextured faces are never solid (collision.c:140).
            result.append(((drawn,) if not flags & HIDDEN else ()) + ((solid,) if not flags & NO_COLLISION else ()))
            continue
        info = model.textures[batch.texture_index]
        if not 0 <= info.texture_id < len(refs):
            raise MergeError(f'uses 3D texture {info.texture_id}, which does not exist')
        if not 0 <= info.surface_type < len(SURFACES) or info.surface_type in WATER_SURFACES:
            info = replace(info, surface_type=0)
        if batch.flags & TEX_ANIM:
            flags |= TEX_ANIM | ANIM_SUBFRAME | batch.flags & ANIM_MODE_MASK
        result.append((_Material(slots.find(info), flags, batch.texture_offset,
                                 renders_opaque(refs[info.texture_id].translucent, flags)),))
    return result


def _split(polygon: list[Corner], axis: int, plane: float) -> tuple[list[Corner], list[Corner]]:
    """The parts at or below a plane and at or above it."""
    distance = [corner[0][axis] - plane for corner in polygon]
    if max(distance) <= 0:
        return polygon, []
    if min(distance) >= 0:
        return [], polygon
    low: list[Corner] = []
    high: list[Corner] = []
    for i, corner in enumerate(polygon):
        following, a, b = polygon[(i + 1) % len(polygon)], distance[i], distance[(i + 1) % len(polygon)]
        if a <= 0:
            low.append(corner)
        if a >= 0:
            high.append(corner)
        if a * b < 0:
            t = a / (a - b)
            point = [p + t * (q - p) for p, q in zip(corner[0], following[0])]
            point[axis] = plane
            cut = tuple(point), tuple(p + t * (q - p) for p, q in zip(corner[1], following[1]))
            low.append(cut)
            high.append(cut)
    return low, high


def _leaves(model: LevelModel, polygon: list[Corner]) -> Iterable[tuple[int, list[Corner]]]:
    """The polygon cut into (segment, part) by the BSP tree (tracks.c traverse_segments_bsp_tree)."""
    if not model.bsp_nodes:
        yield 0, polygon
        return
    pending = [(0, 0, len(model.segments) - 1, polygon)]
    while pending:
        index, low, high, part = pending.pop()
        node = model.bsp_nodes[index]
        below, above = _split(part, node.split_type, node.split_value)
        if len(below) >= 3:
            if node.left_node >= 0:
                pending.append((node.left_node, low, node.segment_index - 1, below))
            else:
                yield low, below
        if len(above) >= 3:
            if node.right_node >= 0:
                pending.append((node.right_node, node.segment_index, high, above))
            else:
                yield high, above


def _parts(triangles: np.ndarray) -> list[np.ndarray]:
    """The triangles in groups that are joined at their corners."""
    parent: dict[tuple[float, ...], tuple[float, ...]] = {}

    def root(point: tuple[float, ...]) -> tuple[float, ...]:
        parent.setdefault(point, point)
        while parent[point] != point:
            parent[point] = parent[parent[point]]
            point = parent[point]
        return point

    keys = [[tuple(corner) for corner in triangle] for triangle in triangles.tolist()]
    for a, b, c in keys:
        parent[root(b)] = root(a)
        parent[root(c)] = root(a)
    groups: dict[tuple[float, ...], list[int]] = {}
    for index, (a, _, _) in enumerate(keys):
        groups.setdefault(root(a), []).append(index)
    return [triangles[rows] for rows in groups.values()]


def _footprint(part: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Narrowest-fitting rectangle of a part's lowest WHEEL_BAND units: XZ axes, low and high along them."""
    top = float(part[..., 1].min()) + WHEEL_BAND
    low = [corner[0] for triangle in part for corner in _split([(tuple(p), ()) for p in triangle], 1, top)[0]]
    flat = np.array(low)[:, [0, 2]]
    best: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None
    for angle in np.arange(0, 90, 3) * math.pi / 180:
        axes = np.array(((math.cos(angle), math.sin(angle)), (-math.sin(angle), math.cos(angle))))
        along = flat @ axes.T
        fit = axes, along.min(0), along.max(0)
        if best is None or min(fit[2] - fit[1]) < min(best[2] - best[1]) - .5:
            best = fit
    assert best is not None
    return best


def thin_posts(triangles: np.ndarray) -> list[np.ndarray]:
    """Boxes (triangles, facing out) around the parts narrow enough to get stuck on (see POST_WIDTH)."""
    posts, solid = [], []
    for part in _parts(np.asarray(triangles, np.float64).reshape(-1, 3, 3)):
        axes, low, high = _footprint(part)
        size = high - low
        if min(size) < POST_WIDTH and max(size) < WALL_LENGTH:
            posts.append((part, axes, low, high))
        else:
            solid.append((part.min((0, 1)) - 10, part.max((0, 1)) + 10))
    result = []
    floor = float(np.min(triangles[..., 1])) if len(triangles) else 0.
    for part, axes, low, high in posts:
        if any(np.all(part >= a) and np.all(part <= b) for a, b in solid):
            continue  # Trim on something larger, which already keeps racers out.
        middle, half = (low + high) / 2, np.maximum(high - low, POST_WIDTH) / 2
        square = np.array([(-1, -1), (1, -1), (1, 1), (-1, 1)]) * half + middle
        bottom, top = float(part[..., 1].min()), float(part[..., 1].max())
        points = np.array([(x, y, z) for y in (bottom, top) for x, z in square @ axes])
        faces = [(0, 4, 5), (0, 5, 1), (1, 5, 6), (1, 6, 2), (2, 6, 7), (2, 7, 3), (3, 7, 4), (3, 4, 0), (4, 7, 6), (4, 6, 5)]
        if bottom > floor + 1:
            faces += [(0, 1, 2), (0, 2, 3)]  # Off the ground: planes can come from below.
        result.append(points[np.array(faces)])
    return result


def _pieces(prop: Prop, model: LevelModel, slots: _Slots, refs: Sequence[TextureReference],
            two_sided: bool) -> dict[int, list[_Piece]]:
    segment = prop.model.mesh.segments[0]
    placed = segment.vertices.astype(np.float64) @ prop.transform[:3, :3].T.astype(np.float64) + prop.transform[:3, 3]
    points = np.rint(placed).astype(np.int64)
    if not np.isfinite(placed).all() or np.any(points < -32000) or np.any(points > 32000):
        raise MergeError('reaches outside the area a track can cover')
    colors = _shade(prop)
    result: dict[int, list[_Piece]] = {}
    touched: list[np.ndarray] = []

    def add(material: _Material, polygon: list[Corner], both_sides: bool) -> None:
        for owner, part in _leaves(model, polygon):
            rounded = [tuple(int(round(c)) for c in corner[0]) for corner in part]
            for k in range(1, len(part) - 1):
                corners = rounded[0], rounded[k], rounded[k + 1]
                if np.linalg.norm(collision_base_planes(np.array([corners], np.float32))[0, :3]) < .5:
                    continue  # Smaller than a game unit after rounding.
                result.setdefault(owner, []).append(_Piece(material, both_sides, corners, (part[0][1], part[k][1], part[k + 1][1])))

    for materials, batch, end in zip(_materials(prop, slots, refs), segment.batches,
                                     (*segment.batches[1:], segment.terminal_batch)):
        for face in range(batch.faces_offset, end.faces_offset) if materials else ():
            polygon = [(tuple(map(float, points[v])), (*map(float, segment.uvs[face, k]), *colors[v]))
                       for k, v in enumerate(segment.indices[face])]
            for material in materials:
                add(material, polygon, two_sided or bool(segment.triangle_flags[face] & BACKFACE_DRAW))
            if any(collidable_batch(m.flags) for m in materials):
                touched.append(points[segment.indices[face]])
    # Weapons ignore hidden faces (collision.c:133), so the visible ones stay solid for them.
    for post in thin_posts(np.array(touched)) if touched else ():
        for triangle in np.rint(post):
            add(_Material(slots.plain(), HIDDEN, 0, True), [(tuple(map(float, p)), (0.,) * 6) for p in triangle], False)
    if not result:
        raise MergeError('is smaller than one game unit, so nothing would be left of it')
    return result


# Writing the segments ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Added:
    vertices: bytes
    triangles: bytes
    batches: tuple[tuple[int, ...], ...]     # Offsets start at zero.
    points: np.ndarray                       # Faces x 3 x XYZ.
    collidable: np.ndarray


def _build_batches(pieces: Sequence[_Piece]) -> _Added:
    vertices, triangles = bytearray(), bytearray()
    batches: list[tuple[int, ...]] = []
    points: list[tuple[tuple[int, int, int], ...]] = []
    collidable: list[bool] = []
    groups: dict[_Material, list[_Piece]] = {}
    for piece in pieces:
        groups.setdefault(piece.material, []).append(piece)
    for material in sorted(groups, key=lambda m: m.order):
        lookup: dict[bytes, int] = {}
        first = -1
        for piece in groups[material]:
            packed = [struct.pack('>3h4B', *point, *vertex_color([v / 255 for v in attributes[2:]]))
                      for point, attributes in zip(piece.points, piece.attributes)]
            fresh = len({p for p in packed if p not in lookup})
            if first < 0 or len(lookup) + fresh > MAX_BATCH_VERTICES or len(points) - first >= MAX_BATCH_FACES:
                lookup, first = {}, len(points)
                batches.append((material.slot, 0, len(vertices) // 10, first, batch_misc_data(material.flags),
                                material.offset, material.flags))
            for p in packed:
                if p not in lookup:
                    lookup[p] = len(lookup)
                    vertices.extend(p)
            uvs = [min(32767, max(-32768, round(v))) for attributes in piece.attributes for v in attributes[:2]]
            triangles.extend(struct.pack('>4B6h', BACKFACE_DRAW if piece.two_sided else 0, *(lookup[p] for p in packed), *uvs))
            points.append(piece.points)
            collidable.append(collidable_batch(material.flags))
    return _Added(bytes(vertices), bytes(triangles), tuple(batches), np.array(points, np.int32).reshape(-1, 3, 3),
                  np.array(collidable, bool))


@dataclass(frozen=True)
class _Splice:
    start: int
    length: int
    data: bytes


def _splice(raw: bytearray, edits: list[_Splice]) -> bytes:
    """Replace arrays and move every pointer behind them. Growth is a multiple of 16, so alignment stays."""
    edits = sorted(edits, key=lambda e: e.start)
    if any(a.start + a.length > b.start for a, b in zip(edits, edits[1:])):
        raise MergeError('This track shares data between segments, so props cannot be added to it')
    padded = [replace(e, data=e.data + bytes(-(len(e.data) - e.length) % 16)) for e in edits]

    def moved(offset: int) -> int:
        return offset + sum(len(e.data) - e.length for e in padded if e.start < offset and e.start + e.length <= offset)

    fields = [*range(0, 0x18, 4), 0x48]
    segments = struct.unpack_from('>I', raw, 4)[0]
    for i in range(struct.unpack_from('>h', raw, 0x1A)[0]):
        fields.extend(segments + i * SEGMENT_SIZE + offset for offset in (0x00, 0x04, 0x0C, 0x14))
    for field in fields:
        struct.pack_into('>I', raw, field, moved(struct.unpack_from('>I', raw, field)[0]))
    out = bytearray()
    cursor = 0
    for edit in padded:
        out += raw[cursor:edit.start] + edit.data
        cursor = edit.start + edit.length
    return bytes(out + raw[cursor:])


def _segment_edits(model: LevelModel, raw: bytearray, index: int, pieces: Sequence[_Piece]
                   ) -> tuple[list[_Splice], tuple[int, ...]]:
    """New arrays for one segment, with its header updated in place; and where each old batch went."""
    segment = model.segments[index]
    if not segment.triangle_count:
        raise MergeError(f'Segment {index} is empty, so props cannot be added to it')
    header = struct.unpack_from('>I', raw, 4)[0] + index * SEGMENT_SIZE
    vp, tp, _, bp, _, fp = struct.unpack_from('>6I', raw, header)
    nv, nf, nb = segment.vertex_count, segment.triangle_count, len(segment.batches)
    old = list(BATCH_STRUCT.iter_unpack(raw[bp:bp + 12 * (nb + 1)]))
    opaque = segment.opaque_batch_count
    # Imported tracks end with hidden seam guides, which must stay last.
    guides = nb
    while guides > opaque and old[guides - 1][6] == HELPER_BATCH_FLAGS:
        guides -= 1
    first = _build_batches([p for p in pieces if p.material.opaque])
    second = _build_batches([p for p in pieces if not p.material.opaque])
    if opaque + len(first.batches) > 255:
        raise MergeError(f'Segment {index} would need {opaque + len(first.batches)} opaque batches; the game counts up to 255')
    # Every layer: existing batches a..b, or added ones.
    layers: list[tuple[int, int] | _Added] = [(0, opaque), first, (opaque, guides), second, (guides, nb)]
    vertices, triangles = bytearray(), bytearray()
    batches: list[tuple[int, ...]] = []
    batch_map = [0] * nb
    rows = np.frombuffer(bytes(raw[fp:fp + 8 * nf]), '>u2').reshape(-1, 4).astype(np.int64)
    active = (np.asarray(segment.triangle_flags) & 0x80) == 0
    order = np.cumsum(active) - 1                    # Old face -> its plane number.
    plane = np.zeros(int(active.sum()), np.int64)    # Old plane number -> new one.
    parts: list[tuple[int, np.ndarray, bool]] = []   # First new plane, facet rows, added.
    planes = 0
    for layer in layers:
        base_v, base_f = len(vertices) // 10, len(triangles) // 16
        if isinstance(layer, _Added):
            batches.extend((b[0], b[1], b[2] + base_v, b[3] + base_f, *b[4:]) for b in layer.batches)
            vertices += layer.vertices
            triangles += layer.triangles
            count = len(layer.points)
            if count:
                parts.append((planes, collision_facets(layer.points, layer.collidable)[0].astype(np.int64), True))
            planes += count
            continue
        a, b = layer
        v0, v1, f0, f1 = old[a][2], old[b][2], old[a][3], old[b][3]
        for i in range(a, b):
            batch_map[i] = len(batches)
            batches.append((*old[i][:2], old[i][2] - v0 + base_v, old[i][3] - f0 + base_f, *old[i][4:]))
        vertices += raw[vp + 10 * v0:vp + 10 * v1]
        triangles += raw[tp + 16 * f0:tp + 16 * f1]
        kept = order[f0:f1][active[f0:f1]]
        plane[kept] = np.arange(len(kept)) + planes
        parts.append((planes, rows[f0:f1], False))
        planes += len(kept)
    if planes >= 0x8000:
        raise MergeError(f'Segment {index} would hold too many triangles')
    batches.append((*old[nb][:2], len(vertices) // 10, len(triangles) // 16, *old[nb][4:]))
    facets = [part + start if added else np.where(part < len(plane), plane[np.minimum(part, len(plane) - 1)], part)
              for start, part, added in parts]
    struct.pack_into('>3h', raw, header + 0x1C, len(vertices) // 10, len(triangles) // 16, len(batches) - 1)
    raw[header + 0x40] = opaque + len(first.batches)
    return ([_Splice(vp, 10 * nv, bytes(vertices)), _Splice(tp, 16 * nf, bytes(triangles)),
             _Splice(bp, 12 * (nb + 1), b''.join(BATCH_STRUCT.pack(*b) for b in batches)),
             _Splice(fp, 8 * nf, np.concatenate(facets).astype('>u2').tobytes())], tuple(batch_map))


# Checks -----------------------------------------------------------------------------------------

def stacked_surfaces(points: np.ndarray, x: np.ndarray, z: np.ndarray) -> int:
    """Most triangles above one another at any of these places, as collision_get_y counts them."""
    tri = np.asarray(points, np.int64)
    keep = np.abs(collision_base_planes(tri.astype(np.float32))[:, 1]) > 0 if len(tri) else np.zeros(0, bool)
    total = np.zeros(len(x), np.int64)
    for a, b, c in tri[keep][:, :, [0, 2]]:
        near = np.flatnonzero((x >= min(a[0], b[0], c[0])) & (x <= max(a[0], b[0], c[0]))
                              & (z >= min(a[1], b[1], c[1])) & (z <= max(a[1], b[1], c[1])))
        px, pz = x[near], z[near]
        one = (px - b[0]) * (c[1] - b[1]) - (c[0] - b[0]) * (pz - b[1]) >= 0
        two = (px - a[0]) * (b[1] - a[1]) - (b[0] - a[0]) * (pz - a[1]) >= 0
        three = (px - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (pz - a[1]) >= 0
        total[near[(one == two) & (two != three)]] += 1
    return int(total.max(initial=0))


def _deepest(model: LevelModel) -> int:
    """Most surfaces above one another anywhere, by looking at a grid over each segment and at every triangle's middle."""
    best = 0
    for segment in model.segments:
        points = segment.vertices[segment.indices]
        if len(points) <= max(best, MAX_STACKED):
            continue
        x, z = points[:, :, 0].astype(np.int64), points[:, :, 2].astype(np.int64)
        grid = np.meshgrid(np.linspace(x.min(), x.max(), 48).astype(np.int64), np.linspace(z.min(), z.max(), 48).astype(np.int64))
        best = max(best, stacked_surfaces(points, np.concatenate((grid[0].ravel(), x.mean(axis=1).astype(np.int64))),
                                          np.concatenate((grid[1].ravel(), z.mean(axis=1).astype(np.int64)))))
    return best


def stacking_warnings(model: LevelModel, original: LevelModel) -> tuple[str, ...]:
    """For an imported track, unless the track it replaces is just as deep."""
    depth = _deepest(model)
    if depth <= MAX_STACKED or depth <= _deepest(original):
        return ()
    return (f'{depth} surfaces lie above one another in one place. The game does not check this and has room for {MAX_STACKED} '
            'where it measures heights, such as at the finish line. Use fewer layers there.',)


def _overlapping_boxes(model: LevelModel) -> int:
    """Most segment boxes around one X/Z point (tracks.c get_inside_segment_count_xz, 4 units of margin)."""
    low = np.array([s.bounds.minimum for s in model.segments])[:, [0, 2]] - 4
    high = np.array([s.bounds.maximum for s in model.segments])[:, [0, 2]] + 4
    best = 0
    for x in np.unique(low[:, 0]) + 1:
        row = (low[:, 0] < x) & (x < high[:, 0])
        for z in np.unique(low[row, 1]) + 1:
            best = max(best, int(np.count_nonzero(row & (low[:, 1] < z) & (z < high[:, 1]))))
    return best


def _wave_places(model: LevelModel) -> tuple[int, int, dict[int, tuple[int, int]]] | None:
    """The wave tile size and where each segment's waves are drawn (waves.c func_800BBE08, func_800BBF78)."""
    header = struct.unpack_from('>I', model.raw_data, 4)[0]
    waves = [model.raw_data[header + s.index * SEGMENT_SIZE + HAS_WAVES_OFFSET] for s in model.segments]
    if not any(waves):
        return None
    boxes = [tuple(int(v) for v in (*s.bounds.minimum, *s.bounds.maximum)) for s in model.segments]
    found = wave_tiles(boxes, [[b.flags for b in s.batches] for s in model.segments], waves)
    if found is None:
        return None
    grid, tiles = found
    return grid.size_x, grid.size_z, {i: (grid.origin[0] + x * grid.size_x, grid.origin[1] + z * grid.size_z)
                                      for i, (x, z) in enumerate(tiles) if waves[i]}


def _check(before: LevelModel, after: LevelModel, added: dict[int, np.ndarray]) -> None:
    if _wave_places(before) != _wave_places(after):  # The game lays the waves out from the segment boxes.
        raise MergeError("It reaches past the edge of the water it stands in, which would shift the track's waves. "
                         'Move it further in, or keep it as an object')
    if any(s.bounds.minimum[a] + 8 * ((int(s.bounds.maximum[a] - s.bounds.minimum[a]) >> 3) + 1) > 32767
           for s in after.segments for a in (0, 2)):
        raise MergeError('A segment would reach outside the area a track can cover')
    if (count := _overlapping_boxes(after)) > max(MAX_OVERLAPPING_BOXES, _overlapping_boxes(before)):
        raise MergeError(f'{count} track segments would meet in one place; the game handles {MAX_OVERLAPPING_BOXES}. '
                         'Move the prop or make it smaller')
    entries, segments = model_query_capacity(after)
    old_entries, old_segments = model_query_capacity(before)
    if entries > max(MAX_QUERY_ENTRIES, old_entries) or segments > max(10, old_segments):
        raise MergeError(f'A {QUERY_SPAN}-unit collision check could need {entries} triangles in {segments} segments; the game '
                         'keeps 500 in 10. Use a simpler model, or spread the props out')
    for index, points in added.items():
        x, z = points[:, :, 0], points[:, :, 2]
        grid = np.meshgrid(np.linspace(x.min(), x.max(), 48).astype(np.int64), np.linspace(z.min(), z.max(), 48).astype(np.int64))
        places = (np.concatenate((grid[0].ravel(), x.mean(axis=1).astype(np.int64))),
                  np.concatenate((grid[1].ravel(), z.mean(axis=1).astype(np.int64))))
        new, old = after.segments[index], before.segments[index]
        depth = stacked_surfaces(new.vertices[new.indices], *places)
        if depth > MAX_STACKED and depth > stacked_surfaces(old.vertices[old.indices], *places):
            raise MergeError(f'{depth} surfaces would lie above one another in one place; the game has room for {MAX_STACKED}. '
                             'Use a model with fewer layers, or move it off other geometry')
    runtime = runtime_track(after)  # Track memory, collision links and planes.
    if any(np.any(np.linalg.norm(s.planes[:, :3], axis=1) < .5) for i, s in enumerate(runtime.segments) if i in added
           ) and not any(np.any(np.linalg.norm(s.planes[:, :3], axis=1) < .5) for s in runtime_track(before).segments):
        raise MergeError('A folded edge would have no collision direction')


# The merge --------------------------------------------------------------------------------------

def merge_props(raw: bytes, props: Sequence[Prop], refs: Sequence[TextureReference],
                scrolled: Collection[int] = ()) -> MergeResult:
    """The track with every prop's triangles added. `scrolled`: texture slots a texture scroller moves."""
    model = LevelModel.from_bytes(raw)
    if not props:
        return MergeResult(raw, {}, {}, {}, len(model.textures), 0, ())
    slots = _Slots(model, scrolled)
    header = struct.unpack_from('>I', raw, 4)[0]
    # Void drawing (tracks.c:750) fills the ground below every one-sided face it cuts, which would put
    # a dark wall under a floating prop; faces drawn from both sides are left out of it.
    void = any(raw[header + s.index * SEGMENT_SIZE + VOID_BYTE] & VOID_BIT for s in model.segments)
    by_segment: dict[int, list[_Piece]] = {}
    faces: dict[Key, int] = {}
    owners: dict[Key, tuple[int, ...]] = {}
    notes: list[str] = []
    for prop in props:
        try:
            found = _pieces(prop, model, slots, refs, void)
        except MergeError as error:
            raise MergeError(f'{prop.name} (map {prop.key[0]}, object {prop.key[1]}): {error}') from error
        for index, pieces in found.items():
            by_segment.setdefault(index, []).extend(pieces)
        faces[prop.key] = sum(map(len, found.values()))
        owners[prop.key] = tuple(sorted(found))
        if any(b.flags & ENVMAP for b in prop.model.mesh.segments[0].batches):
            notes.append(f'{prop.name}: its shiny parts keep one fixed reflection as part of a track.')
    data = bytearray(raw)
    edits: list[_Splice] = []
    batch_map: dict[int, tuple[int, ...]] = {}
    boxes = struct.unpack_from('>I', raw, 8)[0]
    added: dict[int, np.ndarray] = {}
    for index, pieces in sorted(by_segment.items()):
        points = added[index] = np.array([p.points for p in pieces], np.int64)
        box = struct.unpack_from('>6h', raw, boxes + 12 * index)
        struct.pack_into('>6h', data, boxes + 12 * index, *np.minimum(box[:3], points.min(axis=(0, 1))).tolist(),
                         *np.maximum(box[3:], points.max(axis=(0, 1))).tolist())
        arrays, batch_map[index] = _segment_edits(model, data, index, pieces)
        edits.extend(arrays)
    animated = sum(1 for pieces in by_segment.values() for m in {p.material for p in pieces} if m.flags & TEX_ANIM)
    if animated:  # numberOfAnimatedTextures: texture animation only runs when it is not zero.
        struct.pack_into('>h', data, 0x1E, struct.unpack_from('>h', raw, 0x1E)[0] + animated)
    new_textures = slots.textures[len(model.textures):]
    if new_textures:
        start = struct.unpack_from('>I', raw)[0]
        table = b''.join(struct.pack('>IBBBb', t.texture_id, t.width, t.height, t.format, t.surface_type) for t in slots.textures)
        edits.append(_Splice(start, 8 * len(model.textures), table))
        struct.pack_into('>h', data, 0x18, len(slots.textures))
    result = _splice(data, edits)
    result = _widen_visibility(result, owners.values())
    merged = LevelModel.from_bytes(result, model_id=model.model_id)
    try:
        _check(model, merged, added)
    except MergeError:
        raise
    except ValueError as error:  # Track memory and collision limits.
        raise MergeError(f'{error}. Merge fewer props or use simpler models') from error
    return MergeResult(result, faces, owners, batch_map, len(model.textures), len(new_textures), tuple(dict.fromkeys(notes)))


def _widen_visibility(raw: bytes, groups: Iterable[tuple[int, ...]]) -> bytes:
    """Where one part of a prop can be seen, its other parts are drawn too, so it never shows half."""
    layout = visibility_layout(raw)
    if layout is None or len(set(layout.offsets)) != len(layout.offsets):
        return raw
    before = read_visibility(raw)
    rows = before.copy()
    for group in set(groups):
        if len(group) > 1:
            rows[np.ix_(rows[:, list(group)].any(axis=1), list(group))] = True
    return raw if np.array_equal(rows, before) else write_visibility(raw, rows)
