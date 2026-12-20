"""Single-segment OBJ compiler, without GUI/OpenGL dependencies.

Local sources: structs.h:601–763, f3ddkr.h:161–173, collision.h:7,
tracks.c:1741–1764,1885–1980,2832–3222; hasm/collision.c:120–178.
All new faces have a base plane; neighbors use geometric directed edges. One
segment needs no BSP, and its visibility row contains just the self bit.
"""
from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
import math
from pathlib import Path
import re
import struct

import numpy as np

from src.core.geometry import TRACK_HEAP, collision_base_planes, verify_geometry_stream
from src.core.level_model import LevelModel, TextureInfo, BATCH_STRUCT
from src.core.materials import (CARRIED_BATCH_FLAGS, DECAL, HELPER_BATCH_FLAGS, NO_COLLISION, TEX_ANIM, WATER,
    TextureReference, SURFACES, BACKFACE_DRAW, PULSING_LIGHTS, UNTEXTURED, VERTEX_ALPHA, batch_misc_data, collidable_batch, material_base_name,
    material_flags, material_two_sided, renders_opaque)
from src.core.minimap import MINIMAP_FIELDS, SpriteReference, validate_minimap_edit
from src.core.obj_units import GAME_UNITS_PER_OBJ_UNIT
from src.core.track_rebuild import RuntimeTrack, runtime_track
from src.core.render_batches import MAX_BATCH_VERTICES, MAX_BATCH_FACES, ENCODED_BATCH_VERTICES

MAX_OBJ_BYTES = 4*1024*1024
MAX_OBJ_VERTICES = 20000
MAX_FACES = 499  # collision.h:500 slots, including the segment marker.
# Faces one spatial cell may hold when its collision queries are checked through
# the game's 8x8 segment grid (track_segments). The densest stock segment holds
# 2,061 faces (model 37); per-segment loops (floor height, shadows) stay within
# that precedent.
MAX_DENSE_CELL_FACES = 2000
# Bump when compiler output changes. Projects record the version that made each
# imported baseline; older baselines that are no longer canonical are then
# checked structurally instead of byte-for-byte (see track_segments).
# 2: whole-repeat UV wrapping, relaxed collision topology, dropped degenerate faces.
# 3: decals last, one water level per segment, void segment flags.
# 4: per-face double-sided flag from _twosided material names.
# 5: waves (segment hasWaves) on the stock wave grid.
# 6: vertex alpha, untextured batches, pulsing lights / animation sub-frame /
#    start frame, original batch order, clip attributes, water batch first
#    vertices, stock grid origin, stricter wet-floor check.
COMPILER_VERSION = 6


class ImportError(ValueError):
    """Invalid or unsupported small-track geometry; no project has been changed."""


class CapacityError(ImportError):
    """A per-segment game limit; the spatial compiler retries smaller cells."""


@dataclass(frozen=True)
class ObjCorner:
    vertex: int
    uv: int | None


@dataclass(frozen=True)
class ObjFace:
    corners: tuple[ObjCorner, ObjCorner, ObjCorner]
    material: str
    group: int = 0  # Counts 'g'/'o' statements; the exporter writes one group per segment.


@dataclass(frozen=True)
class ObjMesh:
    vertices: tuple[tuple[float, float, float], ...]
    colors: tuple[tuple[float, float, float, float], ...]
    uvs: tuple[tuple[float, float], ...]
    faces: tuple[ObjFace, ...]
    skipped_faces: int = 0  # Zero-area polygons dropped while parsing.

    @property
    def materials(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(face.material for face in self.faces))


@dataclass(frozen=True)
class ImportOptions:
    """Convert OBJ units once to game units, then add a game-space offset."""

    scale: float = GAME_UNITS_PER_OBJ_UNIT
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    reverse_winding: bool = False
    double_sided: bool = False


@dataclass(frozen=True)
class CompiledTrack:
    raw: bytes
    faces: int
    vertices: int
    batches: int
    shared_edges: int
    boundary_edges: int
    runtime_bytes: int
    packed_bytes: int
    # Non-blocking compiler findings (dropped faces, unlinked edges, ...).
    notes: tuple[str, ...] = field(default=(), kw_only=True)

    def notes_text(self) -> str:
        return ''.join(f'\nNote: {note}' for note in self.notes)

    def to_text(self) -> str:
        return (f'{self.faces} triangles · {self.vertices} stored vertices · {self.batches} batches\n'
                f'{self.shared_edges} shared collision edges · {self.boundary_edges} boundary edges\n'
                f'One visible segment; BSP is empty. Collision candidates: {self.faces+1}/500.\n'
                f'Track heap: {self.runtime_bytes:,}/{TRACK_HEAP:,} B · compressed: {self.packed_bytes:,} B\n'
                'Existing objects, checkpoints, minimap artwork and level settings are retained.'
                + self.notes_text())


def _numbers(values: Sequence[str], line: int) -> tuple[float, ...]:
    try:
        result = tuple(float(v) for v in values)
    except ValueError as error:
        raise ImportError(f'Line {line}: expected numeric OBJ values') from error
    if not all(math.isfinite(v) for v in result):
        raise ImportError(f'Line {line}: OBJ values must be finite')
    return result


