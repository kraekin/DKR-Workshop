"""Asset ID lists: HUD (17), menu (18), weather (19) and particle sprites (47). No Qt/GL.

Each section is loaded whole and read up to a -1 terminator; the game then
indexes HUD and menu slots by fixed numbers (game_ui.h:189 HudAssets,
menu.h:742 MenuTextures). So the lists keep their length, terminator and
padding, and every slot keeps its type bits:

    0xC000 2D texture (low 14 bits), 0x8000 sprite, 0x4000 level object, 0 object model

(game_ui.h:7-13, game_ui.c:3830 hud_draw_element, menu.c:13869
menu_element_render). Weather IDs are whole s32 texture IDs (bit 15 = 3D
table) or a sprite ID (weather.c:173-178, 812-814). Section 47 only keeps
sprites resident for particles (particles.c:426-438).

A replacement asset must exist in the same table and have at least the
original asset's frames, because animated slots step through frames.
"""
from __future__ import annotations

import struct
from collections.abc import Callable
from typing import TYPE_CHECKING

from src.core.data_schema import Field, Schema, register_schema, schema_for
from src.core.rom import AssetType
from src.core.section_writer import SectionSpec, register
from src.core.special_art import PORTRAIT_NAMES

if TYPE_CHECKING:
    from src.core.editing import EditSession

TYPE_TEXTURE, TYPE_SPRITE, TYPE_OBJECT, TYPE_MODEL = 3, 2, 1, 0
TYPE_NAMES = ((TYPE_MODEL, "Object model"), (TYPE_OBJECT, "Level object"), (TYPE_SPRITE, "Sprite"), (TYPE_TEXTURE, "2D texture"))

HUD_SLOTS = (
    "Race position 1st-8th", "Weapon icon", "Treasure meter", "Position suffix (st/nd/rd/th)", "Lap separator /",
    "FINISH", "LAP label", "GO", "Spinning banana", "Large digits", "Small digits", "Time separator :",
    "Small time separator :", "Race time label", "Minimap dot", "Lap separator / (multiplayer)", "Lap flag",
    "Magnet reticle", "Count x", "Gold balloon icon", "Stopwatch body (object)", "Banana icon", "GET READY",
    "Banana sparkle", "Lap text FINAL", "Lap text LAP", "Lap text 2", "Minimap arrow", "Count x (small)",
    "Course cue: exclamation", "Course cue: down", "Course cue: U-turn", "Course cue: 90° turn", "Course cue: 45° turn",
    "Stopwatch hand (object)", "WRONG", "WAY", "GO (small)", "LAP (small)", "GET READY (small)", "PRO-AM logo (unused)",
    "FINAL (small)", "FINISH (small)", "2 (small)", "WAY (small)", "WRONG (small)", "Speedometer needle",
    "Speedometer 0", "Speedometer 30", "Speedometer 60", "Speedometer 90", "Speedometer 120", "Speedometer 150",
    "Speedometer background", "Silver coin tally", "Weapon count",
    # By characterId (game_ui.c:1218). The decomp's TEXTURE_ICON_PORTRAIT_* names (menu.h:793) are in another order.
    *(f"Portrait: {name}" for name in PORTRAIT_NAMES), "Egg challenge icon", "Finish place 1",
    "Finish place suffix", "Diamond balloon icon",
)
# HUD slots the game always loads as sprites, or spawns as objects, whatever their bits say (game_ui.c:342-348, 1486).
HUD_FORCED_SPRITES = frozenset((1, 8, 17, 23))
HUD_OBJECTS = frozenset((20, 34))

