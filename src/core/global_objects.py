"""Fixed-layout shared object definitions, source-traced fields and references.

Local sources: structs.h:ObjectHeader (0x78; shadowBottom is 0x46 despite
its stale comment); objects.c:891-920,1934-2147,2290-2418,3480-3640,
7879-7899,10458-10594; tracks.c:2328-2349,3421-3461,3565-3566.
Unknowns, allocation flags, behavior/type/counts, pointers and tail data stay
byte-exact. This module does not enable behavior conversion or asset creation.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import struct
from typing import TYPE_CHECKING

from src.core.export_report import AssetDiff, ExportReport, make_export_report
from src.core.objects import BEHAVIOR_NAMES, ObjectDefinition
from src.core.rom import AssetTable, AssetType, RomImage
from src.core.object_models import ObjectLibrary
from src.core.object_dependencies import DefinitionUse
from src.core.textures import load_sprite, load_texture

if TYPE_CHECKING:
    from src.core.editing import EditSession


@dataclass(frozen=True)
class HeaderField:
    key: str
    label: str
    offset: int
    format: str
    minimum: float
    maximum: float
    help: str
    mask: int = 0  # Nonzero: a 0/1 flag stored in these bits of the field.

    def read(self, raw: bytes) -> int | float:
        value = struct.unpack_from('>'+self.format, raw, self.offset)[0]
        return int(bool(value & self.mask)) if self.mask else value

    def write(self, raw: bytes, value: int | float) -> bytes:
        if (type(value) not in (int, float) or not self.minimum <= value <= self.maximum
                or not math.isfinite(value)
                or self.format != 'f' and type(value) is not int):
            raise ValueError(f'{self.label}: choose {self.minimum:g}..{self.maximum:g}')
        out = bytearray(raw)
        if self.mask:
            stored = struct.unpack_from('>'+self.format, raw, self.offset)[0]
            value = stored | self.mask if value else stored & ~self.mask
        struct.pack_into('>'+self.format, out, self.offset, value)
        return bytes(out)


FIELDS: tuple[HeaderField, ...] = (
    HeaderField('scale', 'Base scale', 0x0C, 'f', .001, 64,
        'Shared starting scale; per-entry size and behavior code can multiply or override it. Editor range 0.001..64.'),
    HeaderField('draw_distance', 'Draw distance', 0x4E, 'h', 0, 32767,
        'Game units. 0 skips this distance cutoff; fade begins at 80%. Four-player rendering halves it. Editor preview does not cull by it.'),
    HeaderField('ambient', 'Ambient lighting', 0x28, 'f', 0, 1,
        'Ambient factor used by shaded 3D models; game lighting can override it. Preview uses neutral lighting.'),
    HeaderField('diffuse', 'Diffuse lighting', 0x2C, 'f', 0, 1.999,
        'Directional diffuse factor, below 2 as in the runtime lighting controls. Preview uses neutral lighting.'),
    HeaderField('light_red', 'Light red', 0x3A, 'B', 0, 255, 'RGB override used when light intensity is nonzero.'),
    HeaderField('light_green', 'Light green', 0x3B, 'B', 0, 255, 'RGB override used when light intensity is nonzero.'),
    HeaderField('light_blue', 'Light blue', 0x3C, 'B', 0, 255, 'RGB override used when light intensity is nonzero.'),
    HeaderField('light_intensity', 'Light intensity', 0x3D, 'B', 0, 255, '0 retains normal game light initialization; nonzero enables this RGB/intensity override.'),
    HeaderField('light_angle_y', 'Light angle Y (raw)', 0x3E, 'h', -32768, 32767, 'Signed binary angle; 65536 units per revolution.'),
    HeaderField('light_angle_z', 'Light angle Z (raw)', 0x40, 'h', -32768, 32767, 'Signed binary angle; 65536 units per revolution.'),
    HeaderField('directional', 'Directional point lighting', 0x71, 'B', 0, 1,
        'Requires a shaded 3D behavior and models with generated normals. Changes the game point-light rendering mode.'),
    HeaderField('shadow_scale', 'Shadow scale', 0x04, 'f', 0, 64, 'Scale for existing shadow allocation/group. 0 suppresses its projected area; does not create a shadow system.'),
    # 0x46/0x48 are read only by the water-effect projection (tracks.c:3565); the shadow uses 0x42/0x44.
    HeaderField('shadow_bottom', 'Water-effect bottom offset', 0x46, 'h', -32768, 32767,
        'Lower bound of the water-ripple projection relative to object Y (tracks.c:3565). Must stay below the top offset.'),
    HeaderField('shadow_top', 'Water-effect top offset', 0x48, 'h', -32768, 32767, 'Upper bound of the water-ripple projection relative to object Y.'),
    HeaderField('shadow_low', 'Shadow bottom offset', 0x42, 'h', -32768, 32767,
        'Lower bound of the shadow projection relative to object Y (tracks.c:3488). Must stay below the shadow top.'),
    HeaderField('shadow_high', 'Shadow top offset', 0x44, 'h', -32768, 32767, 'Upper bound of the shadow projection relative to object Y (tracks.c:3487).'),
    HeaderField('shadow_group', 'Shadow group', 0x32, 'h', 0, 2,
        '0 none, 1 scenery (built once at level start; static objects only), 2 actors (every frame). '
        'Only behaviours that draw shadows use it (obj_init_property_flags).'),
    HeaderField('shadow_texture', 'Shadow texture', 0x34, 'H', 0, 0xFFFF, 'Texture ID; add 32768 (0x8000) for a 3D texture.'),
    HeaderField('water_group', 'Water-effect group', 0x36, 'h', 0, 2,
        '0 none, 1 scenery (skipped beyond 768 units), 2 actors. Needs the Water effect flag and a behaviour with water effects (racers, weapons).'),
    HeaderField('water_texture', 'Water-effect texture', 0x38, 'H', 0, 0xFFFF, 'Texture ID; add 32768 (0x8000) for a 3D texture.'),
    HeaderField('water_speed', 'Water-effect animation speed', 0x00, 'i', 0, 0x7FFF00,
        'Animation frames per tick in 1/65536 units (objects.c:2408); stock 16384 is a quarter frame per tick.'),
    HeaderField('cull_radius', 'Cull radius', 0x50, 'h', 0, 32767,
        'Bounding radius (× scale) for off-screen culling. 0 tests only the centre point, so large objects pop at the screen edge. Above 1000 the object draws regardless of track visibility (tracks.c:1783).'),
    HeaderField('egg_attach', 'Held egg attach point', 0x58, 'b', -1, 127,
        'Model attach point where a racer carries an egg in the egg challenge (racer.c:6967). -1 = none.'),
    HeaderField('misc_0', 'MISC asset 1', 0x5C, 'B', 0, 69,
        'Racers: acceleration curve (MISC 34-45). Dinosaurs: footsteps (46-47). Replacements must be the same kind of MISC table.'),
    HeaderField('misc_1', 'MISC asset 2', 0x5D, 'B', 0, 69, 'Racers: collision spheres (MISC 51-55). Replacements must be the same kind.'),
    HeaderField('misc_2', 'MISC asset 3', 0x5E, 'B', 0, 69, 'Bosses: footsteps (MISC 48-50). Replacements must be the same kind.'),
    HeaderField('misc_3', 'MISC asset 4', 0x5F, 'B', 0, 69, 'Unused by known behaviours. Replacements must be the same kind.'),
    HeaderField('uv_texture', 'UV scroll texture', 0x72, 'B', 0, 255,
        'Model texture slot whose UVs scroll (objects.c:4172); 255 = off. Scrolling changes the shared model, so every instance adds speed.'),
    HeaderField('uv_model', 'UV scroll model', 0x73, 'B', 0, 255, 'Model (artwork slot) to scroll; 255 = all, allowed only with one model.'),
    HeaderField('uv_u', 'UV scroll U', 0x74, 'b', -128, 127, 'U scroll per tick in 1/32 texel.'),
    HeaderField('uv_v', 'UV scroll V', 0x75, 'b', -128, 127, 'V scroll per tick in 1/32 texel.'),
    HeaderField('flag_hidden', 'Flag: not drawn (logic object)', 0x30, 'H', 0, 1, 'Skipped by the world render pass (checkpoints, triggers).', 0x01),
    HeaderField('flag_water', 'Flag: water effect', 0x30, 'H', 0, 1, 'Enables water-effect rendering (tracks.c:1791).', 0x10),
    HeaderField('flag_no_tt', 'Flag: removed in Time Trial', 0x30, 'H', 0, 1, 'Freed when a time trial starts (objects.c:1381).', 0x20),
    HeaderField('flag_no_mp', 'Flag: removed in multiplayer', 0x30, 'H', 0, 1, 'Freed with two or more players (objects.c:1384).', 0x40),
    HeaderField('flag_sort', 'Flag: draw-order bias', 0x30, 'H', 0, 1, 'Sorted as if 16,000 units closer (effects, lights).', 0x80),
    HeaderField('shadow_outer', 'Shadow cutoff distance', 0x4A, 'h', 0, 32767, 'Outside this distance the single-player shadow is omitted (source name shadowFadeMin).'),
    HeaderField('shadow_inner', 'Shadow fade-start distance', 0x4C, 'h', 0, 32767, 'Fade starts here if below cutoff; otherwise the shadow has a hard cutoff (source name shadowFadeMax).'),
    HeaderField('water_scale', 'Water-effect scale', 0x08, 'f', 0, 64, 'Scale for an existing behavior water effect; no new group, emitter or allocation is enabled.'),
)
FIELD_BY_KEY = {field.key: field for field in FIELDS}
FLAG_MASK = 0x01 | 0x10 | 0x20 | 0x40 | 0x80  # Bits 0x02/0x04/0x08 and 0x100+ have no known reader.
MISC_KINDS = (frozenset(range(33, 46)), frozenset((46, 47, 48, 49, 50)), frozenset(range(51, 56)))
TEXTURE_FIELDS = ('shadow_texture', 'water_texture')
# Both IDs are bytes in the header; the live table counts are checked in _check_new_fields.
PARTICLE_BEHAVIOURS = 255
PARTICLE_DESCRIPTORS = 255


def array_fields(raw: bytes) -> tuple[HeaderField, ...]:
    """In-place fields of this header's own particle and vehicle-part arrays (counts never change)."""
    out: list[HeaderField] = []
    start = struct.unpack_from('>I', raw, 0x1C)[0]
    for i in range(raw[0x57]):
        base = start + 8 * i
        if base < 0x78 or base + 8 > len(raw):
            break
        if raw[base:base+2] == b'\xff\xff':
            out += [HeaderField(f'particle_{i}_behaviour', f'Particle {i + 1}: emitter behaviour', base+2, 'B', 0, PARTICLE_BEHAVIOURS-1,
                                'Particle behaviour (section 42); the emitter position comes from the behaviour.'),
                    HeaderField(f'particle_{i}_descriptor', f'Particle {i + 1}: particle', base+3, 'B', 0, PARTICLE_DESCRIPTORS-1,
                                'Particle descriptor (section 40).')]
        else:
            out += [HeaderField(f'particle_{i}_behaviour', f'Particle {i + 1}: emitter behaviour', base, 'B', 0, PARTICLE_BEHAVIOURS-1,
                                'Particle behaviour (section 42). Which emitters fire is decided by the object\'s behaviour code.'),
                    HeaderField(f'particle_{i}_descriptor', f'Particle {i + 1}: particle', base+1, 'B', 0, PARTICLE_DESCRIPTORS-1,
                                'Particle descriptor (section 40).')]
            out += [HeaderField(f'particle_{i}_{axis}', f'Particle {i + 1}: {axis.upper()} offset', base+2+2*n, 'h', -32768, 32767,
                                'Emitter position relative to the object.') for n, axis in enumerate('xyz')]
    count = raw[0x56] if 1 <= raw[0x56] <= 9 else 0
    parts, points = struct.unpack_from('>II', raw, 0x14)
    for i in range(count):
        if parts >= 0x78 and parts + 4 * i + 4 <= len(raw):
            out.append(HeaderField(f'part_{i}_header', f'Vehicle part {i + 1}: object header', parts + 4 * i, 'i', 0, 511,
                                   'Header drawn at this attach point. The replacement must use the same artwork type.'))
        if points >= 0x78 and points + i + 1 <= len(raw):
            out.append(HeaderField(f'part_{i}_point', f'Vehicle part {i + 1}: attach point', points + i, 'b', 0, 127,
                                   'Model attach point for this part.'))
    return tuple(out)


