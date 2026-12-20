"""MISC section (15/16): layouts and writer for all 70 gameplay tables, without Qt/GL.

Every entry is loaded whole into RAM at boot (objects.c:752) and read through
``get_misc_asset`` (objects.c:8197), whose table holds offsets in 32-bit words.
Entries are written in place and keep their size, so the order and word
alignment the game depends on never change. That matters for the magic codes:
their decryption length is the gap between entries 65 and 66 (objects.c:759).

Each layout below names the code that reads it. Bytes no field covers
(alignment padding, runtime scratch space, unread tails) are kept as they are.
An entry without a layout cannot change.
"""
from __future__ import annotations

from collections.abc import Callable
import struct

from src.core import magic_codes
from src.core.data_schema import Field, Schema, make_validator, register_schema
from src.core.rom import AssetType
from src.core.section_writer import SectionSpec, register

MISC = AssetType.MISC

CHARACTERS = ("Krunch", "Bumper", "Tiptup", "Conker", "Timber", "Banjo", "Drumstick", "Pipsy", "T.T.", "Diddy")
VEHICLES = ("Car", "Hovercraft", "Plane", "Flying car", "Loop-de-loop", "Tricky", "Bluey", "Smokey",
            "Pterodactyl", "Snowball", "Carpet", "Bubbler", "Wizpig", "Rocket")
PLAYER_VEHICLES = VEHICLES[:3]
BOSS_RACES = ("Tricky 1", "Bluey 1", "Smokey 1", "Tricky 2", "Bluey 2", "Bubbler 1", "Bubbler 2",
              "Smokey 2", "Wizpig 1", "Wizpig 2")
BALLOONS = ("Blue (boost)", "Red (missile)", "Green (trap)", "Yellow (shield)", "Rainbow (magnet)")
# WeaponType (racer.h:84). 9 and 11 are unfinished weapons the original never gives.
WEAPONS = ((-1, "None"), (0, "Homing rocket"), (1, "Rocket"), (2, "Tripmine"), (3, "Oil slick"),
           (4, "Nitro L1"), (5, "Magnet L1"), (6, "Magnet L3"), (7, "Magnet L2"), (8, "Nitro L2"),
           (10, "Bubble trap"), (12, "Shield L1"), (13, "Shield L2"), (14, "Shield L3"), (15, "Nitro L3"))
# Rumble events (save_data.c rumble_set callers); the rest are never requested.
RUMBLE_EVENTS = {0: "Drift, sand, spin-out", 1: "Car braking", 3: "Plane braking", 5: "Hover braking",
                 6: "Nitro L1 / boost", 8: "Zipper, big boost, Nitro L2/L3, loop", 9: "Hit by projectile",
                 13: "Spun by mine/trap", 15: "Magnet fired, plane oil slick", 18: "Crash"}

FINITE = 1e6  # Generous bound for floats that only need to stay finite and sane.

# Short name of every entry, for the Game Data list and the export report.
TITLES: dict[int, str] = {}
_SPECS: list[Schema] = []


def _labels(names: tuple[str, ...]) -> Callable[[int], str]:
    return lambda i: names[i] if 0 <= i < len(names) else str(i)


def _add(schema: Schema) -> Schema:
    TITLES[schema.index or 0] = schema.title
    _SPECS.append(schema)
    return schema


def _per_character(index: int, title: str, kind: str, label: str, source: str, note: str = "",
                   minimum=None, maximum=None, notes: tuple[str, ...] = ()) -> Schema:
    size = struct.calcsize(">" + {"s8": "b", "u8": "B", "f32": "f", "s16": "h"}[kind])
    return _add(Schema(MISC, index, title, size, (Field("value", label, 0, kind, minimum=minimum, maximum=maximum,
                       note=note, source=source),), count=10, labels=_labels(CHARACTERS), source=source, notes=notes))


# 0-19: racer, AI and gameplay tables ------------------------------------------------------------

_per_character(0, "Place-marker height", "s8", "Height", "racer.c:4626 update_player_racer, racer.c:8953 update_AI_racer",
               "Height of the 1st/2nd/3rd place marker above a CPU racer (world units).")
