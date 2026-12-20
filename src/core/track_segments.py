"""Uniform XZ cells, clipping, BSP and bounded local collision queries.

Authoritative sources: tracks.c:31,1741–1764,1986–2159,2510–2585;
hasm/collision.s:generate_collision_candidates/compute_grid_overlap_mask.
The NON_MATCHING C grid helper has an incorrect Z loop; the assembly advances
both cell endpoints on both axes. No game code or runtime limits are patched.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
import math
import struct

import numpy as np

from src.core.geometry import TRACK_HEAP, runtime_track_bytes, verify_geometry_stream
from src.core.level_model import BATCH_STRUCT, LevelModel, TextureInfo
from src.core.materials import (CARRIED_BATCH_FLAGS, DECAL, HELPER_BATCH_FLAGS, TEX_ANIM, SURFACES, TextureReference,
    TWO_SIDED, UNTEXTURED, VERTEX_ALPHA, WATER, batch_misc_data, collidable_batch, material_flags, material_two_sided, renders_opaque)
from src.core.minimap import MINIMAP_FIELDS, SpriteReference, validate_minimap_edit
from src.core.track_rebuild import RuntimeTrack
from src.core.render_batches import MAX_BATCH_VERTICES, MAX_BATCH_FACES, ENCODED_BATCH_VERTICES
from src.core.track_import import (MAX_DENSE_CELL_FACES, CapacityError, CompiledTrack, ImportError, ImportOptions,
    ObjCorner, ObjFace, ObjMesh, _bounds, batch_collidable, collapsed_faces, collision_facets, collision_topology,
    VOID_SEGMENT, compile_obj, false_water, false_water_note, validate_compiled_track, validate_import_runtime,
    void_boxes, void_flag, batch_order, carried_flags, original_water, texture_name, valid_start, HAS_WAVES, WAVE_LEVEL, WAVE_REFERENCE, WaveGrid, wave_grid, wave_tiles)

MAX_INPUT_FACES = 6000
# Stored triangles including clipping and seam helpers. The game's limit is the
# track memory (TRACK_HEAP: the model plus its collision grids and planes,
# checked on every compile, validation and edit), which a track reaches at
# roughly 6,000-6,500 triangles. This bound only caps the compiler's work.
MAX_OUTPUT_FACES = 10000
# The cell-rule pass keeps its original 6,000 bound, so it lays out every mesh
# as before; a higher bound there would pick heavily clipped small-cell layouts
# (more triangles and track memory) over lighter dense ones.
CELL_RULE_OUTPUT_FACES = 6000
MAX_SEGMENTS = 127  # objectsVisible[128] also writes index numberOfSegments.
# A query within the local envelope sees at most a 2x2 block of cells, so it
# needs at most 4 segments + the block's faces entries; the game truncates at
# 500 (collision.h). Any 2x2 block may hold 495 faces; cells alone likewise.
MAX_QUERY_FACES = 495
MAX_CELL_FACES = MAX_QUERY_FACES
CELL_SIZES = (4096,3072,2048,1536,1280,1024,768,512)
# For a raw query span <= cell_size-56: +20 each side, +5 boxes, +1 box
# margin => < one cell width. At most2 columns ×2 rows, <=495+4 candidates,
# below500. A point's +4 floor margin hits at most4 cells (<8).
QUERY_MARGIN = 56
# Dense layouts (tried only when no cell size fits the rule above): cells may
# hold up to MAX_DENSE_CELL_FACES, and every query with raw X/Z spans up to
# QUERY_SPAN must stay within MAX_QUERY_ENTRIES after the game's 8x8 segment
# grid filter (collision.s generate_collision_candidates). QUERY_SPAN is the
# envelope the rule above gives the smallest cells (512-56); every stock track
# meets it (worst: model 37, 473 entries), and some stock tracks exceed 500
# entries for 600-unit queries.
QUERY_SPAN = CELL_SIZES[-1]-QUERY_MARGIN
MAX_QUERY_ENTRIES = 499

# Display-list budget. render_level_segment (tracks.c:1882) emits an env colour,
# material_set's texture/mode commands, one vertex DMA and one polygon command
# per drawn batch; 8 commands is the editor's worst case per batch.
DRAW_COMMANDS_PER_BATCH = 8
# gNumF3dCmdsPerPlayer (thread3_main.c:85): whole-frame pools for 1-4 players.
# The game never checks for overflow.
FRAME_COMMANDS = (4500, 7000, 11000, 11000)
# Busiest stock view: model 9 draws 403 batches from one segment's visibility row.
STOCK_MAX_VISIBLE_BATCHES = 403
# Largest stock runtime track allocation (model 1, runtime_track().byte_size).
STOCK_MAX_TRACK_HEAP = 313_376


def drawn_batches(model: LevelModel) -> int:
    """Batches the renderer can draw: every non-hidden batch (helpers are hidden)."""
    return sum(1 for s in model.segments for b in s.batches if not b.flags & 0x100)


def track_budget_issues(model: LevelModel, runtime_bytes: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Errors and warnings for imported tracks, whose segments are all mutually visible.

    Every segment in the camera's view is drawn, so the worst case is all of them.
    """
    batches = drawn_batches(model)
    commands = batches*DRAW_COMMANDS_PER_BATCH
    errors: list[str] = []
    warnings: list[str] = []
    if commands > FRAME_COMMANDS[0]:
        errors.append(f'Up to {batches:,} draw batches (≈{commands:,} display-list commands) can be visible at once, '
                      f'more than the whole one-player frame budget of {FRAME_COMMANDS[0]:,}. The game does not check '
                      'this and would overwrite memory. Use fewer materials, larger faces or a smaller mesh.')
    elif batches > STOCK_MAX_VISIBLE_BATCHES:
        warnings.append(f'Up to {batches:,} draw batches (≈{commands:,} commands) can be visible at once; the busiest '
                        f'stock course draws at most {STOCK_MAX_VISIBLE_BATCHES}. Objects and HUD share the '
                        f'{FRAME_COMMANDS[0]:,}-command one-player frame, and 2-4 player splits share '
                        f'{FRAME_COMMANDS[1]:,}/{FRAME_COMMANDS[3]:,} commands between all views. Test multiplayer.')
    if runtime_bytes > STOCK_MAX_TRACK_HEAP:
        warnings.append(f'The track needs {runtime_bytes:,} B of main memory, {runtime_bytes-STOCK_MAX_TRACK_HEAP:,} B '
                        f'more than the largest stock track ({STOCK_MAX_TRACK_HEAP:,} B). Objects, textures and '
                        'effects share that memory; test busy areas and multiplayer.')
    return tuple(errors), tuple(warnings)


@dataclass(frozen=True)
class SegmentedTrack(CompiledTrack):
    segment_count: int
    input_faces: int
    cell_size: int
    seam_edges: int
    rendered_faces: int
    drawn_batches: int = 0
    # Raw X/Z query span the layout is certified for (0: cell_size-QUERY_MARGIN).
    query_span: int = 0

    def to_text(self) -> str:
        commands = self.drawn_batches*DRAW_COMMANDS_PER_BATCH
        return (f'{self.input_faces:,} input → {self.rendered_faces:,} rendered + {self.faces-self.rendered_faces:,} collision-helper triangles · '
                f'{self.vertices:,} stored vertices · {self.batches} batches\n'
                f'{self.segment_count} spatial segments · {self.cell_size} unit cells · {self.seam_edges} seam edges\n'
                f'Local collision envelope: X and Z spans ≤ {self.query_span or self.cell_size-QUERY_MARGIN} units before game padding.\n'
                + (f'Within that envelope: ≤4 segments / ≤{MAX_QUERY_ENTRIES} of 500 candidates. ' if not self.query_span else
                   f'Dense cells: within that envelope the game’s 8×8 segment grids keep every query ≤{MAX_QUERY_ENTRIES} of 500 '
                   'candidates (the same envelope the stock tracks meet). ')
                + 'Floor point overlap ≤4 of 7 usable slots.\n'
                'Longer camera/movement sweeps can reach the game’s 10-segment/500-candidate truncation; test your course.\n'
                'BSP order is rebuilt; all segments remain potentially visible, then game frustum culling applies.\n'
                f'Worst-case drawn batches: {self.drawn_batches:,} (≈{commands:,} of the one-player {FRAME_COMMANDS[0]:,}-command '
                f'frame; objects/HUD need the remainder; busiest stock view {STOCK_MAX_VISIBLE_BATCHES}).\n'
                f'Track heap: {self.runtime_bytes:,}/{TRACK_HEAP:,} B (largest stock track {STOCK_MAX_TRACK_HEAP:,} B; '
                'the rest of the main pool holds objects and textures) · '
                f'compressed: {self.packed_bytes:,} B\n'
                'Objects, checkpoint/AI paths and minimap artwork retain their current placements.'
                + self.notes_text())


@dataclass(frozen=True)
class _Corner:
    position: tuple[int,int,int]
    color: tuple[float,float,float,float]
    uv: tuple[float,float]