GROUPS = (('Scale and drawing', ('scale', 'draw_distance', 'cull_radius')),
          ('Lighting', ('ambient', 'diffuse', 'light_', 'directional')),
          ('Shadow', ('shadow_scale', 'shadow_low', 'shadow_high', 'shadow_outer', 'shadow_inner', 'shadow_group',
                      'shadow_texture')),
          ('Water effect', ('water_', 'shadow_bottom', 'shadow_top')),
          ('Flags', ('flag_',)), ('MISC assets and held egg', ('misc_', 'egg_attach')),
          ('UV scrolling', ('uv_',)), ('Particle emitters', ('particle_',)), ('Vehicle parts', ('part_',)))


def field_group(field: HeaderField) -> str:
    for name, prefixes in GROUPS:
        if any(field.key == p or (p.endswith('_') and field.key.startswith(p)) for p in prefixes):
            return name
    return 'Other'


def all_fields(raw: bytes) -> tuple[HeaderField, ...]:
    return FIELDS + array_fields(raw)


def field_for(raw: bytes, key: str) -> HeaderField | None:
    return FIELD_BY_KEY.get(key) or next((f for f in array_fields(raw) if f.key == key), None)
MODEL_TYPES = ('3D model', 'Billboard sprite', 'Vehicle-part sprite', 'Unknown type 3', 'Texture / special')
# Exact SHADED cases in obj_init_property_flags; attachment-only headers can
# bypass that initializer, so point-light enabling also excludes those below.
SHADED = frozenset(BEHAVIOR_NAMES.index('BHV_'+name) for name in (
    'RACER', 'SCENERY', 'DINO_WHALE', 'HIT_TESTER', 'HIT_TESTER_2', 'SNOWBALL',
    'SNOWBALL_2', 'STOPWATCH_MAN', 'BRIDGE_WHALE_RAMP', 'SEA_MONSTER', 'UNK_30',
    'UNK_3F', 'ANIMATED_OBJECT', 'VEHICLE_ANIMATION', 'PARK_WARDEN_2', 'WIZPIG_SHIP',
    'ANIMATED_OBJECT_4', 'PIG_ROCKETEER', 'CHARACTER_SELECT', 'TROPHY_CABINET',
    'DYNAMIC_LIGHT_OBJECT_2', 'ROCKET_SIGNPOST', 'ROCKET_SIGNPOST_2', 'UNK_5B',
    'PARK_WARDEN', 'FROG', 'UNK_72'))


