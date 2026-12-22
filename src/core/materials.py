"""Lossless existing LevelModel material edits; no XYZ/topology/collision writes.

Sources: structs.h:565/574/601/618/693/737, enums.h:152,
tracks.c:1885/2831, textures_sprites.c:1450, hasm/collision.c:128.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re
import struct
import numpy as np

from src.core.level_model import LevelModel, SEGMENT_SIZE
from src.core.rom import RomImage, AssetType
from src.core.textures import TextureHeader, TextureFormat
from src.core.track_visibility import validate_visibility, visibility_mask

SURFACES: tuple[str, ...] = ("Default / road", "Grass", "Sand", "Zip pad", "Stone", "Egg spawn",
                            "Egg 01", "Egg 02", "Egg 03", "Egg 04", "Frozen water", "Calm water",
                            "Taj pad", "Snow", "Wavy water", "Water (unknown F)", "Unknown 10",
                            "Invisible wall", "Unknown 12 (vehicle-dependent)")
BATCH_FLAGS: tuple[tuple[int, str], ...] = ((0x10, "Cutout"), (0x100, "Hidden"),
    (0x200, "No collision"), (0x800, "Decal"), (0x4000, "No shadow"), (0x08000000, "Vertex alpha"))
# Track effects (Phase 11), each with the data it depends on checked below:
# water (tracks.c:2923 water heights, waves.c), animated textures (tracks.c:1285
# track_tex_anim, textures_sprites.c:1620 tex_animate_texture), pulsing lights and
# environment colours (level header 0xAC / 0x74, tracks.c:1950), object shading
# (tracks.c:3498: objects on the surface darken by n/8). Env-map 0x8000 is never
# read for tracks and per-triangle 0x80 would desync the stored collision facets.
WAVE_REFERENCE, WAVE_LEVEL = 0x1000000, 0x400000
ANIM_RANDOM, ANIM_PINGPONG, ANIM_REVERSE = 0x800000, 0x2000000, 0x4000000
ANIM_MODE_MASK = ANIM_RANDOM | ANIM_PINGPONG | ANIM_REVERSE
ANIM_MODES: tuple[tuple[str, int], ...] = (("Loop", 0), ("Loop backwards", ANIM_REVERSE), ("Ping-pong", ANIM_PINGPONG),
                                           ("Random play", ANIM_RANDOM))
SHADE_MASK, SHADE_SHIFT = 0x380000, 19
COLOUR_MASK, COLOUR_SHIFT = 0x70000000, 28
TRACK_EFFECT_FLAGS = (0x2000 | WAVE_LEVEL | 0x10000 | ANIM_MODE_MASK | 0x80000000 | 0x40000 | SHADE_MASK | COLOUR_MASK)
EDITABLE_BATCH_FLAGS = sum(mask for mask, _ in BATCH_FLAGS) | TRACK_EFFECT_FLAGS
HAS_WAVES_OFFSET, VOID_BYTE, VOID_BIT = 0x2B, 0x3F, 0x02  # LevelModelSegment hasWaves, low byte of unk3C.

# Batch flags (textures_sprites.h RENDER_*) a track import carries from OBJ
# material names ending in _flags_<hex>, as the track exporter writes them.
# Left out: texture-derived bits (palette 0x20, clamp 0x40/0x80, line swap
# 0x400; material_set ORs them in from the texture), envmap 0x8000 and the
# env-colour index (bits 28-30); no stock track batch uses those.
# Pulsing lights 0x40000 read the level header's pulse data, so an import keeps
# them only where the original track uses them (pulse_allowed). Bit 31 keeps
# an animated texture's sub-frame in miscData (track_tex_anim); without it slow
# flip-book animations never advance. Wave bits 0x400000/0x1000000 drive waves.
PULSING_LIGHTS, ANIM_SUBFRAME, VERTEX_ALPHA = 0x40000, 0x80000000, 0x08000000


def batch_misc_data(flags: int) -> int:
    """miscData an import stores: 0 where bit 31 keeps the animation sub-frame
    there (as in every stock track), else 0xFF."""
    return 0 if flags & ANIM_SUBFRAME else 0xFF
CARRIED_BATCH_FLAGS = (0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x100 | 0x200 | 0x800 | 0x2000 | 0x4000 | 0x10000
                       | PULSING_LIGHTS | 0x80000 | 0x100000 | 0x200000 | 0x400000 | 0x800000 | 0x1000000 | 0x2000000
                       | 0x4000000 | 0x08000000 | ANIM_SUBFRAME)
HIDDEN, NO_COLLISION, DECAL, WATER, TEX_ANIM = 0x100, 0x200, 0x800, 0x2000, 0x10000
# Texture slot of an untextured batch: drawn in vertex colour, and never hit by
# collision queries, since the surface type lives in the texture (collision.c).
UNTEXTURED = 255
# Imported collision seam helpers are exactly Hidden + No collision.
HELPER_BATCH_FLAGS = HIDDEN | NO_COLLISION
_FLAG_SUFFIX = re.compile(r'_flags_([0-9A-Fa-f]{1,8})$')
# Triangle flag BACKFACE_DRAW (structs.h:595): drawn from both sides, and left
# out of the void fill (tracks.c:778). Carried per face by a _twosided name
# part before any _flags_ suffix: texture_230_frame_0_twosided_flags_404000.
BACKFACE_DRAW = 0x40
TWO_SIDED = '_twosided'


# Readable material-name tags, in any order at the end of a name (before any
# _flags_<hex> suffix): stone_wall_hidden, lake_water, lava_anim_pingpong.
_ANIMATED = 0x10000 | 0x80000000  # TEX_ANIM, keeping the sub-frame (bit 31) like stock tracks.
MATERIAL_TAGS: dict[str, int] = {
    'twosided': 0, 'water': 0x2000, 'hidden': 0x100, 'collision': 0x100, 'collisiononly': 0x100,
    'nocollide': 0x200, 'nocollision': 0x200, 'decal': 0x800, 'noshadow': 0x4000, 'cutout': 0x10,
    'vertexalpha': 0x08000000, 'pulse': 0x40000, 'anim': _ANIMATED, 'animated': _ANIMATED,
    'pingpong': _ANIMATED | 0x2000000, 'backwards': _ANIMATED | 0x4000000, 'reverse': _ANIMATED | 0x4000000,
    'random': _ANIMATED | 0x800000,
}


def _split_tags(name: str) -> tuple[str, tuple[str, ...]]:
    """(name without its .NNN copy suffix, _flags_<hex> and tags; the tags)."""
    base = _FLAG_SUFFIX.sub('', re.sub(r'\.\d+$', '', name))
    tags: list[str] = []
    while '_' in base:
        head, tail = base.rsplit('_', 1)
        if tail.casefold() not in MATERIAL_TAGS or not head:
            break
        tags.append(tail.casefold())
        base = head
    return base, tuple(tags)


def material_base_name(name: str) -> str:
    """Material name without a Blender .NNN copy suffix, a _flags_<hex> suffix or tags (_twosided, _water, ...)."""
    return _split_tags(name)[0]


def material_two_sided(name: str) -> bool:
    """Whether a material name marks its faces as drawn from both sides."""
    return 'twosided' in _split_tags(name)[1]


def material_flags(name: str) -> int:
    """Carried batch flags named by a material: its _flags_<hex> suffix and readable tags (0 when none)."""
    match = _FLAG_SUFFIX.search(re.sub(r'\.\d+$', '', name))
    flags = int(match[1], 16) if match else 0
    for tag in _split_tags(name)[1]:
        flags |= MATERIAL_TAGS[tag]
    return flags & CARRIED_BATCH_FLAGS


def flagged_material_name(name: str, flags: int, two_sided: bool = False) -> str:
    carried = flags & CARRIED_BATCH_FLAGS
    name += TWO_SIDED if two_sided else ''
    return f'{name}_flags_{carried:x}' if carried else name


CARRIED_FLAG_NAMES = ((0x1, 'Anti-aliased'), (0x2, 'Depth compare'), (0x4, 'Semi-transparent'), (0x8, 'Fog'),
                      (0x10, 'Cutout'), (HIDDEN, 'Hidden'), (NO_COLLISION, 'No collision'), (DECAL, 'Decal'),
                      (WATER, 'Water'), (0x4000, 'No shadow'), (TEX_ANIM, 'Animated texture'),
                      (PULSING_LIGHTS, 'Pulsing lights'), (ANIM_SUBFRAME, 'Animation sub-frame'),
                      (0x80000, 'Shading bit 19'), (0x100000, 'Shading bit 20'), (0x200000, 'Shading bit 21'),
                      (0x400000, 'Wave level'), (0x800000, 'Animation random play'), (0x1000000, 'Wave reference'),
                      (0x2000000, 'Animation ping-pong'), (0x4000000, 'Animation backwards'),
                      (0x08000000, 'Vertex alpha'))


def describe_flags(flags: int) -> str:
    names = [label for mask, label in CARRIED_FLAG_NAMES if flags & mask]
    return ', '.join(names) if names else 'none'


def renders_opaque(translucent: bool, flags: int) -> bool:
    """render_level_segment: drawn in the first (opaque) pass."""
    return (not translucent and not flags & WATER) or bool(flags & DECAL)


def collidable_batch(flags: int) -> bool:
    return not flags & NO_COLLISION


@dataclass(frozen=True)
class TextureReference:
    texture_id: int
    header: TextureHeader

    @property
    def translucent(self) -> bool:
        # material_init ORs these flags into the loaded TextureHeader.
        h = self.header
        return bool(h.flags & 4) or (h.format in (TextureFormat.RGBA16, TextureFormat.RGBA32, TextureFormat.CI4)
                                    and h.render_mode in (0, 2)) or h.format in (TextureFormat.IA4, TextureFormat.IA8, TextureFormat.IA16)

    @property
    def label(self) -> str:
        h = self.header
        return f"{self.texture_id} · {h.width}×{h.height} {h.format.name} · {'translucent' if self.translucent else 'opaque'}"


def texture_references(rom: RomImage) -> tuple[TextureReference, ...]:
    return tuple(TextureReference(i, TextureHeader.from_bytes(rom.read_asset(AssetType.TEXTURES_3D, i)))
                 for i in range(rom.count(AssetType.TEXTURES_3D)))


def _index(value: int, count: int, name: str) -> int:
    if type(value) is not int or not 0 <= value < count:
        raise ValueError(f"{name} must be in 0..{count - 1}")
    return value


def batch_for_face(model: LevelModel, segment: int, face: int) -> int:
    s = model.segments[_index(segment, len(model.segments), "Segment")]
    _index(face, s.triangle_count, "Triangle")
    for i, batch in enumerate(s.batches):
        end = (s.batches + (s.terminal_batch,))[i + 1].faces_offset
        if batch.faces_offset <= face < end:
            return i
    raise ValueError("Triangle is outside the batch ranges")


def slot_uses(model: LevelModel, slot: int) -> tuple[tuple[int, int, int], ...]:
    return tuple((s.index, i, (s.batches + (s.terminal_batch,))[i + 1].faces_offset - b.faces_offset)
                 for s in model.segments for i, b in enumerate(s.batches) if b.texture_index == slot)


def _offsets(model: LevelModel, segment: int) -> tuple[int, int, int]:
    _index(segment, len(model.segments), "Segment")
    start = struct.unpack_from(">I", model.raw_data, 4)[0] + segment * SEGMENT_SIZE
    vertices, faces, _, batches = struct.unpack_from(">4I", model.raw_data, start)
    return vertices, faces, batches


def editable_mask(model: LevelModel, *, effects_only: bool = False) -> np.ndarray:
    """Bytes (bit masks) a material edit may change; effects_only: just the Phase 11 track effects."""
    mask = np.zeros(len(model.raw_data), np.uint8)
    flags = TRACK_EFFECT_FLAGS if effects_only else EDITABLE_BATCH_FLAGS
    if not effects_only:
        textures = struct.unpack_from(">I", model.raw_data)[0]
        mask[textures:textures + 8 * len(model.textures)] = 255
    segments = struct.unpack_from(">I", model.raw_data, 4)[0]
    mask[0x1E:0x20] = 255  # numberOfAnimatedTextures, kept in step with the animated batches.
    for s in model.segments:
        vertices, faces, batches = _offsets(model, s.index)
        mask[segments + s.index * SEGMENT_SIZE + HAS_WAVES_OFFSET] = 255
        mask[segments + s.index * SEGMENT_SIZE + VOID_BYTE] |= VOID_BIT
        if not effects_only:
            for i in range(s.vertex_count):
                mask[vertices + 10 * i + 6:vertices + 10 * i + 10] = 255
            for i in range(s.triangle_count):
                mask[faces + 16 * i] = 0x40
                mask[faces + 16 * i + 4:faces + 16 * i + 16] = 255
        for i in range(len(s.batches)):
            if not effects_only:
                mask[batches + 12 * i] = 255
                mask[batches + 12 * i + 7] = 255
            mask[batches + 12 * i + 6] = 255  # miscData: an animation's sub-frame when bit 31 is set.
            mask[batches + 12 * i + 8:batches + 12 * i + 12] = np.frombuffer(struct.pack(">I", flags), np.uint8)
    region = visibility_mask(model.raw_data)
    if region is not None:  # Segment visibility rows (track_visibility).
        mask[region[0]:region[1]] = 255
    return mask


def uses_track_effects(original: bytes, updated: bytes) -> bool:
    """Whether an edit touches the Phase 11 track effects or visibility (projects need version 18)."""
    if len(original) != len(updated) or original == updated:
        return False
    delta = np.bitwise_xor(np.frombuffer(original, np.uint8), np.frombuffer(updated, np.uint8))
    return bool(np.any(delta & editable_mask(LevelModel.from_bytes(original), effects_only=True)))


def segment_waves(raw: bytes, segment: int) -> bool:
    return raw[struct.unpack_from(">I", raw, 4)[0] + segment * SEGMENT_SIZE + HAS_WAVES_OFFSET] != 0


def segment_void(raw: bytes, segment: int) -> bool:
    return bool(raw[struct.unpack_from(">I", raw, 4)[0] + segment * SEGMENT_SIZE + VOID_BYTE] & VOID_BIT)


def animated_batches(model: LevelModel) -> int:
    return sum(1 for s in model.segments for b in s.batches if b.flags & TEX_ANIM)


def header_requirements(model: LevelModel) -> tuple[bool, frozenset[int]]:
    """(needs a pulsing light, colour cycle numbers 1-7 used) by the track's batches."""
    pulse = any(b.flags & PULSING_LIGHTS for s in model.segments for b in s.batches if not b.flags & HIDDEN)
    colours = frozenset((b.flags & COLOUR_MASK) >> COLOUR_SHIFT for s in model.segments for b in s.batches
                        if b.flags & COLOUR_MASK and not b.flags & HIDDEN)
    return pulse, colours