def parse_obj(text: str, *, max_faces: int = MAX_FACES) -> ObjMesh:
    if len(text.encode('utf-8')) > MAX_OBJ_BYTES:
        raise ImportError('OBJ exceeds the 4 MiB small-track limit')
    vertices: list[tuple[float, float, float]] = []
    colors: list[tuple[float, float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    normals = 0
    faces: list[ObjFace] = []
    skipped = 0
    material = '(default)'
    group = 0

    def index(value: str, count: int, line: int) -> int:
        try:
            i = int(value)
        except ValueError as error:
            raise ImportError(f'Line {line}: invalid OBJ index') from error
        target = i-1 if i > 0 else count+i
        if i == 0 or not 0 <= target < count:
            raise ImportError(f'Line {line}: OBJ index outside defined data')
        return target

    for line, raw in enumerate(text.splitlines(), 1):
        parts = raw.partition('#')[0].split()
        if not parts:
            continue
        kind, values = parts[0], parts[1:]
        if kind == 'v':
            v = _numbers(values, line)
            if len(v) not in (3,4,6,7):
                raise ImportError(f'Line {line}: vertex needs XYZ, optional W, or RGB/RGBA')
            xyz = v[:3]
            if len(v) == 4:
                if v[3] == 0:
                    raise ImportError(f'Line {line}: homogeneous W cannot be zero')
                xyz = tuple(x/v[3] for x in xyz)
                if not all(math.isfinite(x) for x in xyz):
                    raise ImportError(f'Line {line}: homogeneous vertex overflow')
            color = (*v[3:6], v[6] if len(v) == 7 else 1.0) if len(v) >= 6 else (1.,1.,1.,1.)
            if any(c < 0 or c > 1 for c in color):
                raise ImportError(f'Line {line}: vertex colors must be in 0..1')
            vertices.append(xyz)
            colors.append(color)
            if len(vertices) > MAX_OBJ_VERTICES:
                raise ImportError('OBJ has too many input vertices for the small-track importer')
        elif kind == 'vt':
            v = _numbers(values,line)
            if len(v) not in (2,3):
                raise ImportError(f'Line {line}: texture coordinates need U,V')
            uvs.append(v[:2])
        elif kind == 'vn':
            if len(_numbers(values,line)) != 3:
                raise ImportError(f'Line {line}: normal needs XYZ')
            normals += 1
        elif kind == 'usemtl':
            if not values:
                raise ImportError(f'Line {line}: missing material name')
            material = ' '.join(values)
        elif kind == 'f':
            if not 3 <= len(values) <= 64:
                raise ImportError(f'Line {line}: face needs 3..64 corners')
            corners: list[ObjCorner] = []
            for value in values:
                fields = value.split('/')
                if not 1 <= len(fields) <= 3:
                    raise ImportError(f'Line {line}: invalid face corner')
                vi = index(fields[0],len(vertices),line)
                ti = index(fields[1],len(uvs),line) if len(fields)>1 and fields[1] else None
                if len(fields)>2 and fields[2]:
                    index(fields[2],normals,line)
                corners.append(ObjCorner(vi,ti))
            points = np.asarray([vertices[c.vertex] for c in corners],np.float64)
            extent = float(np.max(np.ptp(points,axis=0)))
            normal = np.cross(points,np.roll(points,-1,axis=0)).sum(axis=0)
            magnitude = float(np.linalg.norm(normal))
            if not math.isfinite(magnitude):
                raise ImportError(f'Line {line}: degenerate face')
            if magnitude <= max(extent*extent,1)*1e-12:
                # Zero-area faces draw nothing and have no collision plane. Stock
                # tracks contain some; drop them instead of refusing the mesh.
                skipped += 1
                continue
            if len(corners)>3:
                n = normal/magnitude
                if np.max(np.abs((points-points[0])@n)) > max(extent,1)*1e-6:
                    raise ImportError(f'Line {line}: triangulate nonplanar polygons before import')
                xy = np.delete(points,int(np.argmax(np.abs(n))),axis=1)
                edges = np.roll(xy,-1,axis=0)-xy
                following = np.roll(edges,-1,axis=0)
                cross = edges[:,0]*following[:,1]-edges[:,1]*following[:,0]
                if not (np.all(cross > 1e-12) or np.all(cross < -1e-12)):
                    raise ImportError(f'Line {line}: triangulate concave/collinear polygons before import')
            for j in range(1,len(corners)-1):
                faces.append(ObjFace((corners[0],corners[j],corners[j+1]),material,group))
            if len(faces)>max_faces:
                raise ImportError(f'This import mode supports at most {max_faces:,} input triangles')
        elif kind in ('o','g'):
            group += 1
        elif kind not in ('s','mtllib'):
            raise ImportError(f'Line {line}: unsupported OBJ statement {kind!r}')
    if not faces:
        raise ImportError('OBJ has no triangle faces' + (f' ({skipped} zero-area face(s) dropped)' if skipped else ''))
    return ObjMesh(tuple(vertices),tuple(colors),tuple(uvs),tuple(faces),skipped)


def read_obj(path: Path, *, max_faces: int = MAX_FACES) -> ObjMesh:
    if path.stat().st_size > MAX_OBJ_BYTES:
        raise ImportError('OBJ exceeds the 4 MiB small-track limit')
    with path.open('rb') as stream:
        data = stream.read(MAX_OBJ_BYTES+1)
    if len(data)>MAX_OBJ_BYTES:
        raise ImportError('OBJ exceeds the 4 MiB small-track limit')
    try:
        return parse_obj(data.decode('utf-8-sig'), max_faces=max_faces)
    except UnicodeDecodeError as error:
        raise ImportError('OBJ must be UTF-8 text') from error


TEXTURE_NAME = re.compile(r'texture_(\d+)_frame_(\d+)')


def texture_name(name: str) -> tuple[int, int] | None:
    """Texture ID and frame from the exporter's texture_N_frame_M names
    (also with a _flags_<hex> or Blender .NNN suffix)."""
    match = TEXTURE_NAME.fullmatch(material_base_name(name))
    return (int(match[1]), int(match[2])) if match else None


def matched_materials(mesh: ObjMesh, model: LevelModel) -> dict[str,int]:
    """Materials whose names name an existing slot (slot_N, texture_N_frame_M)."""
    result: dict[str,int] = {}
    for name in mesh.materials:
        slot = re.fullmatch(r'(?:texture_)?slot_(\d+)',material_base_name(name))
        texture = texture_name(name)
        if slot and int(slot[1]) < len(model.textures):
            result[name] = int(slot[1])
        elif texture:
            found = next((i for i,t in enumerate(model.textures) if t.texture_id == texture[0]),None)
            if found is not None:
                result[name] = found
    return result


def default_materials(mesh: ObjMesh, model: LevelModel) -> dict[str,int]:
    """Matched slots; untextured materials (as the exporter names them) stay
    untextured; slot 0 for any other material that names no slot."""
    matched = matched_materials(mesh, model)
    return {name: UNTEXTURED if material_base_name(name) == 'untextured' else matched.get(name, 0)
            for name in mesh.materials}


@lru_cache(maxsize=64)
def pulse_allowed(template: bytes) -> bool:
    """Pulsing-light batches read the level header's pulse data (render_level_segment);
    the original track using them shows that its levels have it."""
    return any(b.flags & PULSING_LIGHTS for s in LevelModel.from_bytes(template).segments for b in s.batches)


def carried_flags(template: bytes) -> int:
    return CARRIED_BATCH_FLAGS & ~(0 if pulse_allowed(template) else PULSING_LIGHTS)


@dataclass(frozen=True)
class CollisionTopology:
    facets: np.ndarray
    shared: int      # Edges linked to exactly one neighbour.
    boundary: int    # Open edges (one face).
    unlinked: int    # Shared edges left without a neighbour (see collision_topology).
    duplicates: int  # Faces repeating another face's three corners.

    def notes(self) -> tuple[str, ...]:
        result = []
        if self.duplicates:
            result.append(f'{self.duplicates} face(s) repeat another face’s corners (for example a two-sided wall); '
                          'they keep their own collision but are not linked to each other.')
        if self.unlinked:
            result.append(f'{self.unlinked} edge(s) are shared by more than two faces, by duplicate faces, by faces '
                          'with opposite winding or by faces folded flat against each other. Those edges collide as '
                          'open edges. Check face orientation if a wall or road edge feels wrong in-game.')
        return tuple(result)


def collision_topology(points: np.ndarray, collidable: Sequence[bool] | None = None) -> CollisionTopology:
    """Face-neighbour graph from welded integer XYZ edges.

    The game needs at most one neighbour per edge (tracks.c:3135 onwards builds
    an edge plane from the two face normals). An edge is linked only when exactly
    two different faces share it with opposite directions. Edges shared by three
    or more faces, by a face and its duplicate, by two faces with the same
    direction (inconsistent winding) or by two faces folded flat against each
    other (back-to-back) link each face to itself, as open edges do; linking
    them would give degenerate or arbitrary edge planes.

    Faces marked not collidable (No collision batches) are never candidates, so
    they take no part: they link to themselves and leave their neighbours' edges
    open, as at a mesh border.
    """
    count = len(points)
    facets = np.repeat(np.arange(count,dtype=np.uint16)[:,None],4,axis=1)
    edges: dict[tuple, list[tuple[int,int,tuple,tuple]]] = {}
    keys: list[tuple] = []
    seen: set[tuple] = set()
    duplicates = 0
    for face, tri in enumerate(points):
        vertices = [tuple(map(int,p)) for p in tri]
        if len(set(vertices)) != 3:
            raise ImportError('Collapsed triangle after coordinate quantization')
        key = tuple(sorted(vertices))
        if collidable is not None and not collidable[face]:
            keys.append(key)
            continue
        duplicates += key in seen
        seen.add(key)
        keys.append(key)
        for i,a in enumerate(vertices):
            b = vertices[(i+1)%3]
            edges.setdefault(tuple(sorted((a,b))),[]).append((face,i,a,b))
    boundary = unlinked = 0
    pairs = []
    for rows in edges.values():
        if len(rows)==1:
            boundary += 1
            continue
        if len(rows)==2:
            a,b = rows
            if a[2] == b[3] and a[3] == b[2] and keys[a[0]] != keys[b[0]]:
                pairs.append((a,b))
                continue
        unlinked += 1
    if pairs:
        # The runtime builds one edge plane per linked pair from the
        # lower-numbered face's edge and the sum of both face normals
        # (track_rebuild.runtime_track, tracks.c). Faces folded flat give
        # no plane, so they stay unlinked.
        base = collision_base_planes(points)
        first = np.asarray([p[0][2] for p in pairs],np.float32)
        second = np.asarray([p[0][3] for p in pairs],np.float32)
        normal = base[[p[0][0] for p in pairs],:3]+base[[p[1][0] for p in pairs],:3]
        third = normal*np.float32(10)+first
        planes = collision_base_planes(np.stack((first,second,third),axis=1))
        usable = np.linalg.norm(planes[:,:3],axis=1) >= .5
    shared = 0
    for (a,b),ok in zip(pairs,usable if pairs else ()):
        if not ok:
            unlinked += 1
            continue
        facets[a[0],a[1]+1] = b[0]
        facets[b[0],b[1]+1] = a[0]
        shared += 1
    return CollisionTopology(facets,shared,boundary,unlinked,duplicates)


def collision_facets(points: np.ndarray, collidable: Sequence[bool] | None = None) -> tuple[np.ndarray,int,int]:
    """Facet rows, linked edges and open edges (unlinked shared edges count as open)."""
    topology = collision_topology(points, collidable)
    return topology.facets,topology.shared,topology.boundary+topology.unlinked


def collapsed_faces(points: np.ndarray) -> np.ndarray:
    """Mask of triangles with no area after signed16 rounding."""
    if not len(points):
        return np.zeros(0,bool)
    return np.linalg.norm(collision_base_planes(points)[:,:3],axis=1) < .5


def wrap_uvs(texels: Sequence[tuple[float,float]], width: int, height: int,
             clamp_u: bool, clamp_v: bool) -> list[int]:
    """s10.5 UVs for one triangle, minus whole texture repeats on wrapping axes.

    Corners are texel coordinates (u*width, (1-v)*height). Wrapping textures
    repeat every width/height texels, so subtracting whole repeats keeps the
    image but lets ordinary tiling (u 0→100) fit signed s10.5 storage.
    A triangle that already fits is stored unchanged; otherwise it moves to
    start in the first repeat or, for very wide spans, to centre on zero.
    Clamped axes keep absolute values.
    """
    def axis(values: list[int], period: int, clamp: bool) -> list[int]:
        if clamp or period <= 0 or (min(values) >= -32768 and max(values) <= 32767):
            return values
        low,high = min(values),max(values)
        for k in (low//period, round((low+high)/2/period)):
            if low-k*period >= -32768 and high-k*period <= 32767:
                return [v-k*period for v in values]
        return values  # Too wide for any shift; the caller refuses it.
    us = axis([int(round(u*32)) for u,_ in texels], width*32, clamp_u)
    vs = axis([int(round(v*32)) for _,v in texels], height*32, clamp_v)
    return [value for pair in zip(us,vs) for value in pair]


VOID_SEGMENT = 2  # LevelModelSegment 0x3C bit read by the void renderer (tracks.c:571).


def void_boxes(template: bytes) -> tuple[tuple[int,int,int,int],...]:
    """XZ boxes (x1,z1,x2,z2) of the stock segments flagged for the void renderer.

    Levels with useVoid fill everything a slice 250 units ahead of the camera
    does not cross with collidable geometry or a flagged segment box. Stock
    tracks flag the segments around their non-collidable seas."""
    model = LevelModel.from_bytes(template)
    pointer = struct.unpack_from('>I',template,4)[0]
    return tuple((int(s.bounds.minimum[0]),int(s.bounds.minimum[2]),int(s.bounds.maximum[0]),int(s.bounds.maximum[2]))
                 for s in model.segments if struct.unpack_from('>I',template,pointer+s.index*0x44+0x3C)[0] & VOID_SEGMENT)


def void_flag(bounds: Sequence[int], boxes: Sequence[tuple[int,int,int,int]]) -> int:
    """VOID_SEGMENT when an imported segment box (x1,y1,z1,x2,y2,z2) overlaps a
    flagged stock box, so void coverage is never smaller than the original's."""
    x1,_,z1,x2,_,z2 = bounds
    return VOID_SEGMENT if any(min(x2,b[2])>max(x1,b[0]) and min(z2,b[3])>max(z1,b[1]) for b in boxes) else 0


# Waves (waves.c). In single player the game skips the Water batches of segments
# with hasWaves (0x2B) near the camera and draws its own animated surface after
# every other see-through face (render_level_segment, waves_render). The tile
# size and origin come from the box of the first segment holding a Water batch
# with WAVE_REFERENCE (func_800BBE08); each segment maps to the tile at its box
# corner plus 8 units (func_800BBF78), at the height of its last Water batch
# with WAVE_LEVEL. 25 stock tracks use waves.
WAVE_REFERENCE, WAVE_LEVEL, HAS_WAVES = 0x1000000, 0x400000, 0xFF


@dataclass(frozen=True)
class WaveGrid:
    size_x: int
    size_z: int
    origin: tuple[int,int]
    tiles: frozenset[tuple[int,int]]  # Stock tiles whose segment has hasWaves.


def wave_tiles(boxes: Sequence[Sequence[int]], flags: Sequence[Sequence[int]], waves: Sequence[int]
               ) -> tuple[WaveGrid,tuple[tuple[int,int],...]] | None:
    """The game's wave tiles: the grid, and each segment's tile (func_800BBE08/
    func_800BBF78). None when no segment has a Water + WAVE_REFERENCE batch."""
    mask = WAVE_REFERENCE | WATER | 0x100
    ref = next((i for i,f in enumerate(flags) if any(b & mask == WAVE_REFERENCE | WATER for b in f)),None)
    if ref is None:
        return None
    dx,dz = boxes[ref][3]-boxes[ref][0],boxes[ref][5]-boxes[ref][2]
    if dx <= 0 or dz <= 0:
        return None
    px,pz = boxes[ref][0],boxes[ref][2]
    low_x,low_z = min(b[0] for b in boxes),min(b[2] for b in boxes)
    while low_x < px: px -= dx
    while low_z < pz: pz -= dz
    tiles = tuple(((b[0]-px+8)//dx,(b[2]-pz+8)//dz) for b in boxes)
    return WaveGrid(dx,dz,(px,pz),frozenset(t for t,w in zip(tiles,waves) if w)),tiles


def wave_grid(template: bytes) -> WaveGrid | None:
    """The stock track's wave grid, or None when the track has no waves."""
    model = LevelModel.from_bytes(template)
    pointer = struct.unpack_from('>I',template,4)[0]
    waves = [template[pointer+s.index*0x44+0x2B] for s in model.segments]
    if not any(waves):
        return None
    boxes = [tuple(int(v) for v in (*s.bounds.minimum,*s.bounds.maximum)) for s in model.segments]
    found = wave_tiles(boxes,[[b.flags for b in s.batches] for s in model.segments],waves)
    return found[0] if found else None


def _assemble(template: bytes, textures: tuple[TextureInfo,...], vertices: Sequence[tuple[int,...]],
              triangles: Sequence[tuple[int,...]], batches: Sequence[tuple[int,...]], opaque: int,
              bounds: tuple[int,...], facets: np.ndarray, void: int = 0) -> bytes:
    """Canonical zero-padded serialized layout, with source runtime members zeroed."""
    output = bytearray(template[:0x4C])
    def append(data: bytes) -> int:
        output.extend(bytes((-len(output)) % 16))
        pointer = len(output)
        output.extend(data)
        return pointer
    texture_pointer = append(b''.join(struct.pack('>IBBBb',t.texture_id,t.width,t.height,t.format,t.surface_type) for t in textures))
    segment_pointer = append(bytes(0x44))
    vertex_pointer = append(b''.join(struct.pack('>hhhBBBB',*v) for v in vertices))
    face_pointer = append(b''.join(struct.pack('>BBBBhhhhhh',*t) for t in triangles))
    terminal = (0,0,len(vertices),len(triangles),255,0,0)
    batch_pointer = append(b''.join(BATCH_STRUCT.pack(*b) for b in (*batches,terminal)))
    facet_pointer = append(facets.astype('>u2').tobytes())
    box_pointer = append(struct.pack('>6h',*bounds))
    pvs_pointer = append(b'\x01')
    empty_pointer = append(b'')
    struct.pack_into('>6I',output,0,texture_pointer,segment_pointer,box_pointer,empty_pointer,pvs_pointer,empty_pointer)
    # numberOfAnimatedTextures (0x1E): track_tex_anim runs only when it is nonzero.
    struct.pack_into('>4h',output,0x18,len(textures),1,0,sum(1 for b in batches if b[6]&TEX_ANIM))
    struct.pack_into('>I',output,segment_pointer+0x3C,void)
    x0,y0,z0,x1,y1,z1 = bounds
    struct.pack_into('>6h',output,0x3C,x0,x1,y0,y1,z0,z1)
    struct.pack_into('>i',output,0x48,len(output))
    struct.pack_into('>7I',output,segment_pointer,vertex_pointer,face_pointer,0,batch_pointer,0,facet_pointer,0)
    struct.pack_into('>3h',output,segment_pointer+0x1C,len(vertices),len(triangles),len(batches))
    output[segment_pointer+0x40] = opaque
    return bytes(output)


def _bounds(template: LevelModel, points: np.ndarray) -> tuple[int,...]:
    lower = np.minimum(points.min(axis=(0,1))-1,np.asarray(template.stored_bounds.minimum)).astype(np.int64)
    upper = np.maximum(points.max(axis=(0,1))+1,np.asarray(template.stored_bounds.maximum)).astype(np.int64)
    lower[1] = max(-32768,min(int(lower[1]),int(points[:,:,1].min())-1000))
    upper[1] = min(32767,max(int(upper[1]),int(points[:,:,1].max())+1000))
    if np.any(lower < -32768) or np.any(upper > 32767):
        raise ImportError('Geometry leaves no signed16 room for track bounds')
    for axis in (0,2):
        if lower[axis]+8*(((upper[axis]-lower[axis]) >> 3)+1) > 32767:
            raise ImportError('Track bounds would overflow the game collision grid')
    return tuple(map(int,(*lower,*upper)))


def start_offset(named: tuple[int,int] | None, flags: int, texture_id: int | None,
                 refs: Sequence[TextureReference]) -> int:
    """texOffset for an animated batch: the start frame its texture_N_frame_M
    name gives (two stock tracks start mid-animation), as frame << 2."""
    if not flags & TEX_ANIM or named is None or texture_id is None or named[0] != texture_id:
        return 0
    frame = named[1]
    return frame << 2 if 0 < frame < refs[texture_id].header.frame_count and frame << 2 <= 0xFF else 0


def valid_start(offset: int, flags: int, texture_id: int | None, refs: Sequence[TextureReference]) -> bool:
    return offset == 0 or (bool(flags & TEX_ANIM) and texture_id is not None and offset & 3 == 0
                           and offset <= 0xFF and offset >> 2 < refs[texture_id].header.frame_count)


def set_water_levels(vertices: list, triangles: list, batches: Sequence[tuple[int,...]],
                     preferred: Sequence[int] = ()) -> None:
    """Choose each Water batch's first vertex, in place.

    The game's water level for a segment is the highest first-vertex Y over
    its Water batches (func_8002C71C), so a batch that starts on a high vertex
    of sloped water (a river) floods the floor below it. The target level is
    the first of `preferred` that a Water vertex has exactly (the original
    segment's level, when its water is here), else the first Water batch's
    own first vertex; every Water batch then starts on its highest vertex at or
    below that target (its lowest vertex when it has none)."""
    water = [i for i,b in enumerate(batches) if b[6] & WATER]
    if not water:
        return
    ends = [b[2] for b in batches[1:]]+[len(vertices)]
    face_ends = [b[3] for b in batches[1:]]+[len(triangles)]
    heights = {int(vertices[v][1]) for i in water for v in range(batches[i][2],ends[i])}
    target = next((int(l) for l in preferred if int(l) in heights),int(vertices[batches[water[0]][2]][1]))
    for i in water:
        start,end = batches[i][2],ends[i]
        ys = [int(vertices[v][1]) for v in range(start,end)]
        below = [k for k,y in enumerate(ys) if y <= target]
        k = max(below,key=lambda k:(ys[k],-k)) if below else min(range(len(ys)),key=lambda k:(ys[k],k))
        if k == 0:
            continue
        vertices[start],vertices[start+k] = vertices[start+k],vertices[start]
        swap = {0:k,k:0}
        for f in range(batches[i][3],face_ends[i]):
            t = triangles[f]
            triangles[f] = (t[0],*(swap.get(j,j) for j in t[1:4]),*t[4:])


def batch_order(groups: Sequence[Sequence[Hashable]]) -> dict[Hashable,int]:
    """One draw order for batch keys, from the order they appear in within each
    group (the exporter writes one group per original segment, in batch order).

    a precedes b where more groups draw a first; a topological sort keeps every
    order the original never contradicts, and earlier first appearance breaks
    ties and cycles. A mesh without groups keeps its first-appearance order."""
    first: dict[Hashable,int] = {}
    votes: dict[tuple[Hashable,Hashable],int] = {}
    for seq in groups:
        seen = list(dict.fromkeys(seq))
        for k in seen:
            first.setdefault(k,len(first))
        for i,a in enumerate(seen):
            for b in seen[i+1:]:
                votes[a,b] = votes.get((a,b),0)+1
    nodes = sorted(first,key=first.__getitem__)
    before = {k:{a for a in nodes if votes.get((a,k),0) > votes.get((k,a),0)} for k in nodes}
    order: dict[Hashable,int] = {}
    remaining = list(nodes)
    while remaining:
        ready = [k for k in remaining if not before[k]-order.keys()]
        pick = ready[0] if ready else min(remaining,key=lambda k:(len(before[k]-order.keys()),first[k]))
        order[pick] = len(order)
        remaining.remove(pick)
    return order


def compile_obj(mesh: ObjMesh, template: bytes, refs: Sequence[TextureReference],
                materials: Mapping[str,int], options: ImportOptions = ImportOptions(),
                *, appearance: bytes | None = None, flags: Mapping[str,int] | None = None,
                order: Mapping[tuple[int,int],int] | None = None, water_levels: Sequence[int] = (),
                starts: Mapping[str,tuple[int,int]] | None = None, _staging: bool = False) -> CompiledTrack:
    """flags maps material names to batch flags; by default they come from
    the names' _flags_<hex> suffix (material_flags). water_levels: preferred
    water levels (set_water_levels)."""
    model = LevelModel.from_bytes(template)
    current = LevelModel.from_bytes(appearance or template)
    if not model.textures or len(model.textures)>255:
        raise ImportError('Target must have 1..255 existing texture slots')
    if len(current.textures) != len(model.textures):
        raise ImportError('Appearance must retain the target texture slot count')
    # Staged spatial cells are checked by the spatial compiler's own rules.
    if not 1 <= len(mesh.faces) <= (MAX_DENSE_CELL_FACES if _staging else MAX_FACES):
        raise ImportError('Small-track import needs 1..499 triangles')
    if not math.isfinite(options.scale) or options.scale <= 0 or len(options.offset)!=3 or not all(math.isfinite(v) for v in options.offset):
        raise ImportError('Scale must be positive and transforms finite')
    positions = np.rint(np.asarray(mesh.vertices,np.float64)*options.scale+np.asarray(options.offset))
    if not np.isfinite(positions).all() or np.any(positions < -32768) or np.any(positions > 32767):
        raise ImportError('Transformed OBJ coordinates exceed signed16 storage')
    records: list[tuple[int,int,int,tuple[int,...],tuple[int,...],int,int]] = []
    collapsed = unseen = 0
    carried = CARRIED_BATCH_FLAGS if flags is not None else carried_flags(template)
    # Batches keep the order their materials first appear in, as the exporter
    # writes the original's batches; see-through batches blend in that order.
    first: dict[tuple[int,int],int] = {}
    grouped: dict[int,list[tuple[int,int]]] = {}
    for face in mesh.faces:
        batch_flags = (flags.get(face.material,0) if flags is not None else material_flags(face.material)) & carried
        if batch_flags & HELPER_BATCH_FLAGS == HELPER_BATCH_FLAGS:
            unseen += 1  # Hidden and no collision: the game never uses it.
            continue
        slot = materials.get(face.material)
        if type(slot) is not int or not (0 <= slot < len(model.textures) or slot == UNTEXTURED):
            raise ImportError(f'Choose an existing texture slot for material {face.material!r}')
        if slot == UNTEXTURED:
            h = None
            translucent = False
        else:
            info = current.textures[slot]
            if not 0 <= info.texture_id < len(refs):
                raise ImportError('Texture ID outside the ROM table')
            h = refs[info.texture_id].header
            translucent = refs[info.texture_id].translucent
        corners = tuple(reversed(face.corners)) if options.reverse_winding else face.corners
        face_points = positions[[c.vertex for c in corners]]
        if collapsed_faces(face_points[None])[0]:
            collapsed += 1  # Smaller than one game unit after rounding.
            continue
        face_normal = np.cross(face_points[1]-face_points[0],face_points[2]-face_points[0])
        axes = [i for i in range(3) if i != int(np.argmax(np.abs(face_normal)))]
        uv_lower = face_points[:,axes].min(axis=0)
        uv_extent = np.maximum(np.ptp(face_points[:,axes],axis=0),1)
        verts: list[tuple[int,...]] = []
        texels: list[tuple[float,float]] = []
        for c in corners:
            color = vertex_color(mesh.colors[c.vertex])
            point = tuple(map(int,positions[c.vertex]))
            verts.append((*point,*color))
            if h is not None:
                pair = mesh.uvs[c.uv] if c.uv is not None else tuple((np.asarray(point)[axes]-uv_lower)/uv_extent)
                texels.append((pair[0]*h.width,(1-pair[1])*h.height))
        uv = wrap_uvs(texels,h.width,h.height,h.clamp_u,h.clamp_v) if h is not None else (0,)*6
        if any(v < -32768 or v > 32767 for v in uv):
            raise ImportError('UVs exceed signed s10.5 storage. Whole texture repeats are already removed for '
                              'wrapping textures, so one triangle spans too many repeats (or uses a clamped '
                              'texture far outside 0..1). Split large faces or reduce UV tiling.')
        # Second-pass (non-opaque) batches follow the opaque ones (render_level_segment).
        face_flags = BACKFACE_DRAW if options.double_sided or material_two_sided(face.material) else 0
        if any(v[6] < 255 for v in verts):
            batch_flags |= VERTEX_ALPHA  # The game reads vertex alpha only in these batches.
        first.setdefault((slot,batch_flags),len(first))
        grouped.setdefault(face.group,[]).append((slot,batch_flags))
        named = starts.get(face.material) if starts is not None else texture_name(face.material)
        start = start_offset(named,batch_flags,info.texture_id if h is not None else None,refs)
        records.append((int(not renders_opaque(translucent,batch_flags)),slot,batch_flags,
                        tuple(verts),tuple(uv),face_flags,start))
    if not records:
        raise ImportError('Every triangle collapses after rounding to game units; check the import scale')
    # Decals draw over surfaces already in the depth buffer, so they follow every
    # other first-pass batch, as in all 55 stock tracks.
    if order is None:
        order = batch_order(list(grouped.values()))
    records.sort(key=lambda r:(r[0],bool(r[2]&DECAL),order.get((r[1],r[2]),len(order)+first[r[1],r[2]])))
    vertices: list[tuple[int,...]] = []
    triangles: list[tuple[int,...]] = []
    batches: list[tuple[int,...]] = []
    batch_vertices: dict[tuple[int,...],int] = {}
    active: tuple[int,int,int] = (-1,-1,-1)
    batch_start = 0
    opaque = 0
    for translucent,slot,batch_flags,verts,uv,face_flags,start in records:
        new = {v for v in verts if v not in batch_vertices}
        if ((slot,batch_flags,start) != active or len(batch_vertices)+len(new)>MAX_BATCH_VERTICES
                or len(triangles)-batch_start >= MAX_BATCH_FACES):
            active = (slot,batch_flags,start)
            batch_vertices = {}
            batch_start = len(triangles)
            batches.append((slot,0,len(vertices),len(triangles),batch_misc_data(batch_flags),start,batch_flags))
            opaque += not translucent
        indices: list[int] = []
        for v in verts:
            if v not in batch_vertices:
                batch_vertices[v] = len(batch_vertices)
                vertices.append(v)
            indices.append(batch_vertices[v])
        triangles.append((face_flags,*indices,*uv))
    set_water_levels(vertices,triangles,batches,water_levels)
    points = np.asarray([tuple(v[:3] for v in r[3]) for r in records],np.int32)
    topology = collision_topology(points,[collidable_batch(r[2]) for r in records])
    facets,shared,boundary = topology.facets,topology.shared,topology.boundary+topology.unlinked
    notes = topology.notes()
    if unseen:
        notes = (f'{unseen} face(s) were both hidden and without collision, so the game never uses them; they were dropped.',)+notes
    if collapsed or mesh.skipped_faces:
        notes = (f'{collapsed+mesh.skipped_faces} zero-area face(s) were dropped; they draw nothing and have no collision.',)+notes
    bounds = _bounds(model,points)
    if opaque > 255:
        raise CapacityError('Imported opaque batches exceed the game’s 255-batch field')
    header = bytearray(template[:0x4C])
    for f in MINIMAP_FIELDS:
        header[f.offset:f.offset+f.size] = (appearance or template)[f.offset:f.offset+f.size]
    raw = _assemble(bytes(header),current.textures,vertices,triangles,batches,opaque,bounds,facets,
                    void_flag(bounds,void_boxes(template)))
    from src.core.editing import compress_asset
    runtime = validate_import_runtime(LevelModel.from_bytes(raw))
    packed = compress_asset(raw)
    if not _staging:
        verify_geometry_stream(raw,packed)
        wet = false_water(LevelModel.from_bytes(raw))
        if wet:
            notes += (false_water_note(wet),)
    return CompiledTrack(raw,len(triangles),len(vertices),len(batches),shared,boundary,runtime.byte_size,len(packed),notes=notes)


def batch_collidable(segment, count: int | None = None) -> np.ndarray:
    """Per face: in a collidable batch. Faces from `count` on (seam helpers)
    count as collidable, since they supply neighbour normals."""
    mask = np.ones(segment.triangle_count,bool)
    for b,e in zip(segment.batches,(*segment.batches[1:],segment.terminal_batch)):
        if not collidable_batch(b.flags):
            mask[b.faces_offset:e.faces_offset] = False
    if count is not None:
        mask[count:] = True
    return mask


WATER_SURFACES = (11, 15)  # Calm water surfaces, read even from hidden/no-collision batches.


def vertex_color(rgba: Sequence[float]) -> tuple[int,int,int,int]:
    """Stored RGBA for a track vertex. Stock tracks fade surfaces out (alpha 0 at
    836 vertices in 14 tracks) with a loader encoding (generate_track): R = G = 1
    holds alpha in B, and the loader rewrites such a vertex to grey 0x80 with
    that alpha and turns on its batch's vertex alpha (VERTEX_ALPHA). An import
    stores what the loader produces instead: literal RGBA, in a VERTEX_ALPHA
    batch (compile_obj), which keeps the colour of clip points between a faded
    and an opaque corner. R = G = 1 itself moves to the nearest other colour."""
    r,g,b,a = (min(255,max(0,int(round(v*255)))) for v in rgba)
    return (0,g,b,a) if (r,g) == (1,1) else (r,g,b,a)


def _xz_area(tri: np.ndarray) -> float:
    return abs((tri[1,0]-tri[0,0])*(tri[2,2]-tri[0,2])-(tri[2,0]-tri[0,0])*(tri[1,2]-tri[0,2]))/2


SHORE = 160  # XZ units from water within which floor below it counts as lake bed or shore (false_water).


def false_water(model: LevelModel, depth: int = 10,
                original: tuple[tuple[np.ndarray,int,bool],...] = ()) -> tuple[tuple[int,int,tuple[int,int,int],float],...]:
    """Faces at the wrong water level: (segment, water level, sample point, XZ area).

    `original` (from original_water) lists the original track's own such faces
    with their levels: a face whose sample point lies on one of them (floor at
    about the same level; water at any level) is how the original plays and is
    not reported.

    func_8002C71C stores the highest first-vertex Y of a segment's Water
    batches, and get_level_segment_waves adds a water plane at that height for
    the whole segment. Reported: flat Water faces more than 16 units from
    their segment's level (that water floats at the wrong height, or not at
    all), and collidable floor that is dry next to its nearest water surface
    (at or above it, within `depth`) yet more than `depth` units below its
    segment's level. Both happen when water at two heights shares a segment;
    stock tracks keep them apart. Floor below its nearest water (lake beds,
    shallow shores) is left alone when that water is within SHORE units; floor
    further away is dry land that the segment's water plane would flood (a
    large cell holding a pool and lower ground far from it).
    """
    water = []
    for s in model.segments:
        for b,e in zip(s.batches,(*s.batches[1:],s.terminal_batch)):
            if e.faces_offset > b.faces_offset and (b.flags & WATER or (0 <= b.texture_index < len(model.textures)
                    and model.textures[b.texture_index].surface_type in WATER_SURFACES)):
                water.append(s.vertices[s.indices[b.faces_offset:e.faces_offset]])
    if not water:
        return ()
    tris = np.concatenate(water).astype(np.float64)
    corners = tris[:,:,[0,2]]
    levels = tris[:,:,1].mean(axis=1)
    found = []
    for s in model.segments:
        heights = [int(s.vertices[b.vertices_offset][1]) for b in s.batches if b.flags & WATER]
        if not heights:
            continue
        level = max(heights)
        # Water at another height in the same segment: the game uses `level` there.
        for b,e in zip(s.batches,(*s.batches[1:],s.terminal_batch)):
            if b.flags & WATER:
                surface = s.vertices[s.indices[b.faces_offset:e.faces_offset]].astype(np.float64)
                up = np.cross(surface[:,1]-surface[:,0],surface[:,2]-surface[:,0])
                flat = np.abs(up[:,1]) > .9*np.linalg.norm(up,axis=1)  # Not waterfalls.
                for tri in surface[flat & (np.abs(surface[:,:,1].mean(axis=1)-level) > 16)]:
                    if not _as_original(tri.mean(axis=0),level,original,water=True):
                        found.append((s.index,level,tuple(int(round(v)) for v in tri.mean(axis=0)),_xz_area(tri)))
        floors = []
        for b,e in zip(s.batches,(*s.batches[1:],s.terminal_batch)):
            if (b.flags & (NO_COLLISION|WATER) or not 0 <= b.texture_index < len(model.textures)
                    or model.textures[b.texture_index].surface_type in WATER_SURFACES):
                continue
            floors.append(s.vertices[s.indices[b.faces_offset:e.faces_offset]])
        if not floors:
            continue
        faces = np.concatenate(floors).astype(np.float64)
        normal = np.cross(faces[:,1]-faces[:,0],faces[:,2]-faces[:,0])
        faces = faces[normal[:,1] > .3*np.linalg.norm(normal,axis=1)]
        if not len(faces):
            continue
        centre = faces.mean(axis=1,keepdims=True)
        samples = np.concatenate((faces,centre,(faces+np.roll(faces,1,axis=1))/2),axis=1)*.9+centre*.1
        owner = np.repeat(np.arange(len(faces)),samples.shape[1])
        points = samples.reshape(-1,3)
        below = points[:,1] < level-depth
        if not below.any():
            continue
        points,owner = points[below],owner[below]
        nearest = np.empty(len(points))
        away = np.empty(len(points))
        for start in range(0,len(points),512):
            q = points[start:start+512,None,None,[0,2]]          # (m,1,1,2)
            a = corners[None]                                    # (1,w,3,2)
            b2 = np.roll(corners,-1,axis=1)[None]
            edge = b2-a
            t = np.clip(((q-a)*edge).sum(-1)/np.maximum((edge*edge).sum(-1),1e-9),0,1)
            distance = np.linalg.norm(q-(a+t[...,None]*edge),axis=-1).min(axis=-1)   # (m,w)
            cross = edge[...,0]*(q-a)[...,1]-edge[...,1]*(q-a)[...,0]                 # (m,w,3)
            inside = (cross >= 0).all(axis=-1) | (cross <= 0).all(axis=-1)
            distance[inside] = 0
            closest = distance.min(axis=1,keepdims=True)
            nearest[start:start+512] = np.where(distance <= closest+1e-6,levels[None],-np.inf).max(axis=1)
            away[start:start+512] = closest[:,0]
        dry = (points[:,1] >= nearest-depth) | (away > SHORE)
        for face in np.unique(owner[dry]):
            point = points[dry][owner[dry]==face][0]
            if not _as_original(point,level,original,water=False):
                found.append((s.index,level,tuple(int(round(v)) for v in point),_xz_area(faces[face])))
    return tuple(found)


def original_water(template: bytes, depth: int = 10) -> tuple[tuple[np.ndarray,int,bool],...]:
    """The original track's own wrong-level faces (false_water) as (triangle, level, is water).
    Stock tracks have some (lake beds the check takes for dry floor): an import
    may reproduce them, since that is how the original plays."""
    model = LevelModel.from_bytes(template)
    found = false_water(model,depth)
    if not found:
        return ()
    result = []
    for s in model.segments:
        tris = s.vertices[s.indices].astype(np.float64)
        water = np.zeros(len(tris),bool)
        for b,e in zip(s.batches,(*s.batches[1:],s.terminal_batch)):
            water[b.faces_offset:e.faces_offset] = bool(b.flags & WATER)
        for segment,level,point,_ in found:
            if segment != s.index:
                continue
            p = np.asarray(point,np.float64)
            for tri,wet in zip(tris,water):
                if _on_triangle(p,tri,2.0,8.0):
                    result.append((tri,level,bool(wet)))
                    break
    return tuple(result)


def _on_triangle(point: np.ndarray, tri: np.ndarray, margin: float, rise: float) -> bool:
    """point within `margin` of tri in XZ and within `rise` of its plane in Y."""
    a,b,c = tri[:,[0,2]]
    q = point[[0,2]]
    lo,hi = np.minimum(np.minimum(a,b),c)-margin,np.maximum(np.maximum(a,b),c)+margin
    if np.any(q < lo) or np.any(q > hi):
        return False
    m = np.array([b-a,c-a]).T
    det = float(np.linalg.det(m))
    if abs(det) < 1e-9:
        return False
    u,v = np.linalg.solve(m,q-a)
    scale = margin/max(float(np.sqrt(abs(det))),1.0)
    if u < -scale or v < -scale or u+v > 1+scale:
        return False
    y = tri[0,1]+u*(tri[1,1]-tri[0,1])+v*(tri[2,1]-tri[0,1])
    return abs(point[1]-y) <= rise


def _as_original(point, level: int, original: tuple[tuple[np.ndarray,int,bool],...], water: bool) -> bool:
    """A sloped water face keeps its own surface whatever the segment level
    (get_wave_properties takes the lowest water within reach), so it matches
    the original at any level; floor floods at its segment's level."""
    p = np.asarray(point,np.float64)
    return any(wet == water and (water or abs(level-l) <= 16) and _on_triangle(p,tri,2.0,8.0)
               for tri,l,wet in original)


def false_water_note(found: Sequence[tuple[int,int,tuple[int,int,int],float]]) -> str:
    segment,level,point,_ = found[0]
    return (f'{len(found)} face(s) get the wrong water level (first: segment {segment}, level {level}, at {point}). '
            'The game uses one water level per segment: dry floor below it is treated as underwater, and water '
            'at another height in that segment floats at that level or not at all. No cell layout keeps these '
            'water surfaces apart; move one of them, or raise the floor there.')


def validate_import_runtime(model: LevelModel) -> RuntimeTrack:
    """Validate newly generated planes after import and subsequent geometry edits."""
    runtime = runtime_track(model)
    if any(np.any(np.linalg.norm(s.planes[:,:3],axis=1)<.5) for s in runtime.segments):
        raise ImportError('A folded edge produces a degenerate collision bisector')
    return runtime


@lru_cache(maxsize=64)
def validate_compiled_track(original: bytes, raw: bytes, refs: tuple[TextureReference,...],
                            sprites: tuple[SpriteReference,...]) -> LevelModel:
    """Validate the canonical imported baseline, independently of its OBJ file."""
    base = LevelModel.from_bytes(original)
    model = LevelModel.from_bytes(raw)
    if len(raw)>TRACK_HEAP or model.byte_size != len(raw) or len(model.segments)!=1 or model.bsp_nodes:
        raise ImportError('Imported baseline must use one canonical segment')
    s = model.segments[0]
    if not 1 <= s.triangle_count <= MAX_FACES or len(model.textures)!=len(base.textures) or not model.textures:
        raise ImportError('Imported counts exceed the small-track envelope')
    template = bytearray(original[:0x4C])
    minimap = bytearray(original)
    for f in MINIMAP_FIELDS:
        template[f.offset:f.offset+f.size] = raw[f.offset:f.offset+f.size]
        minimap[f.offset:f.offset+f.size] = raw[f.offset:f.offset+f.size]
    validate_minimap_edit(original,bytes(minimap),sprites)
    for a,b in zip(base.textures,model.textures):
        if not 0 <= b.texture_id < len(refs):
            raise ImportError('Imported texture reference is outside the ROM')
        h = refs[b.texture_id].header
        metadata = (b.width,b.height,b.format)
        expected = (a.width,a.height,a.format) if a.texture_id==b.texture_id else (h.width,h.height,h.raw[2])
        if metadata != expected or (a.surface_type!=b.surface_type and not 0 <= b.surface_type < len(SURFACES)):
            raise ImportError('Imported texture metadata or surface is invalid')
    vp,tp,_,bp = struct.unpack_from('>4I',raw,struct.unpack_from('>I',raw,4)[0])
    vertices = tuple(struct.iter_unpack('>hhhBBBB',raw[vp:vp+s.vertex_count*10]))
    triangles = tuple(struct.iter_unpack('>BBBBhhhhhh',raw[tp:tp+s.triangle_count*16]))
    batches = tuple(BATCH_STRUCT.iter_unpack(raw[bp:bp+len(s.batches)*12]))
    opaque = 0
    transparent_seen = decal_seen = False
    for i,b in enumerate(s.batches):
        following = (*s.batches[1:],s.terminal_batch)[i]
        if (b.vertex_override or b.misc_data!=batch_misc_data(b.flags) or (b.texture_index!=255 and b.texture_index>=len(model.textures))
                or not valid_start(b.texture_offset,b.flags,model.textures[b.texture_index].texture_id if b.texture_index!=255 else None,refs)
                or b.flags & ~carried_flags(original) or b.flags & HELPER_BATCH_FLAGS == HELPER_BATCH_FLAGS
                or not 1 <= following.vertices_offset-b.vertices_offset <= ENCODED_BATCH_VERTICES
                or not 1 <= following.faces_offset-b.faces_offset <= MAX_BATCH_FACES):
            raise ImportError('Imported batch exceeds the static microcode envelope')
        transparent = not renders_opaque(b.texture_index!=255 and refs[model.textures[b.texture_index].texture_id].translucent,b.flags)
        if not transparent:
            if transparent_seen or (decal_seen and not b.flags & DECAL):
                raise ImportError('Imported batches must preserve opaque/decal/transparent pass order')
            decal_seen |= bool(b.flags & DECAL)
            opaque += 1
        transparent_seen |= transparent
    if any(t[0] not in (0,0x40) for t in triangles):
        raise ImportError('Imported face flags must use the supported collision form')
    points = s.vertices[s.indices]
    if np.any(np.linalg.norm(collision_base_planes(points)[:,:3],axis=1)<.5):
        raise ImportError('Degenerate imported triangle')
    facets,_,_ = collision_facets(points,batch_collidable(s))
    bounds = _bounds(base,points)
    expected_raw = _assemble(bytes(template),model.textures,vertices,triangles,batches,opaque,bounds,facets,
                             void_flag(bounds,void_boxes(original)))
    if raw != expected_raw:
        raise ImportError('Imported layout, collision links, bounds, visibility or protected metadata is not canonical')
    validate_import_runtime(model)
    runtime_track(model,cutscene=True)
    from src.core.editing import compress_asset
    verify_geometry_stream(raw,compress_asset(raw))
    return model