_add(Schema(MISC, 1, "CPU rivalry", 10, tuple(
    Field(f"c{i}", name, i, "s8", minimum=0, maximum=9, source="racer.c:399 func_80042D20",
          note=f"This CPU's attitude when {name} is the racer just ahead. Below 5, the CPU may block the human behind it.")
    for i, name in enumerate(CHARACTERS)), count=10, labels=_labels(CHARACTERS), source="racer.c:213 func_80042D20",
    notes=("Rows: the CPU racer. Columns: the character of the racer one place ahead. "
           "Values below 5 make the CPU copy the steering line of the human behind (blocking); only <5 vs ≥5 matters.",)))
_per_character(2, "CPU weapon hold time", "s8", "Seconds", "racer.c:353 func_80042D20",
               "Seconds a CPU racer aims before firing (0 fires at once).", 0, 60)
_per_character(3, "Bump weight class", "s8", "Class", "objects.c:1111; collision objects.c:4791, egg AI racer.c:1159",
               "0 light, 1 medium, 2 heavy. Heavier racers push lighter ones further. Values above 2 break the "
               "egg-challenge AI and -1 makes the racer immovable, so 0..2 only.", 0, 2)
_per_character(4, "LOD distance scale", "f32", "Scale", "objects.c:3795 set_temp_model_transforms",
               "Multiplies the camera distance used to pick racer detail levels (higher drops detail sooner).", 0.01, 100)
for _index, _vehicle in zip((5, 6, 7), PLAYER_VEHICLES):
    _add(Schema(MISC, _index, f"{_vehicle} detail distances", 5, tuple(
        Field(f"lod{n}", f"LOD {n}→{n + 1}", n, "u8", source="objects.c:3779 set_temp_model_transforms",
              note="Distance (about 16 world units per step) at which the model drops to the next detail level. "
                   "0 skips this level; keep the five values non-decreasing.") for n in range(5)),
        count=8, labels=_labels(tuple(f"{p}P {'own racer' if o == 0 else 'other racers'}" for p in range(1, 5) for o in (0, 1))),
        source="objects.c:3779",
        notes=(f"Racer model detail by camera distance for {_vehicle.lower()}s"
               + (" (also flying car, loop-de-loop and bosses)" if _index == 5 else "")
               + ". 'Own racer' is the player's own view; 'other racers' covers CPUs and other players.",)))
_per_character(8, "Car slide resistance", "f32", "Divisor", "racer.c:5384 update_player_car_velocity_ground",
               "Steering slide divisor for human-driven cars: higher slides less. Must be positive.", 1, FINITE)
_per_character(9, "Weight", "f32", "Weight", "racer.c:4232 update_player_racer, racer.c:8699 update_AI_racer",
               "Gravity scale (× 0.45). Also a divisor, so it must be positive.", 0.05, 100)
_per_character(10, "Handling", "f32", "Handling", "racer.c:4237, racer.c:8704",
               "Steering responsiveness. Also a divisor for skid effects, so it must be positive.", 0.05, 100)
_per_character(11, "Unused stat", "f32", "Value", "racer.c:4239 (stored, never read)",
               "Loaded into gCurrentRacerUnusedMiscAsset11 and never used: no effect in game.", -FINITE, FINITE)


def _balloon_check(raw: bytes) -> tuple[str, ...]:
    # racer.c:320/570: the CPU reads this table with a 3-byte stride and uses bytes 0-14
    # as an index into gRacerAIBalloonActionTable[16].
    bad = [i for i in range(15) if not 0 <= struct.unpack_from(">b", raw, i)[0] <= 15]
    return (f"Bytes {', '.join(map(str, bad))} must stay 0..15: CPU racers read them as a table index "
            "(racer.c:320). Blue levels 1-5 and Red levels 1-3 cannot use 'None' or counts above 15.",) if bad else ()


_add(Schema(MISC, 12, "Balloon weapons", 10, tuple(
    item for level in range(5) for item in (
        Field(f"w{level}", f"L{level + 1} weapon", level * 2, "s8", enum=WEAPONS, source="object_functions.c:4772, racer.c:7009",
              note=("Weapon given at this balloon level." if level < 3 else
                    "Level 4/5 slot: never reached in normal play (levels stop at 3).")),
        Field(f"q{level}", f"L{level + 1} count", level * 2 + 1, "s8", minimum=1, maximum=99,
              source="object_functions.c:4772", note="Uses per pickup.")))
    , count=5, labels=_labels(BALLOONS), check=_balloon_check, source="object_functions.c:4772",
    notes=("Weapon and ammo for each balloon colour and upgrade level. The HUD icon follows the colour and "
           "level, not the weapon, so a changed weapon keeps its old icon.",)))