_WORLDS = ("Dino Domain", "Sherbet Island", "Snowflake Mountain", "Dragon Forest", "Future Fun Land")
MENU_SLOTS = (
    ("Large digits", "Large :", "Small digits", "Small :", "Vehicle image frame (model)",
     "Track viewport frame 1 (model)", "Track viewport frame 2 (model)", "Track viewport frame 3 (model)")
    + tuple(f"Track select stack {1 + i // 3} tile {1 + i % 3}" for i in range(6))
    + tuple(f"{world} background {part}" for world in _WORLDS for part in ("top", "bottom"))
    + tuple(f"Vehicle icon {v} {part}" for v in ("car", "hovercraft", "plane") for part in ("top", "bottom"))
    + tuple(f"Vehicle select icon {i + 1}" for i in range(6))
    + tuple(f"Time trial option icon {i + 1}" for i in range(8))
    + tuple(f"Player {i + 1} icon" for i in range(4))
    + ("Vehicle title", "Time trial title")
    + tuple(f"Character portrait {i + 1}" for i in range(10))
    + ("Arrow left", "Arrow up", "Arrow right", "Arrow down", "Gold balloon", "Diamond balloon", "Cross marker x",
       "Wood button surface", "Option bar surface", "Alternate bar surface", "Save icon: bin", "Save icon: N64",
       "Save icon: time trial", "Save icon: Controller Pak", "Save icon: file cabinet", "Save icon: ghosts",
       "Trophy (game status)", "Key (game status)", "Wizpig amulet piece", "T.T. amulet piece")
    + tuple(f"Title logo tile {i + 1}" for i in range(11))
    + tuple(f"Japanese title logo tile {i + 1} (unused)" for i in range(11))
    + ("Game status balloon", "Game status balloon (after Adventure 2)", "Image 17 (unused)", "T.T. head (track select)")
)
WEATHER_SLOTS = ("Snowflake texture", "Rain texture", "Second rain texture (unused)", "Rain splash sprite",
                 "Unused 4", "Unused 5")
WEATHER_SPRITES = frozenset((3,))
DUMMY_COUNT = 12


def _decode(word: int) -> tuple[str, int]:
    kind = word >> 14
    return {TYPE_TEXTURE: "texture", TYPE_SPRITE: "sprite", TYPE_OBJECT: "object", TYPE_MODEL: "model"}[kind], word & 0x3FFF


def _typed_schema(section: AssetType, title: str, names: tuple[str, ...], source: str, notes: tuple[str, ...]) -> Schema:
    def thumbnail(raw: bytes, record: int) -> tuple[str, int] | None:
        return _decode(struct.unpack_from(">H", raw, 2 * record)[0])
    return Schema(section, 0, title, 2, (
        Field("kind", "Type", 0, "u16", mask=0xC000, enum=TYPE_NAMES, read_only=True,
              note="Texture, sprite, level object or model. Fixed per slot: the game draws and positions each kind differently."),
        Field("id", "Asset ID", 0, "u16", mask=0x3FFF, maximum=0x3FFE, reference="slot_asset",
              note="ID in the slot's table: 2D textures (section 4), sprites (12), level objects (translation section 35) or object models (28)."),
    ), count=len(names), labels=lambda i: names[i] if i < len(names) else str(i), source=source, notes=notes,
        thumbnail=thumbnail)


HUD = _typed_schema(AssetType.HUD_ELEMENT_IDS, "HUD artwork", HUD_SLOTS, "game_ui.c:329, game_ui.h:189 HudAssets",
                    ("Artwork for every HUD element. Replacements must have at least the original frame count "
                     "(digits, positions and animated icons step through frames).",))
MENU = _typed_schema(AssetType.MENU_ELEMENT_IDS, "Menu artwork", MENU_SLOTS, "menu.c:13787, menu.h:742 MenuTextures",
                     ("Artwork used by the menus and the title screen. The About window also reads the title tiles.",))
WEATHER = Schema(AssetType.WEATHER_PARTICLES, 0, "Weather artwork", 4, (
    Field("table", "Table", 2, "u16", mask=0x8000, enum=((0, "2D"), (1, "3D")),
          note="Texture table: 2D (section 4) or 3D (section 2). The splash slot is a sprite and must stay 2D."),
    Field("id", "Asset ID", 2, "u16", mask=0x7FFF, reference="weather_asset",
          note="Texture ID (or sprite ID for the rain splash)."),
), count=len(WEATHER_SLOTS), labels=lambda i: WEATHER_SLOTS[i] if i < len(WEATHER_SLOTS) else str(i),
    source="weather.c:173-178, 318-366, 812-814",
    notes=("Snow and rain artwork. Entries are 32-bit; the high half must stay 0.",),
    thumbnail=lambda raw, record: ("sprite" if record in WEATHER_SPRITES else "texture",
                                   struct.unpack_from(">H", raw, 4 * record + 2)[0]))
DUMMY = Schema(AssetType.DUMMY_PARTICLE_IDS, 0, "Particle sprites kept loaded", 2, (
    Field("id", "Sprite ID", 0, "u16", mask=0x3FFF, maximum=0x3FFE, reference="sprite",
          note="Sprite kept in memory for particles (particles.c:426). This only affects loading, not what particles show."),
), count=DUMMY_COUNT, labels=lambda i: f"Sprite {i + 1}", source="particles.c:104, 426-438",
    notes=("Particles choose their own sprites (section 40); this list only keeps those sprites loaded so "
           "they do not load mid-race.",),
    thumbnail=lambda raw, record: ("sprite", struct.unpack_from(">H", raw, 2 * record)[0] & 0x3FFF))