def _wave_problems(model: LevelModel, raw: bytes, segment: int) -> str | None:
    """Why waves cannot be turned on for this segment (waves.c func_800BBE08/func_800BBF78)."""
    from src.core.track_import import wave_tiles
    boxes = [tuple(int(v) for v in (*s.bounds.minimum, *s.bounds.maximum)) for s in model.segments]
    waves = [1 if i == segment else int(segment_waves(raw, i)) for i in range(len(model.segments))]
    found = wave_tiles(boxes, [[b.flags for b in s.batches] for s in model.segments], waves)
    if found is None:
        return ("Waves need a wave reference: a visible Water batch with the wave-reference bit "
                "(0x01000000). This track has none")
    grid, tiles = found
    x, z = tiles[segment]
    if not (0 <= x < 32 and 0 <= z < 64):
        return f"Segment {segment} lies outside the game's 32×64 wave grid (tile {x}, {z})"
    s = model.segments[segment]
    if not any(b.flags & (WATER | WAVE_LEVEL | HIDDEN) == WATER | WAVE_LEVEL for b in s.batches):
        return (f"Segment {segment} needs a visible Water batch with the wave-level bit (0x00400000): "
                "the waves take their height from it, or sit at height 0")
    return None



def _opaque(model: LevelModel, segment: int, batch: int, refs: Sequence[TextureReference]) -> bool:
    b = model.segments[segment].batches[batch]
    translucent = False if b.texture_index == 255 else refs[_index(model.textures[b.texture_index].texture_id, len(refs), "Texture ID")].translucent
    return (not translucent and not b.flags & 0x2000) or bool(b.flags & 0x800)