_add(Schema(MISC, 13, "Cutscene fog presets", 5, (
    Field("near", "Near", 0, "u8", bias=900, source="objects.c:8829 func_8001F460", note="Fog start distance."),
    Field("far", "Far", 1, "u8", bias=900, source="objects.c:8829", note="Fog end distance."),
    Field("r", "Red", 2, "u8"), Field("g", "Green", 3, "u8"), Field("b", "Blue", 4, "u8")),
    count=7, labels=lambda i: f"Preset {i + 8}", colours=(("r", "g", "b"),), source="objects.c:8829",
    notes=("Fog that animation/cutscene nodes fade to (node value 8-14).",)))
_add(Schema(MISC, 14, "Cutscene fade colours", 3, (
    Field("r", "Red", 0, "u8", source="objects.c:8849"), Field("g", "Green", 1, "u8"), Field("b", "Blue", 2, "u8")),
    count=5, labels=_labels(("Black", "White", "Red", "Green", "Blue")), colours=(("r", "g", "b"),), source="objects.c:8849",
    notes=("Colours that cutscene nodes can fade the screen to (rows are the original colours).",)))
_add(Schema(MISC, 15, "Unused data", 1, (Field("value", "Byte", 0, "u8", note="Never read by the game."),),
    count=20, source="(not read)", notes=("Not read anywhere in the game; edits have no effect.",)))
_add(Schema(MISC, 16, "Taj challenge balloons", 1, (
    Field("value", "Balloons", 0, "s8", minimum=0, maximum=127, source="objects.c:1498",
          note="Total balloons at which Taj offers this vehicle challenge."),),
    count=3, labels=_labels(PLAYER_VEHICLES), source="objects.c:1498",
    notes=("Checked in order car, hovercraft, plane; the game has 47 balloons.",)))
_add(Schema(MISC, 17, "Taj challenge speed", 4, (
    Field("value", "Speed bias", 0, "f32", minimum=-20, maximum=20, source="racer.c:470, racer.c:7538",
          note="Taj's speed in 'virtual bananas' (each ±0.025 top speed); the game clamps to ±20."),),
    count=3, labels=_labels(PLAYER_VEHICLES), source="racer.c:470"))
_add(Schema(MISC, 18, "Boss race speed", 4, (
    Field("value", "Speed bias", 0, "f32", minimum=-20, maximum=20, source="racer.c:467",
          note="Boss speed in 'virtual bananas'. The race adds catch-up bonuses on top."),),
    count=10, labels=_labels(BOSS_RACES), source="racer.c:467", notes=("Indexed by the level header's boss race ID.",)))
_add(Schema(MISC, 19, "Rumble patterns", 4, (
    Field("strength", "Strength", 0, "s16", minimum=0, maximum=572, source="save_data.c:115 rumble_set",
          note="0 = off; about 71 and above = full power; 6-70 pulse the motor."),
    Field("duration", "Duration", 2, "s16", minimum=0, maximum=32767, unit="frames", source="save_data.c:115")),
    count=19, labels=lambda i: f"{i}: {RUMBLE_EVENTS.get(i, 'unused')}", source="save_data.c:1603"))

# 33-64: curves, footsteps, collision, colour cycles -------------------------------------------

_CURVES = {33: "CPU racers (all)", 34: "Diddy", 35: "T.T.", 36: "Bosses (unused)", 37: "Krunch", 38: "Bumper",
           39: "Tiptup", 40: "Conker", 41: "Timber", 42: "Banjo", 43: "Drumstick", 44: "Pipsy", 45: "Unused"}
for _index, _who in _CURVES.items():
    _add(Schema(MISC, _index, f"Acceleration: {_who}", 4, (
        Field("accel", "Acceleration", 0, "f32", minimum=-100, maximum=100,
              source="racer.c:5488 (car), 1818 (hover), 2772 (plane)",
              note="Acceleration multiplier at this speed; the game blends between neighbouring speeds."),),
        count=16, plot=("accel",), plot_records=13,
        labels=lambda i: f"Speed {i}" if i <= 12 else ("13 (weight 0)" if i == 13 else f"{i} (unread)"),
        source="racer.c:4257 (header miscAssetIds[0])",
        notes=(("Every CPU racer uses this curve, whatever its object header says (racer.c:8784)."
                if _index == 33 else "Chosen by an object header's first misc asset (human-driven racers).")
               + " Speeds 0-12 count; 13 is read with weight 0; 14-15 are unread.",)))