class ObjectResources:
    """Lazy validation of existing artwork; never changes resource assets."""
    def __init__(self, source: RomImage) -> None:
        self.source = source
        self.library = ObjectLibrary(source)
        self._signatures: dict[tuple[int, int], tuple[int, ...]] = {}
        self.attachment_headers: set[bytes] = set()
        stock = RomImage.count(source, AssetType.OBJECTS)  # New object types are checked as copies of these.
        for i in range(stock):
            raw = RomImage.read_asset(source, AssetType.OBJECTS, i)
            start = struct.unpack_from('>I', raw, 0x14)[0]
            for offset in range(raw[0x56]):
                if start < 0x78 or start+(offset+1)*4 > len(raw):
                    raise ValueError('Protected attachment array exceeds its header')
                target = struct.unpack_from('>i', raw, start+offset*4)[0]
                if 0 <= target < stock:
                    self.attachment_headers.add(RomImage.read_asset(source, AssetType.OBJECTS, target))

    def signature(self, kind: int, index: int) -> tuple[int, ...]:
        key = kind, index
        if key in self._signatures:
            return self._signatures[key]
        if kind == 0:
            if not 0 <= index < self.source.count(AssetType.OBJECT_MODELS):
                raise ValueError('3D model ID is outside the object-model table')
            model = self.library.model(index)
            raw = model.raw_data
            attach = struct.unpack_from('>h', raw, 0x18)[0]
            spheres = struct.unpack_from('>h', raw, 0x20)[0]
            for pointer, count, width in ((0x14, attach, 2), (0x1C, spheres, 2)):
                start = struct.unpack_from('>I', raw, pointer)[0]
                if count < 0 or count and (start < 0x58 or start+count*width > len(raw)):
                    raise ValueError('Model attachment/collision array is outside the model')
            if spheres % 2:
                raise ValueError('Model collision-sphere array needs pairs')
            if attach:
                start = struct.unpack_from('>I', raw, 0x14)[0]
                vertices = struct.unpack_from('>'+str(attach)+'h', raw, start)
                if any(v < 0 or v >= len(model.mesh.segments[0].vertices) for v in vertices):
                    raise ValueError('Model attachment vertex is outside its vertex array')
            clips = self.library.clip_count(index)
            for clip in range(clips):
                self.library.clip(index, clip)
            lit = int(model.uses_normals)
            value = clips, attach, spheres, lit, len(raw)
        elif kind in (1, 2):
            if not 0 <= index < self.source.count(AssetType.SPRITES):
                raise ValueError('Sprite ID is outside the sprite table')
            sprite = load_sprite(self.source, index)
            for tile in {tile for frame in range(sprite.frame_count) for tile in sprite.texture_ids(frame)}:
                load_texture(self.source, tile, asset_type=AssetType.TEXTURES_2D)
            value = (sprite.frame_count,)
        elif kind == 4:
            if not 0 <= index <= 0xFFFF:
                raise ValueError('Texture reference needs a 16-bit encoded texture ID')
            texture = load_texture(self.source, index & 0x7FFF,
                asset_type=AssetType.TEXTURES_3D if index & 0x8000 else AssetType.TEXTURES_2D)
            value = (len(texture.frames),)
        else:
            raise ValueError('This model type has no verified artwork writer')
        self._signatures[key] = value
        return value

    def compatible(self, kind: int, before: int, after: int) -> None:
        if before == after:
            return
        old, new = self.signature(kind, before), self.signature(kind, after)
        if kind == 0:
            # An animation number past the last clip plays the last one (object_models.c:970), so more clips are fine.
            if bool(old[0]) != bool(new[0]) or new[0] < old[0] or new[1] < old[1] or new[2] < old[2] or new[3] != old[3]:
                raise ValueError('3D replacement must keep the original animation clips and lighting layout, '
                    'and retain attachment/collision-sphere capacity')
        elif new[0] < old[0]:
            raise ValueError('Replacement needs at least the original sprite/texture frame count')