@dataclass(frozen=True)
class _Face:
    corners: tuple[_Corner,_Corner,_Corner]
    slot: int
    flags: int = 0  # Carried batch flags (materials.CARRIED_BATCH_FLAGS).
    two_sided: bool = False  # Triangle flag BACKFACE_DRAW, from a _twosided material name.
    group: int = 0  # OBJ group (one per original segment): sets the batch draw order.
    alpha: bool = False  # A corner below full alpha: drawn in a VERTEX_ALPHA batch.
    start: tuple[int,int] | None = None  # (texture ID, frame) its texture_N_frame_M name gives (start_offset).


@dataclass(frozen=True)
class _Segment:
    vertices: tuple[tuple[int,...],...]
    triangles: tuple[tuple[int,...],...]
    batches: tuple[tuple[int,...],...]
    opaque: int
    bounds: tuple[int,...]
    facets: np.ndarray
    void: int = 0  # Segment 0x3C (VOID_SEGMENT bit for the void renderer).
    waves: int = 0  # Segment 0x2B hasWaves (HAS_WAVES where the stock tile has waves).


def _source_faces(mesh: ObjMesh, options: ImportOptions, materials: Mapping[str,int],
                  template: bytes) -> tuple[list[_Face],tuple[str,...]]:
    if not 1 <= len(mesh.faces) <= MAX_INPUT_FACES:
        raise ImportError(f'Segmented import needs 1..{MAX_INPUT_FACES:,} input triangles')
    if (not math.isfinite(options.scale) or options.scale<=0 or len(options.offset)!=3
            or not all(math.isfinite(v) for v in options.offset)):
        raise ImportError('Scale must be positive and transforms finite')
    positions = np.rint(np.asarray(mesh.vertices,np.float64)*options.scale+options.offset)
    if not np.isfinite(positions).all() or np.any(positions < -32768) or np.any(positions > 32767):
        raise ImportError('Transformed OBJ coordinates exceed signed16 storage')
    faces: list[_Face] = []
    collapsed = unseen = 0
    carried = carried_flags(template)
    for face in mesh.faces:
        flags = material_flags(face.material) & carried
        if flags & HELPER_BATCH_FLAGS == HELPER_BATCH_FLAGS:
            unseen += 1  # Hidden and no collision: the game never uses it.
            continue
        corners = tuple(reversed(face.corners)) if options.reverse_winding else face.corners
        points = positions[[c.vertex for c in corners]]
        if collapsed_faces(points[None])[0]:
            collapsed += 1  # Smaller than one game unit after rounding.
            continue
        normal = np.cross(points[1]-points[0],points[2]-points[0])
        axes = [i for i in range(3) if i!=int(np.argmax(np.abs(normal)))]
        lower,extent = points[:,axes].min(axis=0),np.maximum(np.ptp(points[:,axes],axis=0),1)
        data = tuple(_Corner(tuple(map(int,positions[c.vertex])),mesh.colors[c.vertex],
            mesh.uvs[c.uv] if c.uv is not None else tuple((positions[c.vertex][axes]-lower)/extent)) for c in corners)
        slot = materials.get(face.material)
        if type(slot) is not int:
            raise ImportError(f'Choose a texture slot for {face.material!r}')
        faces.append(_Face(data,slot,flags,material_two_sided(face.material),face.group,
                           any(c.color[3] < 1 for c in data),texture_name(face.material) if flags & TEX_ANIM else None))
    if not faces:
        raise ImportError('Every triangle collapses after rounding to game units; check the import scale')
    points = np.asarray([[c.position for c in f.corners] for f in faces],np.int32)
    notes = collision_topology(points,[collidable_batch(f.flags) for f in faces]).notes()
    if unseen:
        notes = (f'{unseen} face(s) were both hidden and without collision, so the game never uses them; they were dropped.',)+notes
    if collapsed or mesh.skipped_faces:
        notes = (f'{collapsed+mesh.skipped_faces} zero-area face(s) were dropped; they draw nothing and have no collision.',)+notes
    return faces,notes


def _appearance(template: bytes, appearance: bytes, refs: Sequence[TextureReference],
                materials: Mapping[str,int], surfaces: Mapping[str,int]) -> tuple[bytes,dict[str,int]]:
    base,current = LevelModel.from_bytes(template),LevelModel.from_bytes(appearance)
    if not len(base.textures)<=len(current.textures)<=255:
        raise ImportError('Appearance must retain the original texture slots')
    textures = list(current.textures)
    result: dict[str,int] = {}
    for name,slot in materials.items():
        if slot == UNTEXTURED:
            result[name] = slot  # Vertex colour only; no surface, no collision queries.
            continue
        if type(slot) is not int or not 0<=slot<len(current.textures):
            raise ImportError(f'Invalid existing texture slot for {name!r}')
        surface = surfaces.get(name,current.textures[slot].surface_type)
        if type(surface) is not int or not 0<=surface<len(SURFACES):
            raise ImportError(f'Choose a verified driving surface for {name!r}')
        info = replace(current.textures[slot],surface_type=surface)
        if not 0<=info.texture_id<len(refs):
            raise ImportError('Texture reference is outside the ROM table')
        if info==current.textures[slot]:
            result[name]=slot
        else:
            if info not in textures:textures.append(info)
            result[name]=textures.index(info)
    if len(textures)>255:
        raise ImportError('Material surface choices exceed 255 texture slots')
    # Temporary template for the existing per-cell static batch compiler. This
    # appended table is never exported; only typed compiler output is serialized.
    out = bytearray(appearance)
    out.extend(bytes((-len(out))%16))
    pointer = len(out)
    out.extend(b''.join(struct.pack('>IBBBb',t.texture_id,t.width,t.height,t.format,t.surface_type) for t in textures))
    struct.pack_into('>I',out,0,pointer)
    struct.pack_into('>h',out,0x18,len(textures))
    struct.pack_into('>i',out,0x48,len(out))
    return bytes(out),result


ORIGIN_SHIFTS = 8  # Grid origins tried at one cell size when a layout mixes water levels.
# Wrong-water-level XZ area a layout may keep (one-unit strips where a stock
# grid and the stock segment boxes differ by a unit).
WET_AREA_TOLERANCE = 20_000


GRID_SLACK = 3  # Units stock segment widths vary by on one grid.


def template_grid(template: bytes) -> tuple[int,tuple[int,int]] | None:
    """(size, origin) of the stock segment grid, when the stock segments sit on
    a regular square grid (most stock tracks: Crescent Island 2,551, Central
    Area 2,020). Stock boxes are trimmed to their geometry, so the grid comes
    from the most common box width, and the origin from the most common box
    corner (modulo that width) among boxes of that width: a trimmed edge box
    (model 23: the lowest Z corner is -7,063 on a grid through -5,760) must not
    move the grid off the stock segment borders."""
    model = LevelModel.from_bytes(template)
    if len(model.segments) < 2:
        return None
    widths = np.array([[s.bounds.maximum[0]-s.bounds.minimum[0],s.bounds.maximum[2]-s.bounds.minimum[2]]
                       for s in model.segments],np.int64)
    # Widths within GRID_SLACK units count together (model 10: 1,250-1,253).
    flat = widths.ravel()
    values = np.unique(flat)
    near = np.array([int((np.abs(flat-v) <= GRID_SLACK).sum()) for v in values])
    best = values[np.argmax(near)]
    cluster,hits = np.unique(flat[np.abs(flat-best) <= GRID_SLACK],return_counts=True)
    size = int(cluster[np.argmax(hits)])  # The most common width of that group.
    if not CELL_SIZES[-1] <= size <= CELL_SIZES[0] or near.max() < len(model.segments)//2:
        return None
    origin = []
    for axis,column in ((0,0),(2,1)):
        corners = [int(s.bounds.minimum[axis]) % size for s,w in zip(model.segments,widths) if abs(w[column]-size) <= GRID_SLACK]
        if not corners:
            corners = [int(min(s.bounds.minimum[axis] for s in model.segments)) % size]
        residues,hits = np.unique(corners,return_counts=True)
        origin.append(int(residues[np.argmax(hits)]))
    return size,(origin[0],origin[1])


WAVE_GRID_SLACK = 4  # Units a cell may differ from a stock wave tile.