_FOOTSTEPS = {46: "Dinosaur 2", 47: "Dinosaur 1", 48: "Tricky, Bluey, Wizpig", 49: "Smokey (unread)", 50: "Smokey extra (unread)"}


def _footstep_check(size: int) -> Callable[[bytes], tuple[str, ...]]:
    def check(raw: bytes) -> tuple[str, ...]:
        count = struct.unpack_from(">b", raw, 0)[0]
        return () if 0 <= count <= size - 3 else (f"Step count must be 0..{size - 3}",)
    return check


for _index, _who in _FOOTSTEPS.items():
    _size = 4 if _index == 50 else 8
    _add(Schema(MISC, _index, f"Footsteps: {_who}", 1, (
        Field("frame", "Frame", 0, "s8", source="objects.c:3096 play_footstep_sounds",
              note="Animation frame ÷ 16 at which a stomp sound plays (alternating two sounds)."),),
        start=3, count=_size - 3, labels=lambda i: f"Step {i + 1}", check=_footstep_check(_size), header=(
            Field("count", "Steps", 0, "s8", minimum=0, maximum=_size - 3, note="Number of steps used."),
            Field("distance", "Shake distance", 1, "u8", scale=8, note="Camera shake reaches this far (world units)."),
            Field("shake", "Shake strength", 2, "s8", minimum=0, note="0 = sound only.")),
        source="objects.c:3096", notes=("Stomp sounds and camera shake for a walking boss or dinosaur.",)))

_SPHERES = {51: "Cars and hovercraft", 52: "Planes", 53: "Unused", 54: "Carpet and medium bosses", 55: "Large bosses"}
for _index, _who in _SPHERES.items():
    _add(Schema(MISC, _index, f"Collision spheres: {_who}", 16, (
        Field("x", "X", 0, "f32", minimum=-1000, maximum=1000, source="racer.c:6657 update_racer_collision"),
        Field("y", "Y", 4, "f32", minimum=-1000, maximum=1000),
        Field("z", "Z", 8, "f32", minimum=-1000, maximum=1000, note="+Z is the rear."),
        Field("radius", "Radius", 12, "f32", minimum=0.5, maximum=1000)),
        count=4, labels=_labels(("Front wheel A", "Front wheel B", "Rear wheel A", "Rear wheel B")),
        source="racer.c:4258 (header miscAssetIds[1])",
        notes=("Wheel collision spheres relative to the racer. Spheres 3 and 4 are the rear wheels."
               + (" The 16 bytes after them are never read." if _index == 51 else ""),)))
_add(Schema(MISC, 56, "Simple collision radius", 4, (
    Field("radius", "Radius", 0, "f32", minimum=0.5, maximum=1000, source="racer.c:6855 onscreen_ai_racer_physics"),),
    count=14, labels=_labels(VEHICLES), source="racer.c:6855",
    notes=("One collision sphere per vehicle type, used for CPU racers outside boss races.",)))

_CYCLES = {57: "Unused 1", 58: "Red-yellow (HUD, WizPig 2, particles)", 59: "Blue-magenta (particles)",
           60: "Greys (particles)", 61: "Unused 2", 62: "Unused 3", 63: "Rainbow (WizPig 2 sky)"}


def _cycle_check(capacity: int) -> Callable[[bytes], tuple[str, ...]]:
    def check(raw: bytes) -> tuple[str, ...]:
        count = struct.unpack_from(">i", raw, 0)[0]
        if not 1 <= count <= capacity:
            return (f"Colour count must be 1..{capacity}",)
        total = sum(struct.unpack_from(">i", raw, 0x18 + 8 * i)[0] for i in range(count))
        if count >= 2 and total <= 0:
            return ("The durations of the colours in use must add up to more than 0 (otherwise the game hangs)",)
        return ()
    return check


for _index, _who in _CYCLES.items():
    _size = {62: 60, 63: 76}.get(_index, 52)
    _capacity = (_size - 0x14) // 8
    _add(Schema(MISC, _index, f"Colour cycle: {_who}", 8, (
        Field("r", "Red", 0, "u8", source="textures_sprites.c:1703 update_colour_cycle"),
        Field("g", "Green", 1, "u8"), Field("b", "Blue", 2, "u8"),
        Field("a", "Alpha", 3, "u8", note="Alpha, or light intensity when used by lights."),
        Field("duration", "Duration", 4, "s32", minimum=0, maximum=100000, unit="frames")),
        start=0x14, count=_capacity, labels=lambda i: f"Colour {i + 1}", colours=(("r", "g", "b"),),
        header=(Field("count", "Colours used", 0, "s32", minimum=1, maximum=_capacity),),
        check=_cycle_check(_capacity), source="game.c:466, particles.c:285, game_ui.c:374",
        notes=("Looping colour sequence. Used by level headers (track colours, sky), particle colour loops "
               "(which step one colour per particle and ignore durations) and object lights. "
               "Bytes 4-19 are the game's working space and are not shown.",)))


