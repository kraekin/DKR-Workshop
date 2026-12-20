"""Particle descriptors (section 41) and emitter behaviours (section 43): layouts, checks, preview model.

Sources (decomp): particles.h:6-186 (ParticleDescriptor 0x18, ParticleBehaviour
0xA0, flag bits), particles.c:258-288 (whole sections loaded once; counts end
at the table's -1; offsets become pointers in RAM; behaviour colour loops are
MISC indices), particles.c:958-1701 (emission), 1945-2357 (simulation),
objects.c:2364 (object headers pair a behaviour with a descriptor, 8-bit IDs).

New entries can be appended: nothing in the game sizes these tables by a
constant. IDs are stored in 8 bits, so each table stops at 255 entries.
No Qt or GL here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
import struct
from typing import TYPE_CHECKING

from src.core.data_schema import Field, Schema, make_validator, register_schema
from src.core.rom import AssetType
from src.core.section_writer import SectionSpec, register

if TYPE_CHECKING:
    from src.core.editing import EditSession

DESCRIPTORS, BEHAVIOURS = AssetType.PARTICLES, AssetType.PARTICLE_BEHAVIORS
MAX_ENTRIES = 255  # Object headers store both IDs in a byte (objects.c:2364).
KIND_TRI, KIND_RECT, KIND_LINE, KIND_POINT, KIND_SPRITE = 1, 2, 3, 4, 128
KINDS = ((KIND_TRI, "Triangle"), (KIND_RECT, "Rectangle"), (KIND_LINE, "Line (ribbon)"), (KIND_POINT, "Point (trail tube)"),
         (KIND_SPRITE, "Sprite"))
MOVEMENTS = ((0, "Basic"), (1, "Basic"), (2, "Accelerating"), (3, "Attached to parent"), (4, "Basic (parent)"), (5, "Forward"))
GRAVITY = (0.0, 0.1, 0.2, 0.3, 0.45, 0.525, 0.6, 0.8)  # particles.c:97
DESCRIPTOR_LOCKED_FLAGS = 0x0008 | 0x0780 | 0x2000 | 0x8000  # runtime state or no reader
BEHAVIOUR_FLAG_LINE, BEHAVIOUR_FLAG_POINT = 0x4000, 0x0400
BEHAVIOUR_LOCKED_FLAGS = 0x0100 | 0x0200 | 0x2000 | 0x8000 | 0xFFFF0000 | BEHAVIOUR_FLAG_LINE | BEHAVIOUR_FLAG_POINT
RANDOM_LOCKED_FLAGS = 0x8 | 0x80 | 0xFF000000
COLOUR_CYCLES = frozenset(range(57, 64))
FIXED = 1 / 65536


def _flag(key: str, label: str, offset: int, kind: str, mask: int, note: str) -> Field:
    return Field(key, label, offset, kind, mask=mask, enum=((0, "Off"), (1, "On")), note=note)


DESCRIPTOR = Schema(DESCRIPTORS, None, "Particle", 0x18, (
    Field("kind", "Kind", 0, "u8", enum=KINDS, note="How the particle is drawn. Lines and points must stay lines and "
          "points: their emitters are built for them (particles.c:1200, 1331)."),
    Field("movement", "Movement", 1, "u8", enum=MOVEMENTS, note="Basic: velocity plus gravity. Accelerating adds the "
          "emitter's movement value as acceleration. Forward keeps flying along its heading (particles.c:1918)."),
    _flag("anim_forward", "Animate forward", 2, "u16", 0x0001, "Step through the texture or sprite frames."),
    _flag("anim_backward", "Animate backward", 2, "u16", 0x0002, "Step backwards; with forward it ping-pongs."),
    _flag("anim_loop", "Loop animation", 2, "u16", 0x0004, "Wrap around at the end instead of stopping."),
    Field("gravity", "Gravity", 2, "u16", mask=0x0070, enum=tuple((i, f"{g:g}") for i, g in enumerate(GRAVITY)),
          note="Downward pull per tick (particles.c:97)."),
    _flag("shaded", "Shaded by parent", 2, "u16", 0x0800, "Brightness follows the parent object's shading."),
    _flag("early_pass", "Draw before water", 2, "u16", 0x1000, "Translucent particles draw before transparent track parts."),
    _flag("along_velocity", "Line along velocity", 2, "u16", 0x4000, "Lines only: the ribbon follows the motion."),
    Field("texture", "Texture / sprite", 4, "u16", reference="particle_texture",
          note="Sprites: sprite ID. Other kinds: texture ID; add 32768 for the 3D table. "
               "65535 (no texture) only for lines and points."),
    Field("frame_step", "Frame speed", 6, "s16", minimum=0, scale=1 / 256,
          note="Frames per tick (stored in 1/256). 0 keeps one frame."),
    Field("life", "Lifetime", 8, "s16", minimum=1, unit="ticks", note="Ticks the particle lives (60 per second)."),
    Field("life_range", "Lifetime jitter", 0x0A, "s16", minimum=0,
          note="± random ticks. For lines the top 6 bits choose the ribbon axis (0 X, 1 Y, 2 Z) instead."),
    Field("opacity", "Start opacity", 0x0C, "u8", note="255 = solid. Below 255 the particle is drawn translucent."),
    Field("opacity_end", "End opacity", 0x0D, "u8", note="Opacity reached at the end of the particle's life."),
    Field("opacity_delay", "Fade delay", 0x0E, "s16", minimum=0, unit="ticks", note="Ticks before the fade starts."),
    Field("scale", "Size", 0x10, "f32", minimum=0, maximum=64, note="Multiplies the emitter's size. Lines: half-width; points: tube radius."),
    Field("r", "Red", 0x14, "u8"), Field("g", "Green", 0x15, "u8"), Field("b", "Blue", 0x16, "u8"),
    Field("a", "Tint", 0x17, "u8", note="Tint strength (0 = untinted)."),
), count=1, colours=(("r", "g", "b"),), source="particles.h:112 ParticleDescriptor, particles.c:1483-1610",
    thumbnail=lambda raw, record: None if raw[4:6] == b"\xff\xff" else
    ("sprite" if raw[0] == KIND_SPRITE else "texture", struct.unpack_from(">H", raw, 4)[0]),
    notes=("Particle look: kind, texture or sprite, lifetime, fade and colour. Emitter behaviours (section 43) decide "
           "how particles are released; object headers pair the two.",))


def _vec(key: str, label: str, offset: int, kind: str, axes: str = "xyz", **extra) -> tuple[Field, ...]:
    names = {"x": "X", "y": "Y", "z": "Z", "a": "yaw", "b": "pitch", "c": "roll"}
    return tuple(Field(f"{key}_{axis}", f"{label} {names[axis]}", offset + n * FIELD_SIZE[kind], kind, **extra)
                 for n, axis in enumerate(axes))


FIELD_SIZE = {"s16": 2, "f32": 4, "s32": 4}
_RANDOM = ((0x1, "source distance"), (0x2, "source yaw"), (0x4, "source pitch"), (0x10, "speed"), (0x20, "direction yaw"),
           (0x40, "direction pitch"), (0x100, "velocity X"), (0x200, "velocity Y"), (0x400, "velocity Z"),
           (0x800, "rotation yaw"), (0x1000, "rotation pitch"), (0x2000, "rotation roll"), (0x4000, "spin yaw"),
           (0x8000, "spin pitch"), (0x10000, "spin roll"), (0x20000, "size"), (0x40000, "size change"),
           (0x80000, "movement value"), (0x100000, "red"), (0x200000, "green"), (0x400000, "blue"), (0x800000, "alpha"))
ANGLE = "1/65536 turn"

BEHAVIOUR = Schema(BEHAVIOURS, None, "Emitter", 0xA0, (
    _flag("source_offset", "Offset source", 0, "u32", 0x1, "Spawn at the source distance in the source direction."),
    _flag("source_rotation", "Rotate source", 0, "u32", 0x2, "Turn the source direction by its spin every few particles."),
    _flag("with_velocity", "Emit with speed", 0, "u32", 0x4, "Launch along the emission direction at the emission speed."),
    _flag("rotating_direction", "Rotate direction", 0, "u32", 0x8, "Turn the emission direction every few particles."),
    Field("velocity_mode", "Velocity source", 0, "u32", mask=0x70,
          enum=((0, "None"), (1, "Add parent velocity"), (2, "Absolute"), (3, "Absolute (two bits)"),
                (4, "Scaled from parent"), (5, "Absolute (two bits)"), (6, "Absolute (two bits)"), (7, "Absolute (three bits)")),
          note="How the base velocity is combined with the parent object's motion (particles.c:1049)."),
    _flag("rotation_absolute", "Absolute rotation", 0, "u32", 0x80, "Ignore the parent's rotation."),
    _flag("random_frame", "Random first frame", 0, "u32", 0x800, "Each particle starts on a random frame."),
    _flag("scale_parent", "Size change from speed", 0, "u32", 0x1000, "Size change follows the parent's speed."),
    *_vec("pos", "Default position", 4, "f32", minimum=-32768, maximum=32767,
          note="Only used when an object header asks for the default position; stock headers always give one."),
    Field("source_distance", "Source distance", 0x10, "f32", minimum=-10000, maximum=10000),
    *_vec("source_rot", "Source direction", 0x14, "s16", "abc", note=ANGLE),
    Field("same_position", "Particles per source step", 0x1A, "s16", minimum=1, maximum=255),
    *_vec("source_spin", "Source spin", 0x1C, "s16", "ab", note=f"{ANGLE} per step"),
    *_vec("direction", "Emission direction", 0x22, "s16", "ab", note=f"{ANGLE}; pitch up is positive"),
    Field("same_direction", "Particles per direction step", 0x28, "s16", minimum=1, maximum=255),
    *_vec("direction_spin", "Direction spin", 0x2A, "s16", "abc", note=f"{ANGLE} per step"),
    *_vec("velocity", "Base velocity", 0x30, "f32", minimum=-1000, maximum=1000),
    Field("speed", "Emission speed", 0x3C, "f32", minimum=-1000, maximum=1000),
    Field("interval", "Spawn interval", 0x40, "s16", minimum=1, unit="ticks",
          note="Ticks between bursts. Must be at least 1: 0 hangs the game (particles.c:1027)."),
    Field("burst", "Particles per burst", 0x42, "s16", minimum=0, maximum=64),
    *_vec("rotation", "Rotation", 0x44, "s16", "abc", note=ANGLE),
    *_vec("spin", "Spin", 0x4A, "s16", "abc", note=f"{ANGLE} per tick"),
    Field("scale", "Size", 0x50, "f32", minimum=0, maximum=100),
    Field("scale_speed", "Size change", 0x54, "f32", minimum=-10, maximum=10, note="Per tick."),
    Field("movement", "Movement value", 0x58, "f32", minimum=-1000, maximum=1000,
          note="Accelerating particles: acceleration; attached: downward offset."),
    *(_flag(f"rand_{n}", f"Randomise {name}", 0x5C, "u32", bit, "Apply the matching random range.")
      for n, (bit, name) in enumerate(_RANDOM)),
    Field("source_distance_range", "Source distance range", 0x60, "s32", minimum=0, scale=FIXED),
    *_vec("source_rot_range", "Source direction range", 0x64, "s16", "ab", minimum=0, note=ANGLE),
    *_vec("direction_range", "Direction range", 0x6A, "s16", "ab", note=f"{ANGLE}; negative values act as any angle"),
    Field("speed_range", "Speed range", 0x70, "s32", minimum=0, scale=FIXED),
    *_vec("velocity_range", "Velocity range", 0x74, "s32", minimum=0, scale=FIXED),
    *_vec("rotation_range", "Rotation range", 0x80, "s16", "abc", minimum=0, note=ANGLE),
    *_vec("spin_range", "Spin range", 0x86, "s16", "abc", minimum=0, note=ANGLE),
    Field("scale_range", "Size range", 0x8C, "s32", minimum=0, scale=FIXED),
    Field("scale_speed_range", "Size change range", 0x90, "s32", minimum=0, scale=FIXED),
    Field("movement_range", "Movement value range", 0x94, "s32", minimum=0, scale=FIXED),
    Field("r_range", "Red range", 0x98, "u8"), Field("g_range", "Green range", 0x99, "u8"),
    Field("b_range", "Blue range", 0x9A, "u8"), Field("a_range", "Alpha range", 0x9B, "u8"),
    Field("colour_loop", "Colour cycle (MISC)", 0x9C, "s32", minimum=-1, maximum=63, reference="colour_cycle",
          note="-1 = use the particle's colour. Otherwise a MISC colour cycle (57-63); each new particle takes the next "
               "colour. MISC 58 is shared with the HUD."),
), count=1, source="particles.h:144 ParticleBehaviour, particles.c:958-1701",
    notes=("How an emitter releases particles: interval, burst, direction, speed and random ranges. Angles are "
           "1/65536 of a turn (16384 = 90°).",))


def _kind_group(kind: int) -> str:
    return {KIND_LINE: "line", KIND_POINT: "point"}.get(kind, "general")


def _texture_problem(session: EditSession, kind: int, value: int) -> str:
    source = session.asset_source
    if kind == KIND_SPRITE:
        return "" if 0 <= value < source.count(AssetType.SPRITES) else f"sprite {value} does not exist"
    if value == -1:
        return "" if kind in (KIND_LINE, KIND_POINT) else "only lines and points can have no texture"
    encoded = value & 0xFFFF
    table = AssetType.TEXTURES_3D if encoded & 0x8000 else AssetType.TEXTURES_2D
    if (encoded & 0x7FFF) >= source.count(table):
        return f"texture {encoded & 0x7FFF} is outside the {'3D' if encoded & 0x8000 else '2D'} texture table"
    return ""


def validate_descriptor(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
    make_validator(DESCRIPTORS)(session, index, original, raw)
    if not original:  # appended entry: check it like a changed one
        original = bytes(len(raw))
    problems: list[str] = []
    flags, before = struct.unpack_from(">H", raw, 2)[0], struct.unpack_from(">H", original, 2)[0]
    if (flags ^ before) & DESCRIPTOR_LOCKED_FLAGS:
        problems.append("Flag bits 0x0008, 0x0780, 0x2000 and 0x8000 are runtime state or unused and cannot change")
    if raw[0] != original[0] and original[0] and _kind_group(raw[0]) != _kind_group(original[0]):
        problems.append("Lines and points cannot change kind; their emitters are built for them")
    texture = struct.unpack_from(">h", raw, 4)[0]
    if raw[0] != original[0] or raw[4:6] != original[4:6]:
        problem = _texture_problem(session, raw[0], texture)
        if problem:
            problems.append(f"Texture / sprite: {problem}")
    if problems:
        raise ValueError("; ".join(problems))


def validate_behaviour(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
    make_validator(BEHAVIOURS)(session, index, original, raw)
    if not original:
        original = bytes(len(raw))
    problems: list[str] = []
    for offset, locked, name in ((0, BEHAVIOUR_LOCKED_FLAGS, "Emitter flags"), (0x5C, RANDOM_LOCKED_FLAGS, "Random flags")):
        a, b = struct.unpack_from(">I", raw, offset)[0], struct.unpack_from(">I", original, offset)[0]
        if (a ^ b) & locked:
            problems.append(f"{name}: line/point type, runtime and unused bits cannot change")
    if raw[0x20:0x22] != original[0x20:0x22]:
        problems.append("Source spin roll (0x20) is never read and stays as stored")
    loop = struct.unpack_from(">i", raw, 0x9C)[0]
    if raw[0x9C:0xA0] != original[0x9C:0xA0] and loop != -1 and loop not in COLOUR_CYCLES:
        problems.append("Colour cycle must be -1 or a MISC colour cycle (57-63)")
    if problems:
        raise ValueError("; ".join(problems))


def append_rule(kind: str):
    """New entries are checked like edits of an all-zero entry; ``max_appends`` keeps IDs within a byte."""
    def check(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
        size = DESCRIPTOR.record_size if kind == "descriptor" else BEHAVIOUR.record_size
        if len(raw) != size:
            raise ValueError(f"New entries are {size} bytes")
        (validate_descriptor if kind == "descriptor" else validate_behaviour)(session, index, b"", raw)
    return check


def _describe(schema: Schema):
    def describe(index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
        if not original:
            return (f"New {schema.title.lower()}",)
        lines = []
        for item in schema.fields:
            if item.read_stored(raw) != item.read_stored(original):
                lines.append(f"{item.label}: {item.text(original)} → {item.text(raw)}")
        return tuple(lines)
    return describe


DESCRIPTOR_SPEC = SectionSpec(DESCRIPTORS, "indexed", "Particles", "particles.c:258 (section 41)",
                              validate=validate_descriptor, validate_append=append_rule("descriptor"),
                              max_appends=MAX_ENTRIES - 70, describe=_describe(DESCRIPTOR))
BEHAVIOUR_SPEC = SectionSpec(BEHAVIOURS, "indexed", "Particle emitters", "particles.c:258 (section 43)",
                             validate=validate_behaviour, validate_append=append_rule("behaviour"),
                             max_appends=MAX_ENTRIES - 75, describe=_describe(BEHAVIOUR))


def register_particles() -> None:
    register_schema(DESCRIPTOR)
    register_schema(BEHAVIOUR)
    register(DESCRIPTOR_SPEC)
    register(BEHAVIOUR_SPEC)


def header_pairs(session: EditSession) -> dict[tuple[str, int], list[int]]:
    """Object headers' (behaviour, descriptor) pairs: which descriptors each behaviour emits and vice versa."""
    pairs: dict[tuple[str, int], list[int]] = {}
    source = session.asset_source
    for header in range(source.count(AssetType.OBJECTS)):
        raw = session.current_asset(AssetType.OBJECTS, header)
        start = struct.unpack_from(">I", raw, 0x1C)[0]
        for i in range(raw[0x57]):
            base = start + 8 * i
            if base < 0x78 or base + 8 > len(raw):
                break
            behaviour, descriptor = (raw[base + 2], raw[base + 3]) if raw[base:base + 2] == b"\xff\xff" else (raw[base], raw[base + 1])
            pairs.setdefault(("behaviour", behaviour), []).append(descriptor)
            pairs.setdefault(("descriptor", descriptor), []).append(behaviour)
    return pairs