def texture_assignment_error(model: LevelModel, refs: Sequence[TextureReference], texture_id: int,
                             batches: Sequence[tuple[int, int]]) -> str | None:
    """Explain render-pass incompatibility without rebuilding a model per thumbnail.

    Final assignments still run through edit_materials/validate_material_edit.
    The same tracks.c opaque/decal rule used above applies to each affected batch.
    """
    ref = refs[_index(texture_id, len(refs), "Texture ID")]
    for segment, batch in batches:
        b = model.segments[segment].batches[batch]
        candidate = (not ref.translucent and not b.flags & 0x2000) or bool(b.flags & 0x800)
        if _opaque(model, segment, batch, refs) != candidate:
            return (f'Segment {segment}, batch {batch}: this texture changes the opaque/translucent '
                    'rendering pass. Choose a compatible material; batch ordering is protected.')
    return None


def validate_material_edit(original: bytes, updated: bytes, refs: Sequence[TextureReference]) -> LevelModel:
    if len(original) != len(updated):
        raise ValueError("Material edits must retain the complete inflated model length")
    base = LevelModel.from_bytes(original)
    delta = np.bitwise_xor(np.frombuffer(original, np.uint8), np.frombuffer(updated, np.uint8))
    if np.any(delta & ~editable_mask(base)):
        raise ValueError("Edit changes protected geometry, counts, offsets, collision, bounds, metadata or flag bits")
    validate_visibility(original, updated)
    new = LevelModel.from_bytes(updated)
    if (struct.unpack_from(">h", updated, 0x1E)[0] > 0) != (animated_batches(new) > 0):
        raise ValueError("The animated-texture count (model 0x1E) must be nonzero exactly when a batch is animated")
    for s in new.segments:
        old = base.segments[s.index]
        for i, b in enumerate(s.batches):
            where = f"Segment {s.index}, batch {i}"
            if b.misc_data != old.batches[i].misc_data and not (b.flags & ANIM_SUBFRAME and b.misc_data < 64):
                raise ValueError(f"{where}: miscData is protected unless the batch keeps an animation sub-frame (bit 31)")
            if b.flags & TEX_ANIM and b.texture_index == UNTEXTURED:
                raise ValueError(f"{where}: an untextured batch cannot animate")
            if b.flags & ANIM_RANDOM and b.flags & (ANIM_PINGPONG | ANIM_REVERSE) or (
                    b.flags & ANIM_PINGPONG and b.flags & ANIM_REVERSE):
                raise ValueError(f"{where}: choose one animation mode (random play, ping-pong or backwards)")
            if (b.flags ^ old.batches[i].flags) & WATER and _opaque(base, s.index, i, refs) != _opaque(new, s.index, i, refs):
                raise ValueError(f"{where}: Water draws in the see-through pass, and this batch is in the opaque pass "
                                 "(its texture is opaque and it is not a decal). The game would skip it")
        if segment_waves(updated, s.index) and not segment_waves(original, s.index):
            problem = _wave_problems(new, updated, s.index)
            if problem:
                raise ValueError(problem)
    for old, info in zip(base.textures, new.textures):
        if info.surface_type != old.surface_type and not 0 <= info.surface_type < len(SURFACES):
            raise ValueError("New surface assignments must use verified codes 0..18")
        ref = refs[_index(info.texture_id, len(refs), "Texture ID")]
        resized = info.texture_id == old.texture_id and (old.width, old.height) != (ref.header.width, ref.header.height)
        if info.texture_id != old.texture_id or resized and (info.width, info.height) != (old.width, old.height):
            if (info.width, info.height, info.format) != (ref.header.width, ref.header.height, ref.header.raw[2]):
                raise ValueError("Replacement texture metadata does not match its ROM header")
        elif (info.width, info.height, info.format) != (old.width, old.height, old.format):
            raise ValueError("Texture dimensions/format are derived from a reference; they cannot be changed independently")
    for s in base.segments:
        for i, old in enumerate(s.batches):
            if new.segments[s.index].batches[i].texture_index == 255 and old.texture_index != 255:
                raise ValueError("Cannot create untextured batches: the game's height-query path reads the texture slot without a 255 guard. Existing untextured batches are preserved.")
            if _opaque(base, s.index, i, refs) != _opaque(new, s.index, i, refs):
                raise ValueError(f"Segment {s.index}, batch {i}: replacement changes the opaque/translucent pass. Choose a compatible texture/slot; batch ordering is protected.")
    return new