def _pulse_check(raw: bytes) -> tuple[str, ...]:
    count = struct.unpack_from(">H", raw, 0)[0]
    if not 1 <= count <= 4:
        return ("Frame count must be 1..4",)
    total = sum(struct.unpack_from(">H", raw, 0x0E + 4 * i)[0] for i in range(count))
    if count >= 2 and not 0 < total <= 65535:
        return ("The durations of the frames in use must add up to 1..65535 (otherwise the game hangs)",)
    return ()


_add(Schema(MISC, 64, "Pulsing light", 4, (
    Field("value", "Brightness", 0, "u16", maximum=255, source="textures_sprites.c:1776 update_pulsating_light_data"),
    Field("duration", "Duration", 2, "u16", unit="frames")),
    start=0x0C, count=4, labels=lambda i: f"Frame {i + 1}", check=_pulse_check,
    header=(Field("count", "Frames used", 0, "u16", minimum=1, maximum=4),),
    source="game.c:587 (level header 0xAC)",
    notes=("Brightness keyframes for track faces with the pulsing-lights flag "
           "(Spaceport Alpha and the Future Fun Land hub). Bytes 2-11 are working space.",)))


# 20-32: effects, records, menus and story lists ---------------------------------------------

WORLDS = ("Dino Domain", "Sherbet Island", "Snowflake Mountain", "Dragon Forest", "Future Fun Land")
HUB_WORLDS = ("Central Area",) + WORLDS
# Entry 28 order (the T.T. save bits and ghost times follow it; the game never reorders it).
MAIN_TRACKS = ("Ancient Lake", "Fossil Canyon", "Jungle Falls", "Hot Top Volcano", "Whale Bay", "Pirate Lagoon",
               "Crescent Island", "Treasure Caves", "EverFrost Peak", "Walrus Cove", "Snowball Valley",
               "Frosty Village", "Boulder Canyon", "Greenwood Village", "Windmill Plains", "Haunted Woods",
               "Spacedust Alley", "DarkMoon Caverns", "Star City", "Spaceport Alpha")
LEVEL_COUNT = 65
_level_names: dict[int, str] = {}


def set_level_names(names: dict[int, str]) -> None:
    """Level names for row labels (the Game Data window passes the project's current names)."""
    _level_names.clear()
    _level_names.update(names)


def level_label(index: int) -> str:
    name = _level_names.get(index)
    return f"{index}: {name}" if name else f"Level {index}"


def _level(key: str, label: str, offset: int, *, note: str = "", source: str = "", low: int = 0,
           high: int = LEVEL_COUNT - 1, read_only: bool = False) -> Field:
    return Field(key, label, offset, "s8", minimum=low, maximum=high, reference="level", note=note,
                 source=source, read_only=read_only)


BOOST_TYPES = ("Small", "Medium", "Large", "Zipper", "Small (empowered)", "Medium (empowered)",
               "Large (empowered)", "Zipper (empowered)", "Unused 8", "Unused 9")
_BOOST_PARTS = (("x", "X"), ("y", "Y"), ("z", "Z"), ("glow", "Glow size"), ("glow_pulse", "Glow pulse"),
                ("radius", "Cone radius"), ("radius_pulse", "Radius pulse"), ("length", "Cone length"),
                ("length_pulse", "Length pulse"))