def model_array(raw: bytes) -> tuple[int, int]:
    definition = ObjectDefinition.from_bytes(raw, 0)
    return struct.unpack_from('>I', raw, 0x10)[0], len(definition.model_ids)


def edit_definition(raw: bytes, key: str, value: int | float) -> bytes:
    """Write one draft scalar/reference; cross-field checks happen at preview."""
    field = field_for(raw, key)
    if field is not None:
        return field.write(raw, value)
    if key.startswith('model_'):
        try:
            slot = int(key[6:])
        except ValueError as error:
            raise ValueError('Invalid artwork slot') from error
        start, count = model_array(raw)
        if type(value) is not int or not 0 <= value <= 0xFFFF or not 0 <= slot < count:
            raise ValueError('Invalid artwork slot or ID')
        out = bytearray(raw)
        struct.pack_into('>I', out, start+slot*4, value)
        return bytes(out)
    raise ValueError('This header field is protected')


def validate_definition(original: bytes, raw: bytes, resources: ObjectResources) -> ObjectDefinition:
    if len(raw) != len(original):
        raise ValueError('Global object definition must keep its exact asset length')
    old = ObjectDefinition.from_bytes(original, 0)
    new = ObjectDefinition.from_bytes(raw, 0)
    writable: set[int] = set()
    for field in all_fields(original):
        size = struct.calcsize('>'+field.format)
        writable.update(range(field.offset, field.offset+size))
        if raw[field.offset:field.offset+size] != original[field.offset:field.offset+size] and field.read(raw) != field.read(original):
            field.write(raw, field.read(raw))
    if (struct.unpack_from('>H', raw, 0x30)[0] ^ struct.unpack_from('>H', original, 0x30)[0]) & ~FLAG_MASK:
        raise ValueError('Object flags with no known meaning (0x02, 0x04, 0x08, 0x100 and up) are protected')
    _check_new_fields(original, raw, new, resources)
    start, count = model_array(original)
    # Model arrays may not overlap another tail array, even if a corrupt header
    # would otherwise pass its model-offset parser.
    tail = [(struct.unpack_from('>I', original, p)[0], original[n]*stride)
            for p, n, stride in ((0x14, 0x56, 4), (0x18, 0x56, 1), (0x1C, 0x57, 8), (0x24, 0x5A, 24))]
    if count and any(size and max(start, p) < min(start+count*4, p+size) for p, size in tail):
        raise ValueError('Object artwork array overlaps protected data')
    writable.update(range(start, start+count*4))
    if any(a != b and i not in writable for i, (a, b) in enumerate(zip(original, raw))):
        raise ValueError('Behavior, type, flags, counts, pointers, unknown bytes and tail data are protected')
    if any(raw[i:i+2] != original[i:i+2] for i in (0x46, 0x48)) and struct.unpack_from('>h', raw, 0x46)[0] >= struct.unpack_from('>h', raw, 0x48)[0]:
        raise ValueError('Water-effect bottom must be below its top')
    if any(raw[i:i+2] != original[i:i+2] for i in (0x42, 0x44)) and struct.unpack_from('>h', raw, 0x42)[0] >= struct.unpack_from('>h', raw, 0x44)[0]:
        raise ValueError('Shadow bottom must be below shadow top')
    if raw[0x71] != original[0x71] and raw[0x71]:
        if new.model_type != 0 or new.behavior_id not in SHADED or not new.model_ids or original in resources.attachment_headers:
            raise ValueError('Directional point lighting requires a shaded 3D behavior')
        if any(not resources.signature(0, index)[3] for index in new.model_ids):
            raise ValueError('Directional point lighting requires lit 3D models')
    for before, after in zip(old.model_ids, new.model_ids):
        resources.compatible(old.model_type, before, after)
    return new