@dataclass(frozen=True)
class MaterialEdit:
    kind: str
    location: tuple[int, ...]
    value: int | tuple[int, ...]


def edit_materials(raw: bytes, edits: Sequence[MaterialEdit], refs: Sequence[TextureReference],
                   *, original: bytes | None = None) -> bytes:
    """One atomic operation, patched into original byte spans without reserialization."""
    model = LevelModel.from_bytes(raw)
    out = bytearray(raw)
    seen: set[tuple[str, tuple[int, ...]]] = set()
    for edit in edits:
        identity = edit.kind, edit.location
        if identity in seen:
            raise ValueError("Duplicate material field in one operation")
        seen.add(identity)
        if edit.kind in ("segment_waves", "segment_void"):
            if len(edit.location) != 1 or type(edit.value) is not int or edit.value not in (0, 1):
                raise ValueError("Segment waves/void need one segment and 0 or 1")
            segment = _index(edit.location[0], len(model.segments), "Segment")
            base_pointer = struct.unpack_from(">I", raw, 4)[0] + segment * SEGMENT_SIZE
            if edit.kind == "segment_waves":
                out[base_pointer + HAS_WAVES_OFFSET] = 0xFF if edit.value else 0
            else:
                byte = base_pointer + VOID_BYTE
                out[byte] = (out[byte] & ~VOID_BIT) | (VOID_BIT if edit.value else 0)
            continue
        if edit.kind == "animation":
            if len(edit.location) != 2 or not isinstance(edit.value, tuple) or len(edit.value) != 2:
                raise ValueError("Animation needs a batch and (enabled, mode)")
            enabled, mode = edit.value
            if enabled not in (0, 1) or mode not in dict((v, k) for k, v in ANIM_MODES):
                raise ValueError("Animation mode must be one of the four game modes")
            segment = _index(edit.location[0], len(model.segments), "Segment")
            _, _, batches = _offsets(model, segment)
            offset = batches + 12 * _index(edit.location[1], len(model.segments[segment].batches), "Batch")
            flags = struct.unpack_from(">I", out, offset + 8)[0] & ~(TEX_ANIM | ANIM_MODE_MASK | ANIM_SUBFRAME)
            if enabled:
                # Bit 31 keeps the sub-frame in miscData, so slow animations still advance (tracks.c:1301).
                flags |= TEX_ANIM | mode | ANIM_SUBFRAME
                out[offset + 6] = 0
            struct.pack_into(">I", out, offset + 8, flags)
            continue
        if edit.kind in ("texture", "surface"):
            if len(edit.location) != 1:
                raise ValueError("Texture edit needs one existing slot")
            slot = _index(edit.location[0], len(model.textures), "Texture slot")
            offset = struct.unpack_from(">I", raw)[0] + 8 * slot
            if edit.kind == "texture":
                ref = refs[_index(edit.value, len(refs), "Texture ID")]
                if ref.texture_id == model.textures[slot].texture_id:
                    continue  # Do not normalize legacy metadata on a no-op.
                base_info = LevelModel.from_bytes(original).textures[slot] if original is not None else model.textures[slot]
                metadata = ((base_info.width, base_info.height, base_info.format) if ref.texture_id == base_info.texture_id
                            and (base_info.width, base_info.height) == (ref.header.width, ref.header.height)
                            else (ref.header.width, ref.header.height, ref.header.raw[2]))
                struct.pack_into(">IBBB", out, offset, ref.texture_id, *metadata)
            else:
                struct.pack_into(">b", out, offset + 7, _index(edit.value, len(SURFACES), "Surface"))
            continue
        if len(edit.location) != 2:
            raise ValueError("Material edit needs a segment and existing row")
        segment = _index(edit.location[0], len(model.segments), "Segment")
        s = model.segments[segment]
        vertices, faces, batches = _offsets(model, segment)
        row = edit.location[1]
        try:
            if edit.kind == "color":
                offset = vertices + 10 * _index(row, s.vertex_count, "Vertex") + 6
                if not isinstance(edit.value, tuple) or len(edit.value) != 4 or any(type(v) is not int for v in edit.value):
                    raise ValueError("RGBA requires four byte integers")
                # tracks.c:2909-2915 turns R=1,G=1 into grey RGB with alpha=B at load.
                # Keep existing markers editable, but do not create one by accident.
                if edit.value[:2] == (1, 1) and tuple(raw[offset:offset + 2]) != (1, 1):
                    raise ValueError("R=1, G=1 is the game's hidden vertex-alpha marker: the vertex would load as "
                                     "grey (128,128,128) with alpha = B. Use another R or G value")
                struct.pack_into(">4B", out, offset, *edit.value)
            elif edit.kind == "uv":
                offset = faces + 16 * _index(row, s.triangle_count, "Triangle") + 4
                if not isinstance(edit.value, tuple) or len(edit.value) != 6 or any(type(v) is not int for v in edit.value):
                    raise ValueError("UV requires six signed16 raw integers (32 units per texel)")
                struct.pack_into(">6h", out, offset, *edit.value)
            elif edit.kind == "backface":
                offset = faces + 16 * _index(row, s.triangle_count, "Triangle")
                if type(edit.value) is not int or edit.value not in (0, 1):
                    raise ValueError("Backface drawing must be 0 or 1")
                out[offset] = (out[offset] & ~0x40) | (0x40 if edit.value else 0)
            elif edit.kind in ("batch_texture", "frame", "flags"):
                offset = batches + 12 * _index(row, len(s.batches), "Batch")
                if edit.kind == "batch_texture":
                    value = 255 if edit.value == 255 and type(edit.value) is int else _index(edit.value, min(255, len(model.textures)), "Texture slot")
                    out[offset] = value
                elif edit.kind == "frame":
                    out[offset + 7] = _index(edit.value, 256, "Raw texture frame offset")
                else:
                    if type(edit.value) is not int or not 0 <= edit.value <= 0xFFFFFFFF:
                        raise ValueError("Flags must be an unsigned32 integer")
                    struct.pack_into(">I", out, offset + 8, edit.value)
            else:
                raise ValueError("Unsupported material operation")
        except struct.error as error:
            raise ValueError(str(error)) from error
    # track_tex_anim runs only while numberOfAnimatedTextures (0x1E) is nonzero.
    animated = animated_batches(LevelModel.from_bytes(bytes(out)))
    if (struct.unpack_from(">h", out, 0x1E)[0] > 0) != (animated > 0):
        struct.pack_into(">h", out, 0x1E, animated)
    result = bytes(out)
    validate_material_edit(original if original is not None else raw, result, refs)
    return result