def _wave_flags(stock: WaveGrid | None, size: int, origin: tuple[int,int], boxes: Sequence[Sequence[int]],
                flags: Sequence[Sequence[int]]) -> tuple[int | None,tuple[int,...]]:
    """(wave reference segment, hasWaves per segment) for a layout on the stock wave grid.

    Waves need the cells to be the stock wave tiles, give or take a few units:
    stock tiles come from one trimmed box (Crescent Island: 2,550-unit tiles,
    2,551-unit segments), and the reference box makes the game's tiles match
    these cells exactly. A segment gets hasWaves when its
    stock tile had waves and it holds a Water + WAVE_LEVEL batch (its wave
    height). The reference segment (first with a Water + WAVE_REFERENCE batch)
    gets a box of exactly one cell (`_cell_bounds(..., margin=0)`): the game
    takes the tile size from that box, and a box with the usual one-unit margin
    would drift two units per tile and map far segments to the same tile.
    Otherwise no segment gets waves and the reference is None."""
    none = None,(0,)*len(boxes)
    def offset(a: int) -> int:
        return (origin[a]-stock.origin[a]+size//2) % size - size//2
    if (stock is None or len(boxes) < 2 or abs(stock.size_x-size) > WAVE_GRID_SLACK
            or abs(stock.size_z-size) > WAVE_GRID_SLACK or abs(offset(0)) > 4*WAVE_GRID_SLACK
            or abs(offset(1)) > 4*WAVE_GRID_SLACK):
        return none
    level = WATER | WAVE_LEVEL | 0x100
    centres = [((b[0]+b[3])//2,(b[2]+b[5])//2) for b in boxes]
    waves = tuple(HAS_WAVES if ((x-stock.origin[0])//stock.size_x,(z-stock.origin[1])//stock.size_z) in stock.tiles
                  and any(f & level == WATER | WAVE_LEVEL for f in fs) else 0 for (x,z),fs in zip(centres,flags))
    exact = [tuple(b) for b in boxes]
    found = wave_tiles(exact,flags,waves)
    if found is None or not any(waves):
        return none
    ref = next(i for i,fs in enumerate(flags) if any(f & (WAVE_REFERENCE|WATER|0x100) == WAVE_REFERENCE|WATER for f in fs))
    b = boxes[ref]
    exact[ref] = (b[0]+1,b[1],b[2]+1,b[3]-1,b[4],b[5]-1)
    grid,tiles = wave_tiles(exact,flags,waves)
    # Tile rows are u32 bit masks in D_8012A0E8[64]; every segment needs its own tile.
    if (grid.size_x,grid.size_z) != (size,size) or len(set(tiles)) != len(tiles) or any(
            not 0 <= a < 32 or not 0 <= c < 64 for a,c in tiles):
        return none
    return ref,waves


def _stock_water(template: bytes) -> tuple[tuple[int,int,int,int,int],...]:
    """(min X, min Z, max X, max Z, water level) of the original's segments with water."""
    result = []
    for s in LevelModel.from_bytes(template).segments:
        heights = [int(s.vertices[b.vertices_offset][1]) for b in s.batches if b.flags & WATER]
        if heights:
            lo,hi = s.bounds.minimum,s.bounds.maximum
            result.append((int(lo[0]),int(lo[2]),int(hi[0]),int(hi[2]),max(heights)))
    return tuple(result)


def _preferred_levels(faces: Sequence[_Face], stock: Sequence[tuple[int,int,int,int,int]]) -> tuple[int,...]:
    """Original water levels for a cell, most water area first: the levels of the
    original segments holding this cell's Water faces (set_water_levels)."""
    area: dict[int,float] = {}
    for f in faces:
        if not f.flags & WATER:
            continue
        p = np.asarray([c.position for c in f.corners],np.float64)
        x,z = p[:,0].mean(),p[:,2].mean()
        size = abs((p[1,0]-p[0,0])*(p[2,2]-p[0,2])-(p[2,0]-p[0,0])*(p[1,2]-p[0,2]))/2
        for x0,z0,x1,z1,level in stock:
            if x0 <= x <= x1 and z0 <= z <= z1:
                area[level] = area.get(level,0.)+size
    return tuple(sorted(area,key=lambda l:(-area[l],l)))


def _start_ok(batch, model: LevelModel, refs: Sequence[TextureReference]) -> bool:
    """texOffset 0, or an animated batch's start frame (start_offset)."""
    texture = model.textures[batch.texture_index].texture_id if batch.texture_index != 255 else None
    return valid_start(batch.texture_offset,batch.flags,texture,refs)


def _face_flags(face: _Face) -> int:
    """Batch flags; a face with a faded corner keeps VERTEX_ALPHA in every clipped piece."""
    return face.flags | (VERTEX_ALPHA if face.alpha else 0)


def _origin(faces: Sequence[_Face], size: int, shift: int = 0,
            grid: tuple[int,int] | None = None) -> tuple[int,int]:
    """Grid origin; shift 1..7 moves it back by shift/8 of a cell in X and
    (3*shift mod 8)/8 in Z, so cell borders fall elsewhere. The lowest point
    stays in cell 0 on both axes, so validation derives the same origin."""
    points = np.asarray([[c.position for c in f.corners] for f in faces],np.int32)
    if grid is not None:
        # A stock grid origin, moved by whole cells so the lowest point is in cell 0.
        low = int(points[:,:,0].min())-2,int(points[:,:,2].min())-2
        return tuple(g+((l-g)//size)*size for g,l in zip(grid,low))
    return (int(points[:,:,0].min())-2-(size*shift)//ORIGIN_SHIFTS,
            int(points[:,:,2].min())-2-(size*((3*shift)%ORIGIN_SHIFTS))//ORIGIN_SHIFTS)


def _attributes(point: tuple[int,int,int], source: Sequence[_Corner]) -> tuple[tuple[float,...],tuple[float,...]]:
    """Colour and UV of the source triangle's own mapping at a (rounded) point,
    so rounding a clip point to whole units never shifts the texture."""
    p = np.array([c.position for c in source],np.float64)
    drop = int(np.argmax(np.abs(np.cross(p[1]-p[0],p[2]-p[0]))))
    keep = [i for i in range(3) if i != drop]
    m = np.column_stack((p[1,keep]-p[0,keep],p[2,keep]-p[0,keep]))
    v,w = np.linalg.solve(m,np.asarray(point,np.float64)[keep]-p[0,keep])
    weights = (1-v-w,v,w)
    color = tuple(min(1.0,max(0.0,sum(k*c.color[i] for k,c in zip(weights,source)))) for i in range(len(source[0].color)))
    uv = tuple(sum(k*c.uv[i] for k,c in zip(weights,source)) for i in range(2))
    return color,uv


def _clip(poly: list[_Corner], axis: int, cut: int, keep_greater: bool,
          cache: dict[tuple,tuple[int,int,int]], source: Sequence[_Corner] | None = None) -> list[_Corner]:
    out: list[_Corner] = []
    for a,b in zip(poly,(*poly[1:],poly[0])):
        da,db = a.position[axis]-cut,b.position[axis]-cut
        inside_a,inside_b = (da>=0,db>=0) if keep_greater else (da<=0,db<=0)
        if inside_a:
            out.append(a)
        if inside_a!=inside_b:
            t = da/(da-db)
            key = (*sorted((a.position,b.position)),axis,cut)
            point = cache.get(key)
            if point is None:
                xyz = np.rint(np.asarray(a.position)+(np.asarray(b.position)-a.position)*t).astype(int)
                xyz[axis] = cut
                point = tuple(map(int,xyz));cache[key] = point
            if source is not None:
                color,uv = _attributes(point,source)
            else:
                color = tuple((1-t)*x+t*y for x,y in zip(a.color,b.color))
                uv = tuple((1-t)*x+t*y for x,y in zip(a.uv,b.uv))
            out.append(_Corner(point,color,uv))
    clean = [c for i,c in enumerate(out) if not i or c.position!=out[i-1].position]
    if len(clean)>1 and clean[-1].position==clean[0].position:
        clean.pop()
    return clean


def _triangulate(poly: list[_Corner], normal: np.ndarray) -> tuple[list[tuple[_Corner,_Corner,_Corner]],int]:
    """Convex ear removal retains collinear boundary points at cell junctions.

    Also returns the longest extent of the folds dropped (0 when none). Rounding
    clip points to whole units can fold a piece where two of its corners lie a
    unit apart; only the fold (the corner whose triangle has the least area) is
    dropped, never the rest of the piece."""
    result = []
    dropped = 0
    while len(poly)>3:
        for i in range(len(poly)):
            a,b,c = poly[i-1],poly[i],poly[(i+1)%len(poly)]
            area = np.cross(np.subtract(b.position,a.position),np.subtract(c.position,a.position))
            if float(area@normal)<=1e-6:
                continue
            remaining = poly[:i]+poly[i+1:]
            p = np.array([v.position for v in remaining],np.float64)
            if float(np.cross(p,np.roll(p,-1,axis=0)).sum(axis=0)@normal)<=1e-6:
                continue
            result.append((a,b,c));poly=remaining
            break
        else:
            # Folded after rounding: drop the corner with the thinnest triangle.
            p = np.array([v.position for v in poly],np.float64)
            areas = [abs(float(np.cross(p[i]-p[i-1],p[(i+1)%len(p)]-p[i-1])@normal)) for i in range(len(p))]
            i = int(np.argmin(areas))
            dropped = max(dropped,int(np.ptp(p[[i-1,i,(i+1)%len(p)]],axis=0).max()))
            poly = poly[:i]+poly[i+1:]
    if len(poly)==3:
        p = np.array([c.position for c in poly],np.float64)
        if float(np.cross(p[1]-p[0],p[2]-p[0])@normal)>1e-6:
            result.append(tuple(poly))
        else:
            dropped = max(dropped,int(np.ptp(p,axis=0).max()))
    return result,dropped


def _partition(faces: Sequence[_Face], size: int, dense: bool = False, shift: int = 0,
               grid: tuple[int,int] | None = None
               ) -> tuple[dict[tuple[int,int],list[_Face]],tuple[int,int],tuple[int,...]]:
    """Clip faces into cells. Also returns the extents of dropped slivers.

    dense=False applies the cell-count rule (MAX_CELL_FACES and 2x2 windows).
    dense=True only caps cells at MAX_DENSE_CELL_FACES; the caller then checks
    grid-filtered queries (_check_dense_queries) once the cell boxes are known.

    A sliver is a clipped piece with three or more distinct corners whose area
    rounds away (thinner than one game unit), so fewer than corners-2 triangles
    survive triangulation.
    """
    origin = _origin(faces,size,shift,grid)
    cells: dict[tuple[int,int],list[_Face]] = {}
    cache: dict[tuple,tuple[int,int,int]] = {}
    slivers: list[int] = []
    total = 0
    for face in faces:
        p = np.array([c.position for c in face.corners],np.int32)
        normal = np.cross((p[1]-p[0]).astype(np.float64),p[2]-p[0])
        normal /= np.linalg.norm(normal)
        lower = np.floor_divide(p[:,[0,2]].min(axis=0)-origin,size)
        upper = np.floor_divide(p[:,[0,2]].max(axis=0)-origin,size)
        if int(np.prod(upper-lower+1))>MAX_SEGMENTS*4:
            raise ImportError('A triangle spans too many grid cells; use larger cells or a smaller mesh')
        for x in range(int(lower[0]),int(upper[0])+1):
            for z in range(int(lower[1]),int(upper[1])+1):
                poly = list(face.corners)
                for axis,start in ((0,origin[0]+x*size),(2,origin[1]+z*size)):
                    if poly:poly = _clip(poly,axis,start,True,cache,face.corners)
                    if poly:poly = _clip(poly,axis,start+size,False,cache,face.corners)
                if len(poly)<3:
                    continue
                tris,dropped = _triangulate(poly,normal)
                if len(tris) < len(poly)-2:
                    slivers.append(dropped)
                if not tris:
                    continue
                data = cells.setdefault((x,z),[])
                data.extend(_Face(t,face.slot,face.flags,face.two_sided,face.group,face.alpha,face.start) for t in tris)
                total += len(tris)
                if len(data)>(MAX_DENSE_CELL_FACES if dense else MAX_CELL_FACES):
                    raise ImportError(f'Cell ({x},{z}) needs {len(data)} faces; dense cells hold at most {MAX_DENSE_CELL_FACES:,}. '
                                      'Try smaller cells or reduce dense detail.' if dense else
                                      f'Cell ({x},{z}) needs {len(data)} faces; one collision query permits {MAX_QUERY_FACES}. Try smaller cells or reduce dense detail.')
                if len(cells)>MAX_SEGMENTS or total>(MAX_OUTPUT_FACES if dense else CELL_RULE_OUTPUT_FACES):
                    raise ImportError(f'Segmented mesh exceeds the {MAX_SEGMENTS}-segment / '
                                      f'{MAX_OUTPUT_FACES if dense else CELL_RULE_OUTPUT_FACES:,} compiled-face envelope')
    if not dense:
        _check_query_windows({cell:len(data) for cell,data in cells.items()})
    return cells,origin,tuple(slivers)


def _grid_columns(lo: int, hi: int, low: np.ndarray, high: np.ndarray) -> tuple[np.ndarray,np.ndarray,np.ndarray]:
    """First/last of a segment's 8 grid columns each face extent touches
    (track_rebuild._grid, tracks.c track_init_collision); valid=False if none."""
    delta = ((hi-lo)>>3)+1
    starts = lo+delta*np.arange(8)
    touched = (starts[None,:]+delta >= np.minimum(low,32000)[:,None]) & (np.maximum(high,-32000)[:,None] >= starts[None,:])
    valid = touched.any(axis=1)
    return valid,touched.argmax(axis=1),7-touched[:,::-1].argmax(axis=1)


def _query_intervals(lo: int, hi: int, first: np.ndarray, last: np.ndarray, span: int
                     ) -> tuple[tuple[int,int],np.ndarray,np.ndarray]:
    """Raw query minimum coordinates (one axis) for which a query of raw span
    `span` selects the segment [lo,hi], and for which it takes faces in grid
    columns first..last. Follows generate_collision_candidates: +-20 padding,
    +-5 box tolerance, compute_grid_overlap_mask's clipped inclusive columns."""
    delta = ((hi-lo)>>3)+1
    selected = (lo-5-span-20, hi+5+20)
    left = np.where(first==0, selected[0], lo+first*delta-span-20)
    right = np.where(hi <= lo+(last+1)*delta, selected[1], lo+(last+1)*delta+20)
    return selected,np.maximum(left,selected[0]),np.minimum(right,selected[1])


def query_capacity(boxes: Sequence[tuple[int,...]], extents: Sequence[np.ndarray], span: int = QUERY_SPAN) -> tuple[int,int]:
    """Worst case over every query with raw X and Z spans <= span: (entries, segments).

    boxes are segment boxes (x1,y1,z1,x2,y2,z2); extents[i] holds one row
    (minX,maxX,minZ,maxZ) per collidable face of segment i. Entries count one
    marker per selected segment plus every face the grid filter keeps, before
    surface filtering, so the result bounds every vehicle. Each face is taken
    for a rectangle of query positions; the maximum overlap of those rectangles
    is the exact worst case (vehicle filters aside).
    """
    rects: list[np.ndarray] = []
    markers: list[tuple[int,int,int,int]] = []
    for box,faces in zip(boxes,extents):
        vx,fx,lx = _grid_columns(box[0],box[3],faces[:,0],faces[:,1])
        vz,fz,lz = _grid_columns(box[2],box[5],faces[:,2],faces[:,3])
        (sx0,sx1),xl,xr = _query_intervals(box[0],box[3],fx,lx,span)
        (sz0,sz1),zl,zr = _query_intervals(box[2],box[5],fz,lz,span)
        markers.append((sx0,sx1,sz0,sz1))
        keep = vx&vz&(xl<=xr)&(zl<=zr)
        rects.append(np.stack((xl,xr,zl,zr),axis=1)[keep])
    best = []
    for weighted in (np.concatenate([np.array(markers,np.int64),*rects]),np.array(markers,np.int64)):
        xs = np.unique(np.concatenate((weighted[:,0],weighted[:,1]+1)))
        zs = np.unique(np.concatenate((weighted[:,2],weighted[:,3]+1)))
        grid = np.zeros((len(xs)+1,len(zs)+1),np.int32)
        x0,x1 = np.searchsorted(xs,weighted[:,0]),np.searchsorted(xs,weighted[:,1]+1)
        z0,z1 = np.searchsorted(zs,weighted[:,2]),np.searchsorted(zs,weighted[:,3]+1)
        np.add.at(grid,(x0,z0),1);np.add.at(grid,(x1,z0),-1);np.add.at(grid,(x0,z1),-1);np.add.at(grid,(x1,z1),1)
        best.append(int(grid.cumsum(axis=0).cumsum(axis=1).max()))
    return best[0],best[1]


def _face_extents(points: np.ndarray) -> np.ndarray:
    p = np.asarray(points,np.int64).reshape(-1,3,3)
    return np.stack((p[:,:,0].min(axis=1),p[:,:,0].max(axis=1),p[:,:,2].min(axis=1),p[:,:,2].max(axis=1)),axis=1)


def model_query_capacity(model: LevelModel, span: int = QUERY_SPAN) -> tuple[int,int]:
    """query_capacity for a stored model: faces in collidable, textured batches."""
    boxes,extents = [],[]
    for s in model.segments:
        keep = np.zeros(s.triangle_count,bool)
        for b,e in zip(s.batches,(*s.batches[1:],s.terminal_batch)):
            if not b.flags&0x200 and b.texture_index!=255:
                keep[b.faces_offset:e.faces_offset] = True
        keep &= (np.asarray(s.triangle_flags)&0x80)==0
        boxes.append(tuple(map(int,(*s.bounds.minimum,*s.bounds.maximum))))
        extents.append(_face_extents(s.vertices[s.indices[keep]]) if keep.any() else np.zeros((0,4),np.int64))
    return query_capacity(boxes,extents,span)


def _check_dense_queries(capacity: tuple[int,int]) -> None:
    entries,segments = capacity
    if segments>10 or entries>MAX_QUERY_ENTRIES:
        raise ImportError(f'A {QUERY_SPAN}-unit collision query can need {entries} entries in {segments} segments, even '
                          f'after the game’s 8×8 segment grid filter; the game keeps 500. Try smaller cells or reduce dense detail.')


def _importable_flags(flags: int, original: bytes) -> bool:
    """Carried flags only; Hidden + No collision together only on seam helpers."""
    return flags==HELPER_BATCH_FLAGS or not (flags & ~carried_flags(original)
                                             or flags & HELPER_BATCH_FLAGS == HELPER_BATCH_FLAGS)


def _check_query_windows(counts: Mapping[tuple[int,int],int]) -> None:
    """Every 2x2 block of cells must fit one collision query (MAX_QUERY_FACES)."""
    for x,z in counts:
        for ox in (x-1,x):
            for oz in (z-1,z):
                total = sum(counts.get((ox+dx,oz+dz),0) for dx in (0,1) for dz in (0,1))
                if total>MAX_QUERY_FACES:
                    raise ImportError(f'Cells ({ox},{oz}) to ({ox+1},{oz+1}) hold {total} faces; one collision query '
                                      f'across them permits {MAX_QUERY_FACES} (the game keeps 500 entries). '
                                      'Try smaller cells or reduce dense detail.')


def _bsp(cells: Sequence[tuple[int,int]], origin: tuple[int,int], size: int
         ) -> tuple[tuple[tuple[int,int],...],tuple[tuple[int,...],...]]:
    ordered: list[tuple[int,int]] = []
    nodes: list[tuple[int,...]] = []
    def visit(items: list[tuple[int,int]]) -> int:
        if len(items)==1:
            ordered.append(items[0]);return -1
        axis = 0 if max(x for x,z in items)-min(x for x,z in items)>=max(z for x,z in items)-min(z for x,z in items) else 1
        values = sorted({c[axis] for c in items})
        cut = values[len(values)//2]
        low,high = [c for c in items if c[axis]<cut],[c for c in items if c[axis]>=cut]
        index = len(nodes);nodes.append(())
        left = visit(low)
        split_index = len(ordered)
        right = visit(high)
        nodes[index] = (left,right,0 if axis==0 else 2,split_index,origin[axis]+cut*size)
        return index
    visit(list(cells))
    return tuple(ordered),tuple(nodes)


def _segment(raw: bytes, bounds: tuple[int,...]) -> _Segment:
    model = LevelModel.from_bytes(raw);s=model.segments[0]
    p = struct.unpack_from('>I',raw,4)[0]
    vp,tp,_,bp,_,fp = struct.unpack_from('>6I',raw,p)
    return _Segment(tuple(struct.iter_unpack('>hhhBBBB',raw[vp:vp+10*s.vertex_count])),
        tuple(struct.iter_unpack('>BBBBhhhhhh',raw[tp:tp+16*s.triangle_count])),
        tuple(BATCH_STRUCT.iter_unpack(raw[bp:bp+12*len(s.batches)])),s.opaque_batch_count,bounds,
        np.frombuffer(raw,'>u2',s.triangle_count*4,fp).reshape(-1,4).copy())


def _links(points: np.ndarray, owners: np.ndarray, collidable: np.ndarray | None = None) -> tuple[np.ndarray,int,int,int]:
    graph,shared,boundary = collision_facets(points,collidable)
    seams=sum(int(j>i and owners[i]!=owners[j]) for i,row in enumerate(graph) for j in row[1:])
    return graph,shared,boundary,seams


def _helper_payload(points: np.ndarray, slot: int, vertex_start: int, face_start: int
                    ) -> tuple[tuple[tuple[int,...],...],tuple[tuple[int,...],...],tuple[tuple[int,...],...]]:
    vertices: list[tuple[int,...]]=[];triangles: list[tuple[int,...]]=[];batches: list[tuple[int,...]]=[]
    lookup: dict[tuple[int,...],int]={};batch_start=0
    for tri in points:
        values=[(*map(int,p),255,255,255,255) for p in tri]
        if not batches or len(lookup)+len({v for v in values if v not in lookup})>MAX_BATCH_VERTICES or len(triangles)-batch_start>=MAX_BATCH_FACES:
            lookup={};batch_start=len(triangles)
            batches.append((slot,0,vertex_start+len(vertices),face_start+len(triangles),255,0,0x300))
        ids=[]
        for v in values:
            if v not in lookup:lookup[v]=len(lookup);vertices.append(v)
            ids.append(lookup[v])
        triangles.append((0,*ids,0,0,0,0,0,0))
    return tuple(vertices),tuple(triangles),tuple(batches)


def _tuple_collidable(s: _Segment) -> np.ndarray:
    mask=np.ones(len(s.triangles),bool)
    for b,e in zip(s.batches,(*s.batches[1:],(0,0,len(s.vertices),len(s.triangles),0,0,0))):
        if not collidable_batch(b[6]):mask[b[3]:e[3]]=False
    return mask


def _add_helpers(segments: Sequence[_Segment], textures: Sequence[TextureInfo]
                 ) -> tuple[tuple[_Segment,...],tuple[TextureInfo,...],int,int,int]:
    arrays=[]
    for s in segments:
        ids=np.array([t[1:4] for t in s.triangles],np.int32)
        for b,e in zip(s.batches,(*s.batches[1:],(0,0,len(s.vertices),len(s.triangles),0,0,0))):
            ids[b[3]:e[3]]+=b[2]
        arrays.append(np.array(s.vertices,np.int32)[ids,:3])
    points=np.concatenate(arrays)
    owners=np.concatenate([np.full(len(s.triangles),i) for i,s in enumerate(segments)])
    masks=[_tuple_collidable(s) for s in segments]
    graph,shared,boundary,seams=_links(points,owners,np.concatenate(masks))
    used={b[0] for s in segments for b in s.batches}
    updated=list(textures)
    slot=next((i for i,t in enumerate(updated) if i not in used and t.surface_type==0),len(updated))
    if slot==len(updated):updated.append(replace(updated[0],surface_type=0))
    if len(updated)>255:raise ImportError('No texture slot remains for protected collision seam helpers')
    result=[];start=0
    for i,s in enumerate(segments):
        stop=start+len(s.triangles)
        needed=sorted({int(j) for row in graph[start:stop] for j in row[1:] if owners[j]!=i})
        hv,ht,hb=_helper_payload(points[needed],slot,len(s.vertices),len(s.triangles))
        local=np.concatenate((arrays[i],points[needed])) if needed else arrays[i]
        facets,_,_=collision_facets(local,np.concatenate((masks[i],np.ones(len(needed),bool))))
        result.append(replace(s,vertices=(*s.vertices,*hv),triangles=(*s.triangles,*ht),batches=(*s.batches,*hb),facets=facets))
        start=stop
    return tuple(result),tuple(updated),shared,boundary,seams


def _assemble(template: bytes, textures: Sequence[TextureInfo], segments: Sequence[_Segment],
              nodes: Sequence[tuple[int,...]], bounds: tuple[int,...]) -> bytes:
    out = bytearray(template[:0x4c])
    def append(data: bytes) -> int:
        out.extend(bytes((-len(out))%16));p=len(out);out.extend(data);return p
    tex = append(b''.join(struct.pack('>IBBBb',t.texture_id,t.width,t.height,t.format,t.surface_type) for t in textures))
    seg = append(bytes(0x44*len(segments)))
    for i,s in enumerate(segments):
        vp = append(b''.join(struct.pack('>hhhBBBB',*v) for v in s.vertices))
        tp = append(b''.join(struct.pack('>BBBBhhhhhh',*t) for t in s.triangles))
        bp = append(b''.join(BATCH_STRUCT.pack(*b) for b in (*s.batches,(0,0,len(s.vertices),len(s.triangles),255,0,0))))
        fp = append(s.facets.astype('>u2').tobytes())
        p = seg+i*0x44
        struct.pack_into('>7I',out,p,vp,tp,0,bp,0,fp,0)
        struct.pack_into('>3h',out,p+0x1c,len(s.vertices),len(s.triangles),len(s.batches))
        struct.pack_into('>h',out,p+0x28,i*((len(segments)+7)//8))
        out[p+0x40] = s.opaque
        struct.pack_into('>I',out,p+0x3C,s.void)
        out[p+0x2B] = s.waves
    boxes = append(b''.join(struct.pack('>6h',*s.bounds) for s in segments))
    width = (len(segments)+7)//8
    row = ((1<<len(segments))-1).to_bytes(width,'little')
    pvs = append(row*len(segments))
    bsp = append(b''.join(struct.pack('>hhBBh',*n) for n in nodes))
    empty = append(b'')
    struct.pack_into('>6I',out,0,tex,seg,boxes,empty,pvs,bsp)
    # numberOfAnimatedTextures (0x1E): track_tex_anim runs only when it is nonzero.
    struct.pack_into('>4h',out,0x18,len(textures),len(segments),0,sum(1 for s in segments for b in s.batches if b[6]&TEX_ANIM))
    x0,y0,z0,x1,y1,z1 = bounds
    struct.pack_into('>6h',out,0x3c,x0,x1,y0,y1,z0,z1)
    struct.pack_into('>i',out,0x48,len(out))
    return bytes(out)


def _global_bounds(original: LevelModel, segments: Sequence[_Segment]) -> tuple[int,...]:
    lower = np.minimum(np.array([s.bounds[:3] for s in segments]).min(axis=0),original.stored_bounds.minimum)
    upper = np.maximum(np.array([s.bounds[3:] for s in segments]).max(axis=0),original.stored_bounds.maximum)
    return tuple(map(int,(*lower,*upper)))


def compile_segmented_obj(mesh: ObjMesh, template: bytes, refs: Sequence[TextureReference],
                          materials: Mapping[str,int], options: ImportOptions = ImportOptions(), *,
                          appearance: bytes | None = None, surfaces: Mapping[str,int] | None = None,
                          cell_size: int = 0) -> SegmentedTrack:
    appearance,mapping = _appearance(template,appearance or template,refs,materials,surfaces or {})
    faces,notes = _source_faces(mesh,options,mapping,template)
    groups: dict[int,list[tuple[int,int]]] = {}
    for f in faces:
        groups.setdefault(f.group,[]).append((f.slot,_face_flags(f)))
    order = batch_order(list(groups.values()))
    errors: list[str] = []
    if cell_size and cell_size not in CELL_SIZES:
        raise ImportError('Choose an available cell size or Automatic')
    all_points = np.array([[c.position for c in f.corners] for f in faces])
    envelope = _bounds(LevelModel.from_bytes(template),all_points)
    sizes = (cell_size,) if cell_size else CELL_SIZES
    # Every size under the cell-count rule first, so meshes that fit it compile
    # exactly as before; then dense cells checked through the game's grids.
    # A layout that puts dry floor below a segment's water level (one level per
    # segment, func_8002C71C) is kept only if no other layout avoids that.
    # Shifted grid origins are tried only after an unshifted layout fits but
    # mixes water levels, so every other mesh compiles exactly as before. If
    # no shift separates them, the layout with the fewest wet floors is kept.
    fallback = None
    expanded = False
    wet: tuple = ()
    stock_grid = template_grid(template) if not cell_size else None
    stock_waves = wave_grid(template)
    stock_wet = original_water(template)
    stock_water = _stock_water(template)
    attempts: list[tuple[bool,int,int,tuple[int,int]|None]] = [(dense,size,0,None) for dense in (False,True) for size in sizes]
    if stock_waves is not None and not cell_size and CELL_SIZES[-1] <= stock_waves.size_x <= CELL_SIZES[0]:
        # The stock wave grid first: only there can segments keep their waves.
        attempts[:0] = [(dense,stock_waves.size_x,0,stock_waves.origin) for dense in (False,True)]
    while attempts:
        dense,size,shift,grid = attempts.pop(0)
        label = (f'{size} dense' if dense else f'{size}')+(f' shift {shift}/{ORIGIN_SHIFTS}' if shift else '')+(
            ' stock grid' if grid else '')
        try:
            cells,origin,slivers = _partition(faces,size,dense,shift,grid)
            # Larger cells reach further past the mesh; Automatic moves on to a
            # smaller size when a cell box or its collision grid overflows.
            boxes = {cell:_cell_bounds(cell,origin,size,envelope) for cell in cells}
            ordered,nodes = _bsp(tuple(cells),origin,size)
            reference,waves = _wave_flags(stock_waves,size,origin,[boxes[c] for c in ordered],
                                          [{f.flags for f in cells[c]} for c in ordered])
            if reference is not None:
                boxes[ordered[reference]] = _cell_bounds(ordered[reference],origin,size,envelope,margin=0)
            if dense:
                _check_dense_queries(query_capacity(list(boxes.values()),
                    [_face_extents([[c.position for c in f.corners] for f in cells[cell] if collidable_batch(f.flags)])
                     for cell in boxes]))
        except ImportError as error:
            errors.append(f'{label}: {error}')
            continue
        try:
            segments: list[_Segment] = []
            for x,z in ordered:
                data = cells[x,z]
                vertices = tuple(c.position for f in data for c in f.corners)
                colors = tuple(c.color for f in data for c in f.corners)
                uvs = tuple(c.uv for f in data for c in f.corners)
                key = lambda f: f'{f.slot}:{_face_flags(f)}:{f.start}'+(TWO_SIDED if f.two_sided else '')
                parts = tuple(ObjFace(tuple(ObjCorner(i*3+j,i*3+j) for j in range(3)),key(f)) for i,f in enumerate(data))
                local = ObjMesh(vertices,colors,uvs,parts)
                # Partitioned vertices are already transformed and rounded game coordinates.
                compiled = compile_obj(local,appearance,refs,{key(f):f.slot for f in data},
                                       ImportOptions(scale=1.0,double_sided=options.double_sided),
                                       flags={key(f):_face_flags(f) for f in data},order=order,
                                       water_levels=_preferred_levels(data,stock_water),
                                       starts={key(f):f.start for f in data},_staging=True)
                segments.append(_segment(compiled.raw,boxes[x,z]))
            segments,textures,shared,boundary,seams=_add_helpers(segments,LevelModel.from_bytes(appearance).textures)
            voids = void_boxes(template)
            segments = tuple(replace(s,void=void_flag(s.bounds,voids),waves=w) for s,w in zip(segments,waves))
            limit = MAX_OUTPUT_FACES if dense else CELL_RULE_OUTPUT_FACES
            if sum(len(s.triangles) for s in segments)>limit:
                raise CapacityError(f'Geometry plus seam helpers exceeds {limit:,} stored triangles')
            raw = _assemble(appearance,textures,segments,nodes,_global_bounds(LevelModel.from_bytes(template),segments))
            model = LevelModel.from_bytes(raw)
            try:
                runtime_track_bytes(model)  # Raises above the game's track memory.
            except ValueError as error:
                raise CapacityError(str(error)) from error
        except CapacityError as error:
            errors.append(f'{label}: {error}')
            continue
        wet = false_water(model,original=stock_wet)
        area = sum(w[3] for w in wet)
        if area > WET_AREA_TOLERANCE:
            if fallback is None or area < sum(w[3] for w in fallback[-1]):
                fallback = (dense,size,slivers,segments,shared,boundary,seams,raw,model,wet)
            if shift == 0 and grid is None and not expanded:
                # The stock grid keeps the stock water levels apart; then this
                # size's shifted origins; then the smaller sizes, whose cells
                # hold less ground per water level (models 29 and 52 put a pool
                # and dry ground 1,000+ units away into one 4,096-unit cell).
                expanded = True
                remaining = [a for a in attempts if a[2] == 0 and a[3] is None and a[1] < size]
                attempts = ([(d,stock_grid[0],0,stock_grid[1]) for d in (False,True)] if stock_grid else [])
                attempts += [(dense,size,k,None) for k in range(1,ORIGIN_SHIFTS)]
                attempts += remaining
            continue
        break
    else:
        if fallback is None:
            raise ImportError('Cannot fit this mesh into the spatial collision envelope.\n'+'\n'.join(errors))
        dense,size,slivers,segments,shared,boundary,seams,raw,model,wet = fallback
        notes += (false_water_note(wet),)
    if stock_waves is not None and not any(s.waves for s in segments):
        notes += ('The original track has waves, but this layout cannot keep them (waves need the original\'s wave '
                  f'tiles of {stock_waves.size_x:,} units, and the water must carry the wave flags). In single player '
                  'the water is drawn flat, and see-through faces near it may draw in the wrong order.',)
    if slivers:
        notes += (f'{len(slivers)} clipped sliver(s) thinner than one game unit were dropped at cell borders '
                  f'(longest {max(slivers):,} units). If a gap shows up near a cell border, move or '
                  'thicken geometry there.',)
    if dense:
        notes += (f'No cell size fits the stricter cell rule, so cells hold up to {MAX_DENSE_CELL_FACES:,} faces. '
                  f'Collision queries are certified through the game’s 8×8 segment grids for spans up to {QUERY_SPAN} '
                  'units, the same envelope the stock tracks meet.',)
    runtime = validate_segmented_runtime(model)
    packed = compress_segmented_track(raw)
    return SegmentedTrack(raw,model.triangle_count,model.vertex_count,sum(len(s.batches) for s in model.segments),
        shared,boundary,runtime.byte_size,len(packed),len(segments),len(mesh.faces),size,seams,sum(_owned_counts(model)),
        drawn_batches(model),QUERY_SPAN if dense else 0,notes=notes)


def _cell_bounds(cell: tuple[int,int], origin: tuple[int,int], size: int, envelope: tuple[int,...],
                margin: int = 1) -> tuple[int,...]:
    """Segment box for one cell; refuses boxes or collision grids beyond signed16."""
    x,z = cell
    bounds = (origin[0]+x*size-margin,envelope[1],origin[1]+z*size-margin,
              origin[0]+(x+1)*size+margin,envelope[4],origin[1]+(z+1)*size+margin)
    if any(v < -32768 or v > 32767 for v in bounds):
        raise ImportError('Spatial cell bounds exceed signed16; translate the mesh away from the coordinate limits')
    if any(bounds[a]+8*(((bounds[a+3]-bounds[a])>>3)+1) > 32767 for a in (0,2)):
        raise ImportError('Spatial collision grid overflows signed16; translate the mesh away from the coordinate limits')
    return bounds


def compress_segmented_track(raw: bytes) -> bytes:
    """Keep a full aligned lookahead block after DEFLATE for the source inflater."""
    from src.core.editing import compress_asset
    packed=compress_asset(raw)+bytes(16)
    verify_geometry_stream(raw,packed)
    return packed


def _owned_counts(model: LevelModel) -> tuple[int,...]:
    return tuple(next((b.faces_offset for b in s.batches if b.flags==0x300),s.triangle_count) for s in model.segments)


def collision_helper_faces(model: LevelModel) -> frozenset[tuple[int,int]]:
    """Recognize generated helper records for OBJ export, without a project/ROM."""
    try:
        _grid_parameters(model)
        _check_helpers(model)
    except ValueError:
        return frozenset()
    return frozenset((s.index,f) for s,c in zip(model.segments,_owned_counts(model)) for f in range(c,s.triangle_count))


@dataclass(frozen=True)
class CollisionQuery:
    matching_segments: tuple[int,...]
    candidates: tuple[tuple[int,int],...]

    @property
    def required_entries(self) -> int:
        return len(self.matching_segments)+len(self.candidates)

    @property
    def complete(self) -> bool:
        return len(self.matching_segments)<=10 and self.required_entries<500


def collision_query(model: LevelModel, origins: np.ndarray, targets: np.ndarray, *,
                    vehicle: int = 0, runtime: RuntimeTrack | None = None) -> CollisionQuery:
    """Source assembly's padded rectangle/grid filtering, before truncation.

    Keep all matches so callers can see what the game's10-segment/500-entry
    truncation would discard. Guides are excluded by their real runtime flags.
    """
    a,b=np.asarray(origins,np.float32),np.asarray(targets,np.float32)
    if a.shape!=b.shape or a.ndim!=2 or a.shape[1]!=3 or not len(a) or not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError('Collision queries need matching finite XYZ point arrays')
    p=np.trunc(np.concatenate((a,b))[:,[0,2]]).astype(np.int64)
    lower,upper=p.min(axis=0)-20,p.max(axis=0)+20
    matches=[];faces=[]
    rt=runtime or validate_import_runtime(model)
    for s,generated in zip(model.segments,rt.segments):
        box=s.bounds
        if any(lower[k]>box.maximum[axis]+5 or upper[k]<box.minimum[axis]-5 for k,axis in enumerate((0,2))):
            continue
        matches.append(s.index)
        mask=0
        for k,axis in enumerate((0,2)):
            lo,hi=int(box.minimum[axis]),int(box.maximum[axis])
            start,end=np.clip((lower[k],upper[k]),lo,hi)
            delta=((hi-lo)>>3)+1
            for cell in range(8):
                if lo+(cell+1)*delta>=start and end>=lo+cell*delta:
                    mask|=1<<(cell+8*k)
        for batch,end in zip(s.batches,(*s.batches[1:],s.terminal_batch)):
            if batch.flags&0x200 or (vehicle==-1 and batch.flags&0x100):continue
            surface=model.textures[batch.texture_index].surface_type if batch.texture_index!=255 else 0
            if surface==11 or (vehicle==2 and surface==17) or (vehicle!=0 and surface==18):continue
            for face in range(batch.faces_offset,end.faces_offset):
                overlap=mask&generated.grid_masks[face]
                if overlap&255 and overlap&0xff00:faces.append((s.index,face))
    return CollisionQuery(tuple(matches),tuple(faces))


def _check_helpers(model: LevelModel, baseline: LevelModel | None = None) -> None:
    counts=_owned_counts(baseline or model)
    arrays=[s.vertices[s.indices[:count]] for s,count in zip(model.segments,counts)]
    points=np.concatenate(arrays)
    owners=np.concatenate([np.full(c,i) for i,c in enumerate(counts)])
    # Collidability as compiled (the baseline): later No-collision edits do not relink.
    masks=[batch_collidable(s,count) for s,count in zip((baseline or model).segments,counts)]
    graph,_,_,_=_links(points,owners,np.concatenate([m[:c] for m,c in zip(masks,counts)]))
    start=0
    segptr=struct.unpack_from('>I',model.raw_data,4)[0]
    for i,(s,count) in enumerate(zip(model.segments,counts)):
        stop=start+count
        needed=sorted({int(j) for row in graph[start:stop] for j in row[1:] if owners[j]!=i})
        if len(needed)!=s.triangle_count-count or not np.array_equal(s.vertices[s.indices[count:]],points[needed]):
            raise ImportError('Collision seam helpers no longer match their neighboring segment faces')
        helpers=[b for b in s.batches if b.faces_offset>=count]
        if any(b.flags!=0x300 or model.textures[b.texture_index].surface_type in (11,15) for b in helpers):
            raise ImportError('Collision seam helpers must retain Hidden + No collision and a non-water surface')
        expected,_,_=collision_facets(s.vertices[s.indices],masks[i])
        pointer=struct.unpack_from('>I',model.raw_data,segptr+i*0x44+0x14)[0]
        stored=np.frombuffer(model.raw_data,'>u2',s.triangle_count*4,pointer).reshape(-1,4)
        if not np.array_equal(stored,expected):raise ImportError('Segment collision graph does not match its seam helpers')
        start=stop


def _grid_parameters(model: LevelModel, baseline: LevelModel | None = None) -> tuple[int,tuple[int,int],tuple[tuple[int,int],...]]:
    boxes = [tuple(map(int,(*s.bounds.minimum,*s.bounds.maximum))) for s in model.segments]
    # One box may be exactly one cell: the wave reference (see _wave_flags).
    size = max(b[3]-b[0] for b in boxes)-2
    if not CELL_SIZES[-1] <= size <= CELL_SIZES[0] or len(boxes)>MAX_SEGMENTS:
        raise ImportError('Unsupported spatial grid/segment count')
    exact = [i for i,b in enumerate(boxes) if (b[3]-b[0],b[5]-b[2])==(size,size)]
    if len(exact)>1 or (exact and len(boxes)<2):
        raise ImportError('Spatial cells do not meet the local collision envelope')
    grid_boxes = [(b[0]-1,b[1],b[2]-1,b[3]+1,b[4],b[5]+1) if i in exact else b for i,b in enumerate(boxes)]
    origin = min(b[0]+1 for b in grid_boxes),min(b[2]+1 for b in grid_boxes)
    cells = []
    for b,s,count in zip(grid_boxes,model.segments,_owned_counts(baseline or model)):
        if (b[3]-b[0]!=size+2 or b[5]-b[2]!=size+2 or (b[0]+1-origin[0])%size
                or (b[2]+1-origin[1])%size or not 1<=count<=MAX_DENSE_CELL_FACES):
            raise ImportError('Spatial cells do not meet the local collision envelope')
        if any(b[a]+8*(((b[a+3]-b[a])>>3)+1)>32767 for a in (0,2)):
            raise ImportError('Spatial collision grid overflows signed16')
        vertices=s.vertices[s.indices[:count]]
        if np.any(vertices < np.array(b[:3])) or np.any(vertices > np.array(b[3:])):
            raise ImportError('Geometry leaves its protected spatial cell')
        cells.append(((b[0]+1-origin[0])//size,(b[2]+1-origin[1])//size))
    if len(set(cells))!=len(cells):
        raise ImportError('Duplicate spatial cells exceed overlap guarantees')
    counts = _owned_counts(baseline or model)
    try:
        if max(counts)>MAX_CELL_FACES:
            raise ImportError('Dense spatial cells')
        _check_query_windows(dict(zip(cells,counts)))
    except ImportError:
        # Dense layout: the geometry itself must keep queries within bounds.
        masks = [batch_collidable(s,count)[:count] for s,count in zip((baseline or model).segments,counts)]
        _check_dense_queries(query_capacity(boxes,[_face_extents(s.vertices[s.indices[:count]][mask])
                                                   for s,count,mask in zip(model.segments,counts,masks)]))
    return size,origin,tuple(cells)


def validate_segmented_runtime(model: LevelModel, baseline: LevelModel | None = None) -> RuntimeTrack:
    _grid_parameters(model,baseline)
    _check_helpers(model,baseline)
    return validate_import_runtime(model)


@lru_cache(maxsize=32)
def validate_segmented_track(original: bytes, raw: bytes, refs: tuple[TextureReference,...],
                             sprites: tuple[SpriteReference,...]) -> LevelModel:
    base,model = LevelModel.from_bytes(original),LevelModel.from_bytes(raw)
    if (len(raw)>TRACK_HEAP or model.byte_size!=len(raw) or model.triangle_count>MAX_OUTPUT_FACES
            or not len(base.textures)<=len(model.textures)<=255):
        raise ImportError('Invalid segmented baseline size or texture slots')
    size,origin,cells = _grid_parameters(model)
    order,nodes = _bsp(cells,origin,size)
    if order!=cells:
        raise ImportError('Segments are not stored in canonical BSP order')
    header = bytearray(original[:0x4c]);minimap=bytearray(original)
    for f in MINIMAP_FIELDS:
        header[f.offset:f.offset+f.size] = raw[f.offset:f.offset+f.size]
        minimap[f.offset:f.offset+f.size] = raw[f.offset:f.offset+f.size]
    validate_minimap_edit(original,bytes(minimap),sprites)
    for i,t in enumerate(model.textures):
        if not 0<=t.texture_id<len(refs) or not (0<=t.surface_type<len(SURFACES) or (i<len(base.textures) and t.surface_type==base.textures[i].surface_type)):
            raise ImportError('Invalid segmented material reference/surface')
        h = refs[t.texture_id].header
        permitted = {(h.width,h.height,h.raw[2])}
        permitted.update((b.width,b.height,b.format) for b in base.textures if b.texture_id==t.texture_id)
        if (t.width,t.height,t.format) not in permitted:
            raise ImportError('Invalid segmented texture metadata')
    start = struct.unpack_from('>I',raw,4)[0]
    segments = []
    for s in model.segments:
        p=start+s.index*0x44
        vp,tp,_,bp = struct.unpack_from('>4I',raw,p)
        vertices=tuple(struct.iter_unpack('>hhhBBBB',raw[vp:vp+10*s.vertex_count]))
        triangles=tuple(struct.iter_unpack('>BBBBhhhhhh',raw[tp:tp+16*s.triangle_count]))
        batches=tuple(BATCH_STRUCT.iter_unpack(raw[bp:bp+12*len(s.batches)]))
        opaque=0;transparent_seen=False;helper_seen=False;decal_seen=False
        for b,e in zip(s.batches,(*s.batches[1:],s.terminal_batch)):
            if ((b.texture_index!=255 and b.texture_index>=len(model.textures)) or b.vertex_override
                    or b.misc_data!=batch_misc_data(b.flags) or not _start_ok(b,model,refs)
                    or not _importable_flags(b.flags,original)
                    or not 1<=e.vertices_offset-b.vertices_offset<=ENCODED_BATCH_VERTICES or not 1<=e.faces_offset-b.faces_offset<=MAX_BATCH_FACES):
                raise ImportError('Invalid static segmented batch')
            if b.flags==HELPER_BATCH_FLAGS:
                helper_seen=True
                continue
            if helper_seen:raise ImportError('Collision helper batches must follow rendered batches')
            transparent=not renders_opaque(b.texture_index!=255 and refs[model.textures[b.texture_index].texture_id].translucent,b.flags)
            if not transparent and (transparent_seen or (decal_seen and not b.flags&DECAL)):
                raise ImportError('Invalid segmented render pass order')
            decal_seen |= not transparent and bool(b.flags&DECAL)
            opaque+=not transparent;transparent_seen |= transparent
        if any(t[0] not in (0,0x40) for t in triangles):raise ImportError('Invalid segmented face flags')
        facets,_,_ = collision_facets(s.vertices[s.indices],batch_collidable(s,_owned_counts(model)[s.index]))
        box=tuple(map(int,(*s.bounds.minimum,*s.bounds.maximum)))
        segments.append(_Segment(vertices,triangles,batches,opaque,box,facets,void_flag(box,void_boxes(original))))
    grid_boxes=[_cell_bounds(c,origin,size,(0,s.bounds[1],0,0,s.bounds[4],0)) for c,s in zip(cells,segments)]
    reference,waves=_wave_flags(wave_grid(original),size,origin,grid_boxes,[{b[6] for b in s.batches} for s in segments])
    if any((s.bounds[3]-s.bounds[0]==size)!=(i==reference) for i,s in enumerate(segments)):
        raise ImportError('Only the wave reference segment may have a one-cell box')
    segments=[replace(s,waves=w) for s,w in zip(segments,waves)]
    envelope=_bounds(base,np.concatenate([s.vertices[s.indices] for s in model.segments]))
    if any((s.bounds[1],s.bounds[4])!=(envelope[1],envelope[4]) for s in segments):
        raise ImportError('Segment vertical bounds do not match the generated envelope')
    expected=_assemble(bytes(header),model.textures,segments,nodes,_global_bounds(base,segments))
    if raw!=expected:raise ImportError('Segmented collision/layout/BSP/PVS or protected metadata is not canonical')
    validate_segmented_runtime(model)
    compress_segmented_track(raw)
    return model


@lru_cache(maxsize=32)
def validate_imported_structure(original: bytes, raw: bytes, refs: tuple[TextureReference,...],
                                sprites: tuple[SpriteReference,...]) -> LevelModel:
    """Layout-independent checks for a baseline made by another compiler version.

    The canonical validators rebuild the exact bytes today's compiler would
    write, so any compiler change would make older projects unloadable. This
    keeps every game-facing check (sizes, texture slots, batch and face limits,
    collision graph and planes, both runtime track builds, BSP via the parser,
    the in-place inflater) without requiring today's exact layout.
    """
    base,model = LevelModel.from_bytes(original),LevelModel.from_bytes(raw)
    if (len(raw)>TRACK_HEAP or model.byte_size!=len(raw) or not 1<=len(model.segments)<=MAX_SEGMENTS
            or model.triangle_count>MAX_OUTPUT_FACES or not len(base.textures)<=len(model.textures)<=255):
        raise ImportError('Imported track size, segment count or texture slots are outside the import envelope')
    minimap = bytearray(original)
    for f in MINIMAP_FIELDS:
        minimap[f.offset:f.offset+f.size] = raw[f.offset:f.offset+f.size]
    validate_minimap_edit(original,bytes(minimap),sprites)
    # Header bytes the compiler copies from the stock model (all but pointers,
    # counts, bounds and size) must still match it, minimap fields aside.
    animated = sum(1 for s in model.segments for b in s.batches if b.flags&TEX_ANIM)
    if (raw[0x1C:0x1E]!=bytes(2) or struct.unpack_from('>h',raw,0x1E)[0]!=animated
            or raw[0x20:0x3C]!=bytes(minimap[0x20:0x3C])):
        raise ImportError('Imported track header no longer matches its stock model')
    for i,t in enumerate(model.textures):
        if not 0<=t.texture_id<len(refs) or not (0<=t.surface_type<len(SURFACES) or (i<len(base.textures) and t.surface_type==base.textures[i].surface_type)):
            raise ImportError('Invalid imported material reference/surface')
        h = refs[t.texture_id].header
        permitted = {(h.width,h.height,h.raw[2])}
        permitted.update((b.width,b.height,b.format) for b in base.textures if b.texture_id==t.texture_id)
        if (t.width,t.height,t.format) not in permitted:
            raise ImportError('Invalid imported texture metadata')
    pointer = struct.unpack_from('>I',raw,4)[0]
    if any(raw[pointer+s.index*0x44+0x2B] not in (0,HAS_WAVES) for s in model.segments):
        raise ImportError('Imported segment wave flags must be 0 or 0xFF')
    if any(struct.unpack_from('>I',raw,pointer+s.index*0x44+0x3C)[0] not in (0,VOID_SEGMENT) for s in model.segments):
        raise ImportError('Imported segment void flags are invalid')
    for s in model.segments:
        for b,e in zip(s.batches,(*s.batches[1:],s.terminal_batch)):
            if ((b.texture_index!=255 and b.texture_index>=len(model.textures)) or b.vertex_override or not _start_ok(b,model,refs)
                    or b.misc_data not in (batch_misc_data(b.flags),0xFF)
                    or not _importable_flags(b.flags,original) or not 1<=e.vertices_offset-b.vertices_offset<=ENCODED_BATCH_VERTICES
                    or not 1<=e.faces_offset-b.faces_offset<=MAX_BATCH_FACES):
                raise ImportError('Imported batch exceeds the static microcode envelope')
        if any(int(f) not in (0,0x40) for f in s.triangle_flags):
            raise ImportError('Imported face flags must use the supported collision form')
        if len(s.indices) and np.any(collapsed_faces(s.vertices[s.indices])):
            raise ImportError('Degenerate imported triangle')
    _check_dense_queries(model_query_capacity(model))
    validate_import_runtime(model)
    from src.core.track_rebuild import runtime_track
    runtime_track(model,cutscene=True)
    compress_segmented_track(raw)
    return model


@lru_cache(maxsize=64)
def import_project_version(original: bytes, raw: bytes, refs: tuple[TextureReference,...],
                           sprites: tuple[SpriteReference,...], structural: bool = False) -> int:
    """9 (one segment) or 10 (segmented) for a valid imported baseline.

    structural=True accepts baselines that today's compiler would lay out
    differently (made by an older compiler version) after structural checks.
    """
    try:
        validate_compiled_track(original,raw,refs,sprites)
        return 9
    except ValueError:
        try:
            validate_segmented_track(original,raw,refs,sprites)
            return 10
        except ValueError:
            if not structural:
                raise
    model = validate_imported_structure(original,raw,refs,sprites)
    helpers = any(b.flags==0x300 for s in model.segments for b in s.batches)
    return 10 if len(model.segments)>1 or helpers else 9