SCHEMAS = (HUD, MENU, WEATHER, DUMMY)


def asset_frames(session: EditSession, kind: str, ident: int) -> int:
    """Frames of an existing asset; raises ValueError when it does not exist."""
    from src.core.textures import load_sprite, load_texture
    source = session.asset_source
    if kind == "texture":
        table = AssetType.TEXTURES_3D if ident & 0x8000 else AssetType.TEXTURES_2D
        index = ident & 0x7FFF
        if not 0 <= index < source.count(table):
            raise ValueError(f"texture {index} is outside the {'3D' if ident & 0x8000 else '2D'} texture table")
        return len(load_texture(source, index, asset_type=table).frames)
    if kind == "sprite":
        if not 0 <= ident < source.count(AssetType.SPRITES):
            raise ValueError(f"sprite {ident} is outside the sprite table")
        return load_sprite(source, ident).frame_count
    if kind == "model":
        if not 0 <= ident < source.count(AssetType.OBJECT_MODELS):
            raise ValueError(f"object model {ident} does not exist")
        return 1
    if kind == "object":
        if not 0 <= ident <= 0xFF:
            raise ValueError("HUD objects are stored in 8 bits (0-255)")
        translation = source.section(AssetType.LEVEL_OBJECT_TRANSLATION_TABLE)
        header = struct.unpack_from(">h", translation, 2 * ident)[0]
        if not 0 <= header < source.count(AssetType.OBJECTS):
            raise ValueError(f"level object {ident} has no object header")
        return 1
    raise ValueError(f"unknown asset kind {kind}")


def _validator(schema: Schema) -> Callable[[EditSession, int, bytes, bytes], None]:
    def validate(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
        if len(raw) != len(original):
            raise ValueError("The list keeps its size")
        problems = list(schema.problems(raw, original))
        used = schema.count * schema.record_size
        if raw[used:] != original[used:]:
            problems.append("The terminator and padding after the last slot cannot change")
        for record in range(schema.count):
            start = record * schema.record_size
            if raw[start:start + schema.record_size] == original[start:start + schema.record_size]:
                continue
            name = schema.label(record, raw)
            if schema is WEATHER and raw[start:start + 2] != b"\0\0":
                problems.append(f"{name}: the high half of the ID must stay 0")
                continue
            if schema is WEATHER and record in WEATHER_SPRITES and raw[start + 2] & 0x80:
                problems.append(f"{name}: the rain splash is a sprite, not a 3D texture")
                continue
            if schema.record_size == 2 and struct.unpack_from(">H", raw, start)[0] == 0xFFFF:
                problems.append(f"{name}: 0xFFFF would end the list early")
                continue
            new, old = schema.thumbnail(raw, record), schema.thumbnail(original, record)
            try:
                frames = asset_frames(session, *new)
                if old != new and new[0] in ("texture", "sprite"):
                    before = asset_frames(session, *old)
                    if frames < before:
                        problems.append(f"{name}: needs at least {before} frame(s) like the original, not {frames}")
            except ValueError as error:
                problems.append(f"{name}: {error}")
        if problems:
            raise ValueError("; ".join(problems[:5]))
    return validate


def describe_for(schema: Schema) -> Callable[[int, bytes, bytes], tuple[str, ...]]:
    def describe(index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
        lines = [schema.title]
        for record in range(schema.count):
            before, after = schema.thumbnail(original, record), schema.thumbnail(raw, record)
            if before != after:
                lines.append(f"{schema.label(record, raw)}: {before[0]} {before[1]} → {after[0]} {after[1]}")
        return tuple(lines)
    return describe


def register_id_lists() -> None:
    for schema in SCHEMAS:
        register_schema(schema)
        register(SectionSpec(schema.section, "record", schema.title, schema.source,
                             validate=_validator(schema), describe=describe_for(schema)))


def check_stock(session: EditSession) -> None:
    """Every stock list passes its own checks (used by tests)."""
    for schema in SCHEMAS:
        raw = session.original_asset(schema.section, 0)
        assert schema_for(schema.section, 0) is schema
        _validator(schema)(session, 0, raw, raw)