_add(Schema(MISC, 20, "Boost effects", 128, tuple(
    Field(f"{prefix}_{key}", f"{name}: {label}", base + 4 * n, "f32", minimum=-10000, maximum=10000,
          source="objects.c:523 func_8000B750", note=f"{name} boost flame, for the racer in this slot.")
    for prefix, name, base in (("car", "Car", 0), ("hover", "Hover", 0x24), ("fly", "Plane", 0x48))
    for n, (key, label) in enumerate(_BOOST_PARTS)) + (
    Field("sprite", "Glow sprite", 0x6C, "s16", minimum=0, maximum=192, reference="sprite", source="objects.c:362 racerfx_init",
          note="Sprite for the boost type of this row. All ten are loaded, so all must be valid."),
    Field("texture", "Cone texture", 0x6E, "s16", minimum=0, maximum=915, reference="texture_2d", source="objects.c:362",
          note="2D texture for the boost type of this row. All ten are loaded, so all must be valid.")),
    count=10, labels=lambda i: f"Slot {i} · {BOOST_TYPES[i]} art", source="objects.c:362, object_functions.c:6355",
    notes=("Flame geometry is chosen by racer slot (rows 0-7; rows 9 then 8 are used by the Wizpig rocket and the "
           "rocketeer). The sprite and texture columns are chosen by boost type instead. "
           "Bytes 0x70-0x7F of each row are the game's working space.",)))
_add(Schema(MISC, 21, "Shield placement", 16, (
    Field("x", "X", 0, "s16", source="objects.c:4042 render_racer_shield"), Field("y", "Y", 2, "s16"),
    Field("z", "Z", 4, "s16"), Field("bob", "Bob", 6, "s16", note="Up-and-down wobble amplitude."),
    Field("scale", "Scale", 8, "f32", minimum=0.01, maximum=100, note="Grows 10% per shield level."),
    Field("shear", "Shear", 12, "f32", minimum=-100, maximum=100)),
    count=30, labels=lambda i: f"{PLAYER_VEHICLES[i // 10]} slot {i % 10}" + (" (unused)" if i % 10 > 7 else ""),
    source="objects.c:4042"))
_add(Schema(MISC, 22, "Magnet placement", 20, (
    Field("x", "X", 0, "f32", minimum=-10000, maximum=10000, source="objects.c:4108 render_racer_magnet"),
    Field("y", "Y", 4, "f32", minimum=-10000, maximum=10000), Field("z", "Z", 8, "f32", minimum=-10000, maximum=10000),
    Field("scale", "Scale", 12, "f32", minimum=0.001, maximum=100), Field("shear", "Shear", 16, "f32", minimum=-100, maximum=100)),
    count=3, labels=_labels(PLAYER_VEHICLES), source="objects.c:4108"))
_add(Schema(MISC, 23, "Default time records", 8, (
    Field("course", "Course time", 0, "u16", display="time", source="thread3_main.c:1166 clear_lap_records"),
    Field("course_by", "Course initials", 2, "u16", display="initials"),
    Field("lap", "Lap time", 4, "u16", display="time"), Field("lap_by", "Lap initials", 6, "u16", display="initials")),
    count=48 * 3, labels=lambda i: f"{level_label(i // 3)} · {PLAYER_VEHICLES[i % 3]}", source="thread3_main.c:1166",
    notes=("Records a new or erased save starts with, per level and vehicle. Times are M:SS.hh "
           "(stored in 1/60 s).",)))
_add(Schema(MISC, 24, "T.T. ghost unlock times", 2, (
    Field("time", "Time to beat", 0, "u16", display="time", source="objects.c:6946 timetrial_init_staff_ghost"),),
    count=20, labels=_labels(MAIN_TRACKS), source="objects.c:6946",
    notes=("Beat this course time in Time Trial (with the track's default vehicle) to race T.T.'s ghost. "
           "Rows follow the Main race tracks list.",)))


def _sequence_bases(sequences: int) -> Callable[[bytes], tuple[int, ...]]:
    def bases(raw: bytes) -> tuple[int, ...]:
        found, position, done = [], 0, 0
        while done < sequences:
            if position >= len(raw):
                raise ValueError("Cinematic list runs past the entry")
            if struct.unpack_from(">b", raw, position)[0] == -1:
                done, position = done + 1, position + 1
            else:
                if position + 3 > len(raw):
                    raise ValueError("Cinematic list runs past the entry")
                found.append(position)
                position += 3
        return tuple(found)
    return bases


def _sequence_labels(sequences: int, names: Callable[[int], str]) -> Callable[[bytes], tuple[str, ...]]:
    def labels(raw: bytes) -> tuple[str, ...]:
        out, position, done, step = [], 0, 0, 0
        while done < sequences and position < len(raw):
            if struct.unpack_from(">b", raw, position)[0] == -1:
                done, position, step = done + 1, position + 1, 0
            else:
                step += 1
                out.append(f"{names(done)}" + (f", part {step}" if step > 1 else ""))
                position += 3
        return tuple(out)
    return labels