def _check_new_fields(original: bytes, raw: bytes, new: ObjectDefinition, resources: ObjectResources) -> None:
    """Cross-checks for the Phase 6 fields; only values that changed are checked."""
    def changed(key: str) -> bool:
        field = field_for(original, key)
        return field is not None and field.read(raw) != field.read(original)
    if new.behavior == 'BHV_RACER' and (changed('flag_no_tt') or changed('flag_no_mp')):
        raise ValueError('Racers are already spawned when these flags remove objects (objects.c:1381), so the race would lose its racers')
    for key in TEXTURE_FIELDS:
        if changed(key):
            value = int(FIELD_BY_KEY[key].read(raw))
            kind = AssetType.TEXTURES_3D if value & 0x8000 else AssetType.TEXTURES_2D
            if (value & 0x7FFF) >= resources.source.count(kind):
                raise ValueError(f'{FIELD_BY_KEY[key].label}: texture {value & 0x7FFF} is outside the '
                                 f'{"3D" if value & 0x8000 else "2D"} texture table')
            try:
                resources.signature(4, int(FIELD_BY_KEY[key].read(raw)))
            except Exception as error:
                raise ValueError(f'{FIELD_BY_KEY[key].label}: {error}') from error
    attach_points = None
    if new.model_type == 0 and new.model_ids:
        attach_points = min(resources.signature(0, index)[1] for index in new.model_ids)
    if changed('egg_attach') and raw[0x58] != 0xFF:
        if attach_points is None or not 0 <= struct.unpack_from('>b', raw, 0x58)[0] < attach_points:
            raise ValueError(f'Held egg attach point must be -1 or below the models\' {attach_points or 0} attach points')
    for slot in range(4):
        if changed(f'misc_{slot}'):
            before, after = original[0x5C + slot], raw[0x5C + slot]
            kind = next((k for k in MISC_KINDS if before in k), None)
            if kind is None or after not in kind:
                raise ValueError(f'MISC asset {slot + 1}: a replacement must be the same kind of MISC table as {before}')
    if changed('uv_texture') and raw[0x72] != 0xFF:
        if new.model_type != 0 or not new.model_ids:
            raise ValueError('UV scrolling needs a 3D model')
        slots = min(len(resources.library.model(index).mesh.textures) for index in new.model_ids)
        if raw[0x72] >= slots:
            raise ValueError(f'UV scroll texture must be 255 or below the models\' {slots} texture slots')
    if changed('uv_model'):
        if raw[0x73] == 0xFF and len(new.model_ids) > 1:
            raise ValueError('UV scroll model 255 (all) is only safe with one model; choose a slot')
        if raw[0x73] != 0xFF and raw[0x73] >= len(new.model_ids):
            raise ValueError(f'UV scroll model must be below the {len(new.model_ids)} artwork slots')
    objects = resources.source.count(AssetType.OBJECTS)
    for field in array_fields(original):
        if not changed(field.key):
            continue
        value = field.read(raw)
        if field.key.endswith('_header'):
            before = field.read(original)
            if not 0 <= value < objects:
                raise ValueError(f'{field.label}: header {value} does not exist')
            old_type = RomImage.read_asset(resources.source, AssetType.OBJECTS, before)[0x53] if 0 <= before < objects else None
            if RomImage.read_asset(resources.source, AssetType.OBJECTS, value)[0x53] != old_type:
                raise ValueError(f'{field.label}: the replacement header must use the same artwork type')
        elif field.key.endswith('_behaviour') and value >= resources.source.count(AssetType.PARTICLE_BEHAVIORS):
            raise ValueError(f'{field.label}: emitter {value} does not exist')
        elif field.key.endswith('_descriptor') and value >= resources.source.count(AssetType.PARTICLES):
            raise ValueError(f'{field.label}: particle {value} does not exist')
        elif field.key.endswith('_point') and (attach_points is None or value >= attach_points):
            raise ValueError(f'{field.label}: must be below the models\' {attach_points or 0} attach points')