# Preview ---------------------------------------------------------------------------------------

@dataclass
class PreviewParticle:
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    life: int
    age: int = 0
    scale: float = 1.0
    scale_speed: float = 0.0
    opacity: float = 255.0
    colour: tuple[int, int, int] = (255, 255, 255)
    tint: float = 0.0  # how strongly ``colour`` tints the artwork (0 = untinted)
    frame: float = 0.0  # animation frame (particles.c:2167-2224)
    direction: int = 1
    roll: float = 0.0  # rotation about the view axis, 1/65536 turn
    spin: float = 0.0
    yaw: float = 0.0  # heading for forward-moving particles (particles.c:2339)
    pitch: float = 0.0
    yaw_spin: float = 0.0
    pitch_spin: float = 0.0
    forward: float = 0.0


@dataclass
class ParticlePreview:
    """A small CPU model of one emitter and one particle kind (preview only, approximate).

    Follows particles.c emission and BASIC/ACCEL/FORWARD movement in 60 Hz ticks
    from a still emitter at the origin; parent motion, collisions and the
    renderer are not modelled.
    """
    descriptor: bytes
    behaviour: bytes
    colours: tuple[tuple[int, int, int], ...] = ()
    seed: int = 1
    frames: int = 1  # frames of the particle's texture or sprite
    moving: bool = False  # sweep the emitter so lines and trails (left behind a moving parent) show
    particles: list[PreviewParticle] = field(default_factory=list)
    timer: int = 0
    tick: int = 0
    _colour_index: int = 0

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)
        d, b = DESCRIPTOR, BEHAVIOUR
        self.d = {f.key: f.read(self.descriptor) for f in d.fields}
        self.b = {f.key: f.read(self.behaviour) for f in b.fields}

    def _r(self, value: float) -> float:
        return self.rng.uniform(-value, value) if value > 0 else 0.0

    def _random(self, n: int) -> bool:
        return bool(self.b.get(f"rand_{n}"))

    def _spawn(self) -> PreviewParticle:
        d, b = self.d, self.b
        angle = 2 * math.pi / 65536
        x = y = z = 0.0
        if b["source_offset"]:
            dist = b["source_distance"] + (self._r(b["source_distance_range"]) if self._random(0) else 0)
            yaw = (b["source_rot_a"] + (self._r(b["source_rot_range_a"]) if self._random(1) else 0)) * angle
            pitch = (b["source_rot_b"] + (self._r(b["source_rot_range_b"]) if self._random(2) else 0)) * angle
            x, y, z = -dist * math.cos(pitch) * math.sin(yaw), dist * math.sin(pitch), -dist * math.cos(pitch) * math.cos(yaw)
        mode = b["velocity_mode"]
        vx, vy, vz = (b["velocity_x"], b["velocity_y"], b["velocity_z"]) if mode in (2, 3, 5, 6, 7) else (0.0, 0.0, 0.0)
        vx += self._r(b["velocity_range_x"]) if self._random(6) else 0
        vy += self._r(b["velocity_range_y"]) if self._random(7) else 0
        vz += self._r(b["velocity_range_z"]) if self._random(8) else 0
        if b["with_velocity"]:
            speed = b["speed"] + (self._r(b["speed_range"]) if self._random(3) else 0)
            yaw = (b["direction_a"] + (self._r(abs(b["direction_range_a"])) if self._random(4) else 0)) * angle
            pitch = (b["direction_b"] + (self._r(abs(b["direction_range_b"])) if self._random(5) else 0)) * angle
            vx += -speed * math.cos(pitch) * math.sin(yaw)
            vy += speed * math.sin(pitch)
            vz += -speed * math.cos(pitch) * math.cos(yaw)
        life = max(1, int(d["life"] + self._r(d["life_range"] if d["kind"] not in (KIND_LINE, KIND_POINT) else 0)))
        scale = d["scale"] * (b["scale"] + (self._r(b["scale_range"]) if self._random(15) else 0))
        colour, tint = (d["r"], d["g"], d["b"]), d["a"] / 255
        if self.colours:
            self._colour_index = (self._colour_index + 1) % len(self.colours)
            colour, tint = self.colours[self._colour_index], 1.0
        frames = max(1, self.frames)
        if b["random_frame"]:
            frame = float(self.rng.randrange(frames))
        elif d["anim_backward"] and not d["anim_forward"]:
            frame = frames - 0.001
        else:
            frame = 0.0
        roll = b["rotation_c"] + (self._r(b["rotation_range_c"]) if self._random(11) else 0)
        spin = b["spin_c"] + (self._r(b["spin_range_c"]) if self._random(14) else 0)
        yaw = b["rotation_a"] + (self._r(b["rotation_range_a"]) if self._random(9) else 0)
        pitch = b["rotation_b"] + (self._r(b["rotation_range_b"]) if self._random(10) else 0)
        yaw_spin = b["spin_a"] + (self._r(b["spin_range_a"]) if self._random(12) else 0)
        pitch_spin = b["spin_b"] + (self._r(b["spin_range_b"]) if self._random(13) else 0)
        if self.moving:
            x += 80 * math.sin(self.tick * 0.06)
            y += 20 * math.sin(self.tick * 0.11)
        return PreviewParticle(x, y, z, vx, vy, vz, life, scale=scale, scale_speed=d["scale"] * b["scale_speed"],
                               opacity=float(d["opacity"]), colour=colour, tint=tint, frame=frame,
                               direction=-1 if d["anim_backward"] and not d["anim_forward"] else 1, roll=roll, spin=spin,
                               yaw=yaw, pitch=pitch, yaw_spin=yaw_spin, pitch_spin=pitch_spin,
                               forward=math.sqrt(vx * vx + vy * vy + vz * vz))

    def _animate(self, p: PreviewParticle) -> None:
        d, frames = self.d, max(1, self.frames)
        if frames < 2 or not (d["anim_forward"] or d["anim_backward"]):
            return
        p.frame += p.direction * d["frame_step"]
        if 0 <= p.frame < frames:
            return
        if d["anim_forward"] and d["anim_backward"]:  # ping-pong
            p.direction = -p.direction
            p.frame = min(max(p.frame, 0.0), frames - 0.001)
        elif d["anim_loop"]:
            p.frame %= frames
        else:
            p.frame = min(max(p.frame, 0.0), frames - 0.001)

    def step(self, ticks: int = 1) -> None:
        d, b = self.d, self.b
        gravity = GRAVITY[int(d["gravity"])]
        for _ in range(ticks):
            self.tick += 1
            if d["kind"] in (KIND_LINE, KIND_POINT):
                self.particles.append(self._spawn())
            else:
                self.timer += 1
                interval = max(1, int(b["interval"]))
                while self.timer >= interval:
                    self.timer -= interval
                    for _ in range(int(b["burst"])):
                        self.particles.append(self._spawn())
            alive = []
            for p in self.particles:
                p.age += 1
                if p.age >= p.life:
                    continue
                if d["movement"] == 5:
                    # FORWARD: fly along the spinning heading; gravity only lowers the position (particles.c:2339).
                    yaw, pitch = p.yaw * 2 * math.pi / 65536, p.pitch * 2 * math.pi / 65536
                    p.vx = -p.forward * math.cos(pitch) * math.sin(yaw)
                    p.vy = p.forward * math.sin(pitch)
                    p.vz = -p.forward * math.cos(pitch) * math.cos(yaw)
                    p.x, p.y, p.z = p.x + p.vx, p.y + p.vy - gravity, p.z + p.vz
                    p.yaw += p.yaw_spin
                    p.pitch += p.pitch_spin
                else:
                    if d["movement"] == 2:
                        p.vy -= b["movement"]  # ACCEL: local -Y acceleration (particles.c:2306)
                    p.vy -= gravity
                    p.x, p.y, p.z = p.x + p.vx, p.y + p.vy, p.z + p.vz
                p.scale = max(0.0, p.scale + p.scale_speed)
                p.roll += p.spin
                self._animate(p)
                if p.age > d["opacity_delay"]:
                    span = max(1, p.life - d["opacity_delay"])
                    p.opacity = d["opacity"] + (d["opacity_end"] - d["opacity"]) * (p.age - d["opacity_delay"]) / span
                alive.append(p)
            self.particles = alive[-400:]  # The game's pools are a few hundred particles at most.