_PLAYERS = ((-1, "No players (cutscene)"), (0, "1 player"), (1, "2 players"), (2, "3 players"), (3, "4 players"))
_CINEMATIC_FIELDS = (
    _level("level", "Level", 0, source="menu.c:12918 menu_cinematic_loop", note="Level that plays this scene."),
    Field("players", "Players", 1, "s8", enum=_PLAYERS),
    Field("cutscene", "Cutscene", 2, "s8", minimum=0, maximum=127, note="Cutscene number within that level."))
_add(Schema(MISC, 25, "Story cinematics", 3, _CINEMATIC_FIELDS, bases=_sequence_bases(10),
    row_labels=_sequence_labels(10, lambda n: "New game intro" if n == 0 else f"Sequence {n} (unreachable)"),
    source="menu.c:8140, menu.c:11123",
    notes=("Scene playlists. Sequence 0 plays when a new adventure starts; the others are not reached in this "
           "version. The number of scenes in each sequence is fixed.",)))
_add(Schema(MISC, 26, "Tracks menu", 6, tuple(
    _level(f"c{i}", name, i, low=-1 if i == 5 else 0, high=52, source="menu.c:8255 menu_track_select_init",
           note=note) for i, (name, note) in enumerate((
        ("Track 1", "Always selectable (Dino Domain to Dragon Forest); trophy race round 1."),
        ("Track 2", "Trophy race round 2."), ("Track 3", "Trophy race round 3."), ("Track 4", "Trophy race round 4."),
        ("Trophy", "Trophy race slot (unlocks after silver coins and bosses)."),
        ("Arena", "Battle arena slot (unlocks with the world's key); -1 = none.")))),
    count=5, labels=_labels(WORLDS), source="menu.c:8255, menu.c:11941",
    notes=("Track select grid in Tracks mode. Rows are worlds; the column decides the unlock rule "
           "(the world's save bits stay with the row). Level IDs must be below 53.",)))
_add(Schema(MISC, 27, "World hub levels", 1, (
    _level("level", "Hub level", 0, source="game.c:322 level_world_id",
           note="Hub level of this world. Save data stores the world's flags with this level."),),
    count=6, labels=_labels(HUB_WORLDS), source="game.c:322"))
_add(Schema(MISC, 28, "Main race tracks", 1, (
    _level("level", "Level", 0, high=52, source="objects.c:6904, menu.c:12473",
           note="Position = the track's T.T. save bit, its ghost unlock time and its credits line."),),
    count=20, labels=lambda i: f"Track {i + 1}", source="objects.c:6904",
    notes=("The 20 Time Trial tracks. Exactly 20 are needed to unlock T.T.; replacing a track moves the save bit, "
           "ghost time and credits time of that position to the new level.",)))
_add(Schema(MISC, 29, "Battle arenas (unused)", 1, (_level("level", "Level", 0, note="Never read by the game."),),
    count=4, labels=_labels(WORLDS[:4]), source="(not read)", notes=("Not read anywhere; the arenas come from the Tracks menu.",)))
_add(Schema(MISC, 30, "Boss races (unused)", 1, (_level("level", "Level", 0, note="Never read by the game."),),
    count=10, labels=lambda i: f"{WORLDS[i // 2]} boss {i % 2 + 1}", source="(not read)",
    notes=("Not read anywhere; boss logic uses Boss cutscene levels.",)))
_PLACES = ("1st", "2nd", "3rd")
_add(Schema(MISC, 31, "Trophy cinematics", 3, _CINEMATIC_FIELDS, bases=_sequence_bases(15),
    row_labels=_sequence_labels(15, lambda n: f"{WORLDS[n // 3]}, {_PLACES[n % 3]} place"),
    source="menu.c:12427", notes=("Podium scene after each world's trophy race, by finishing place.",)))
_add(Schema(MISC, 32, "Stone surface slowdown", 4, (
    Field("value", "Speed factor", 0, "f32", minimum=0.01, maximum=10, source="racer.c:5412, racer.c:1900",
          note="Speed multiplier (also a divisor for hovercraft, so it must be positive)."),),
    count=5, labels=lambda i: "0 wheels (unread)" if i == 0 else f"{i} wheel{'s' if i > 1 else ''} on stone",
    source="racer.c:5412"))

# 65-69 ------------------------------------------------------------------------------------------

TITLES[65] = "Magic codes"