def definition_changes(before: bytes, after: bytes) -> tuple[str, ...]:
    fields = tuple(f'{f.label}: {f.read(before):g} → {f.read(after):g}' for f in all_fields(before) if f.read(before) != f.read(after))
    old, new = ObjectDefinition.from_bytes(before, 0), ObjectDefinition.from_bytes(after, 0)
    return fields+tuple(f'Artwork slot {i}: {a} → {b}' for i, (a, b) in enumerate(zip(old.model_ids, new.model_ids)) if a != b)


def definition_uses(session: EditSession) -> dict[int, DefinitionUse]:
    return session.definition_uses


def global_diff(session: EditSession, index: int, raw: bytes, uses: dict[int, DefinitionUse]) -> AssetDiff:
    original = session.original_asset(AssetType.OBJECTS, index)
    name = session.database.definitions[index].name
    return AssetDiff(34, index, f'Global object {index}: {name}', len(original), len(raw),
        len(original), len(raw), uses[index].levels, definition_changes(original, raw)+(
        f'Known placed instances: {uses[index].instances}; maps: '+', '.join(map(str, uses[index].maps)),
        'Shared definition; compiled spawns, racers and menu/cutscene code may add uses. Header size and array counts unchanged.'))


@dataclass(frozen=True)
class GlobalObjectPlan:
    signature: str
    before: tuple[tuple[int, bytes], ...]
    after: tuple[tuple[int, bytes], ...]
    report: ExportReport


