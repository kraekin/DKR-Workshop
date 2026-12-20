"""AI behaviour presets (section 0, table 1): layout, checks and registration. No Qt/GL.

Sources (decomp): racer.h:115-144 (AiBehaviourTable, AI_* rows and columns),
game.c:705-753 aitable_init (one preset per level load, chosen by the level
header's ten AI preset IDs), racer.c:327-431 (interpolation by position among
the computer racers), racer.c:550-595 (per-frame step increments and the
0..100 clamp), racer.c:7536-7559 (virtual bananas -> top speed).
"""
from __future__ import annotations

import math
import struct

from src.core.data_schema import Field, Schema, make_validator, register_schema
from src.core.rom import AssetType
from src.core.section_writer import SectionSpec, register

SECTION = AssetType.AI_BEHAVIOUR
ROWS = ("Empowered boost", "Balloon upgrade", "Weapon attack", "Blue balloon / boost")
ROW_NOTES = (
    "Chance (%) that an AI releases A for an empowered zipper boost.",
    "Chance (%) that an AI upgrades a level-0 balloon on pickup.",
    "Chance (%) to fire at a human racer when the leading human is 1st or 2nd.",
    "Chance (%) to swap to a blue balloon or fire a boost when a human leads.",
)
BANANA_LIMIT = 20.0  # The game clamps the result to +-20 (racer.c:7536, 9007).
PRESET_NAMES = {5: "menus and demos", 9: "Ultimate AI cheat"}


def _check(raw: bytes) -> tuple[str, ...]:
    rear, lead = struct.unpack_from(">ff", raw, 0)
    found = []
    for name, value in (("Rearmost AI bananas", rear), ("Leading AI bananas", lead)):
        if not math.isfinite(value):
            found.append(f"{name} must be a number")
    return tuple(found)


SCHEMA = Schema(
    SECTION, None, "AI behaviour preset", 4, (
        Field("min", "Rearmost AI", 0, "s8", minimum=0, maximum=100, unit="%",
              note="Chance for the computer racer furthest back (most racers ahead of it)."),
        Field("max", "Leading AI", 1, "s8", minimum=0, maximum=100, unit="%",
              note="Chance for the computer racer in front. Others are interpolated by position."),
        Field("min_step", "Rearmost step", 2, "s8", minimum=0, maximum=100,
              note="Added to the rearmost chance each frame the leading human does this action (racer.c:544-580). "
                   "Values over 100 become 100; resets on the next level load."),
        Field("max_step", "Leading step", 3, "s8", minimum=0, maximum=100,
              note="Added to the leading chance each frame the leading human does this action."),
    ),
    start=8, count=4, labels=lambda i: ROWS[i] if i < len(ROWS) else str(i),
    header=(
        Field("rear", "Rearmost AI bananas", 0, "f32", minimum=-BANANA_LIMIT, maximum=BANANA_LIMIT,
              note="Virtual banana count for the computer racer furthest back: +2.5% top speed per banana "
                   "(racer.c:7536). Below -22.4 the game's square root fails, so the editor keeps -20..20."),
        Field("lead", "Leading AI bananas", 4, "f32", minimum=-BANANA_LIMIT, maximum=BANANA_LIMIT,
              note="Virtual banana count for the leading computer racer. Usually at least the rearmost value, "
                   "so trailing AI catch up (rubber-banding)."),
    ),
    check=_check, source="racer.h:140 AiBehaviourTable, game.c:705 aitable_init",
    notes=("One preset is loaded per level, chosen by the level header's AI preset IDs (Settings tab). Boss and Taj "
           "races replace the banana values with MISC 18 and 17. The Ultimate AI cheat uses preset 9; menus and "
           "demos use preset 5.",
           "Rows: " + " ".join(f"{name}: {note}" for name, note in zip(ROWS, ROW_NOTES))),
)

def describe(index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
    lines = [preset_name(index)]
    for item in SCHEMA.header:
        if item.read_stored(raw) != item.read_stored(original):
            lines.append(f"{item.label}: {item.text(original)} → {item.text(raw)}")
    for record in range(SCHEMA.records(raw)):
        base = SCHEMA.base(record, raw)
        for item in SCHEMA.fields:
            if item.read_stored(raw, base) != item.read_stored(original, base):
                lines.append(f"{SCHEMA.label(record, raw)}, {item.label}: {item.text(original, base)} → {item.text(raw, base)}")
    return tuple(lines)


SPEC = SectionSpec(SECTION, "fixed", "AI behaviour presets", "game.c:705 aitable_init, racer.c:327",
                   validate=make_validator(SECTION), describe=describe)


def preset_name(index: int) -> str:
    return f"Preset {index}" + (f" ({PRESET_NAMES[index]})" if index in PRESET_NAMES else "")


def register_ai_behaviour() -> None:
    register_schema(SCHEMA)
    register(SPEC)