def _list_bases(stride: int) -> Callable[[bytes], tuple[int, ...]]:
    def bases(raw: bytes) -> tuple[int, ...]:
        found, position = [], 0
        while True:
            if position >= len(raw):
                raise ValueError("List has no terminator")
            if struct.unpack_from(">b", raw, position)[0] < 0:
                return tuple(found)
            if position + stride > len(raw):
                raise ValueError("List runs past the entry")
            found.append(position)
            position += stride
    return bases


_add(Schema(MISC, 66, "Title screen demos", 3, (
    _level("level", "Level", 0, source="menu.c:3359", note="Level shown. Demo 1 must be the title sequence; "
           "reusing its level later shows the logo again."),
    Field("players", "Mode", 1, "s8", enum=((-2, "Timed AI demo"), (-1, "No players"), (0, "Title sequence"))),
    Field("cutscene", "Cutscene", 2, "s8", minimum=0, maximum=127, note="100 = demo race.")),
    bases=_list_bases(3), labels=lambda i: f"Demo {i + 1}", source="menu.c:3359, menu.c:3467",
    notes=("Attract-mode playlist on the title screen. The number of demos is fixed.",)))
_add(Schema(MISC, 67, "Boss cutscene levels", 2, (
    _level("boss", "Boss race", 0, read_only=True, source="game.c:417",
           note="Every boss race level must stay in this list, so this column is fixed."),
    _level("scene", "Cutscene level", 1, source="game.c:417, vehicle_tricky.c:288",
           note="Level that plays the boss's intro and result scenes.")),
    count=10, labels=lambda i: f"{WORLDS[i // 2] if i < 8 else 'Wizpig'} {i % 2 + 1}", source="game.c:417"))
_add(Schema(MISC, 68, "Story event levels", 1, (
    _level("level", "Level", 0, source="game.c:434, game.c:448, vehicle_tricky.c:284"),),
    count=8, labels=_labels(("Dino Domain key door", "Sherbet Island key door", "Snowflake Mountain key door",
                             "Dragon Forest key door", "Wizpig face", "After Wizpig 1", "Ending part 2",
                             "Ending part 1")),
    source="game.c:434", notes=("Cutscene levels for story events.",)))
_add(Schema(MISC, 69, "Credits backgrounds", 4, (
    _level("level", "Level", 0, source="menu.c:13323"),
    Field("cutscene", "Cutscene", 2, "s8", minimum=0, maximum=127)),
    bases=_list_bases(4), labels=lambda i: f"Scene {i + 1}" + (" (start after beating Wizpig 2)" if i == 9 else ""),
    source="menu.c:13101", notes=("Level flyovers behind the credits, about 11 seconds each. The number of scenes is fixed.",)))


def _validate(session, index: int, original: bytes, raw: bytes) -> None:
    if index == 65:
        found = magic_codes.problems(original, raw)
        if found:
            raise ValueError("; ".join(found[:5]))
        return
    _schema_validate(session, index, original, raw)


_schema_validate = make_validator(MISC)


def register_misc() -> None:
    """Install the MISC writer and its layouts (idempotent)."""
    for schema in _SPECS:
        register_schema(schema)
    register(SPEC)


SPEC = SectionSpec(MISC, "fixed", "MISC table", "objects.c:752 (whole section in RAM), get_misc_asset",
                   validate=_validate, describe=lambda index, original, raw: describe(index, original, raw))


def describe(index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
    """Export-report lines: changed fields by name."""
    from src.core.data_schema import schema_for
    if index == 65:
        before, after = magic_codes.parse(original), magic_codes.parse(raw)
        return tuple(f"{magic_codes.EFFECTS[i] if i < len(magic_codes.EFFECTS) else i}: "
                     f"{a.code.decode('ascii', 'replace')} / {a.description.decode('ascii', 'replace')} → "
                     f"{b.code.decode('ascii', 'replace')} / {b.description.decode('ascii', 'replace')}"
                     for i, (a, b) in enumerate(zip(before, after)) if a != b)
    schema = schema_for(MISC, index)
    lines = [f"Entry {index}: {TITLES.get(index, '')}"]
    if schema is None:
        return tuple(lines)
    for item in schema.header:
        if item.read_stored(raw) != item.read_stored(original):
            lines.append(f"{item.label}: {item.text(original)} → {item.text(raw)}")
    for record in range(schema.records(raw)):
        base = schema.base(record, raw)
        for item in schema.fields:
            if item.read_stored(raw, base) != item.read_stored(original, base):
                lines.append(f"{schema.label(record, raw)}, {item.label}: {item.text(original, base)} → {item.text(raw, base)}")
    return tuple(lines)