def plan_global_objects(session: EditSession, drafts: dict[int, bytes]) -> GlobalObjectPlan:
    session._require_idle()
    updates: dict[int, bytes] = {}
    for index, raw in drafts.items():
        if type(index) is not int or not 0 <= index < session.object_header_count or type(raw) is not bytes:
            raise ValueError('Invalid shared object definition')
        session._validate_asset((AssetType.OBJECTS, index), raw)
        if session.current_asset(AssetType.OBJECTS, index) != raw:
            updates[index] = raw
    signature = session._signature()
    sections, old_report = session._prepare_export()
    previous_layout_errors = make_export_report(session.rom, sections, old_report.assets, rom_size=session.rom_size).errors
    sections = list(sections)
    stock = session.rom.count(AssetType.OBJECTS)
    current = {i: raw for (section, i), raw in session._assets.items() if section == AssetType.OBJECTS}
    current.update({i: raw for i, raw in updates.items() if i < stock})
    current = {i: raw for i, raw in current.items() if raw != session.original_asset(AssetType.OBJECTS, i)}
    added = {stock + i: raw for i, raw in enumerate(session.section_appends(AssetType.OBJECTS))}
    added.update({i: raw for i, raw in updates.items() if i >= stock})
    uses = definition_uses(session)
    data = bytearray(sections[34])
    table = AssetTable.parse(sections[33], len(data))  # Includes the new object types.
    for index, raw in updates.items():
        span = table.span(index)
        data[span.start:span.end] = raw
    sections[34] = bytes(data)
    report = make_export_report(session.rom, tuple(sections),
        tuple(d for d in old_report.assets if d.section != 34)+tuple(global_diff(session, i, raw, uses) for i, raw in sorted(current.items()))
        + tuple(session.object_type_diff(i, raw, uses) for i, raw in sorted(added.items())), rom_size=session.rom_size)
    report = report.retain_validation_errors(old_report, previous_layout_errors)
    if not report.can_export:
        raise ValueError('; '.join(report.errors))
    return GlobalObjectPlan(signature,
        tuple((i, session.current_asset(AssetType.OBJECTS, i)) for i in sorted(updates)),
        tuple(sorted(updates.items())), report)