def material_changes(base: LevelModel, new: LevelModel) -> tuple[str, ...]:
    rows: list[str] = []
    for i, (a, b) in enumerate(zip(base.textures, new.textures)):
        if a != b:
            rows.append(f"Texture slot {i}: ID {a.texture_id} → {b.texture_id}; surface {a.surface_type} → {b.surface_type} ({len(slot_uses(new, i))} batch uses)")
    for a, b in zip(base.segments, new.segments):
        for i, (x, y) in enumerate(zip(a.batches, b.batches)):
            if x != y:
                rows.append(f"Segment {a.index} batch {i}: slot {x.texture_index} → {y.texture_index}; frame offset {x.texture_offset} → {y.texture_offset}; flags 0x{x.flags:08X} → 0x{y.flags:08X}")
        for i in np.flatnonzero(np.any(a.uvs != b.uvs, axis=(1, 2))):
            rows.append(f"Segment {a.index} triangle {i} UV: {a.uvs[i].tolist()} → {b.uvs[i].tolist()}")
        for i in np.flatnonzero(a.triangle_flags != b.triangle_flags):
            rows.append(f"Segment {a.index} triangle {i} flags: 0x{a.triangle_flags[i]:02X} → 0x{b.triangle_flags[i]:02X}")
        for i in np.flatnonzero(np.any(a.colors != b.colors, axis=1)):
            rows.append(f"Segment {a.index} vertex {i} RGBA: {a.colors[i].tolist()} → {b.colors[i].tolist()}")
    return tuple(rows)


def pick_track_face(model: LevelModel, origin: np.ndarray, direction: np.ndarray,
                    *, segment: int = -1, cull_backfaces: bool = False,
                    batch: tuple[int, int] | None = None) -> tuple[int, int] | None:
    """Closest triangle from visible batches, respecting optional backface culling."""
    if not np.all(np.isfinite(origin)) or not np.all(np.isfinite(direction)) or np.linalg.norm(direction) < 1e-10:
        return None
    best: tuple[float, int, int] | None = None
    for s in model.segments:
        if segment >= 0 and segment != s.index:
            continue
        points = np.asarray(s.vertices[s.indices], np.float64)
        e1, e2 = points[:, 1] - points[:, 0], points[:, 2] - points[:, 0]
        p = np.cross(direction, e2)
        det = np.einsum("ij,ij->i", e1, p)
        inv = np.divide(1., det, out=np.zeros_like(det), where=np.abs(det) > 1e-9)
        t = origin - points[:, 0]
        u = np.einsum("ij,ij->i", t, p) * inv
        q = np.cross(t, e1)
        v = q @ direction * inv
        distance = np.einsum("ij,ij->i", e2, q) * inv
        valid = (np.abs(det) > 1e-9) & (u >= -1e-7) & (v >= -1e-7) & (u + v <= 1 + 1e-7) & (distance >= 0)
        if cull_backfaces:
            valid &= (det > 1e-9) | ((s.triangle_flags & 0x40) != 0)
        for i, b in enumerate(s.batches):
            if b.hidden or (batch is not None and batch != (s.index, i)):
                valid[b.faces_offset:(s.batches + (s.terminal_batch,))[i + 1].faces_offset] = False
        hits = np.flatnonzero(valid)
        if len(hits):
            face = int(hits[np.argmin(distance[hits])])
            candidate = float(distance[face]), s.index, face
            if best is None or candidate < best:
                best = candidate
    return best[1:] if best else None
