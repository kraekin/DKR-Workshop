"""Declarative record layouts for the Game Data editor, without Qt/GL.

A ``Schema`` describes the records inside one entry of a data section: where
they start, how big each is, and the typed fields in each. The Game Data window
renders any registered schema as an editable table, and ``make_validator``
turns the same field ranges into the section writer's validation, so the
editor and the export refuse the same values. Bytes no field covers are never
touched. Each field names the decomp code that reads it (``source``).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import math
import struct
from typing import TYPE_CHECKING

from src.core.rom import AssetType

if TYPE_CHECKING:
    from src.core.editing import EditSession

# kind: (struct code, size)
FIELD_KINDS: dict[str, tuple[str, int]] = {
    "u8": ("B", 1), "s8": ("b", 1), "u16": ("H", 2), "s16": ("h", 2),
    "u32": ("I", 4), "s32": ("i", 4), "f32": ("f", 4),
}
# Reference kinds the editor can offer pickers for (filled in by later phases).
REFERENCE_KINDS = frozenset({"", "level", "texture_2d", "texture_3d", "sprite", "object",
                             "particle", "particle_behavior", "misc", "text", "sound", "song"})

Value = int | float


def _limits(kind: str) -> tuple[Value, Value]:
    code, size = FIELD_KINDS[kind]
    if code == "f":
        return -math.inf, math.inf
    bits = 8 * size
    return (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if code.islower() else (0, (1 << bits) - 1)


@dataclass(frozen=True)
class Field:
    """One typed value at ``offset`` inside each record.

    ``scale`` converts the stored integer to the shown value (shown = stored *
    scale), for fixed-point numbers. ``enum`` maps stored values to names; when
    present only those values are allowed. ``minimum``/``maximum`` bound the
    shown value and default to the type's own range.
    """
    key: str
    label: str
    offset: int
    kind: str
    minimum: Value | None = None
    maximum: Value | None = None
    enum: tuple[tuple[int, str], ...] = ()
    unit: str = ""
    note: str = ""
    source: str = ""
    reference: str = ""
    little_endian: bool = False
    scale: float = 1.0
    read_only: bool = False

    def __post_init__(self) -> None:
        if self.kind not in FIELD_KINDS:
            raise ValueError(f"{self.key}: unknown field type {self.kind!r}")
        if self.offset < 0:
            raise ValueError(f"{self.key}: negative offset")
        if self.reference not in REFERENCE_KINDS:
            raise ValueError(f"{self.key}: unknown reference kind {self.reference!r}")
        if self.scale <= 0 or (self.scale != 1 and self.is_float):
            raise ValueError(f"{self.key}: invalid scale")
        low, high = _limits(self.kind)
        for value, _ in self.enum:
            if not low <= value <= high:
                raise ValueError(f"{self.key}: enum value {value} does not fit {self.kind}")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError(f"{self.key}: minimum above maximum")

    @property
    def size(self) -> int:
        return FIELD_KINDS[self.kind][1]

    @property
    def is_float(self) -> bool:
        return self.kind == "f32"

    @property
    def format(self) -> str:
        return ("<" if self.little_endian else ">") + FIELD_KINDS[self.kind][0]

    @property
    def stored_range(self) -> tuple[Value, Value]:
        low, high = _limits(self.kind)
        if self.minimum is not None:
            low = max(low, self.minimum if self.is_float else math.ceil(self.minimum / self.scale - 1e-9))
        if self.maximum is not None:
            high = min(high, self.maximum if self.is_float else math.floor(self.maximum / self.scale + 1e-9))
        return low, high

    @property
    def shown_range(self) -> tuple[Value, Value]:
        low, high = self.stored_range
        return self._shown(low), self._shown(high)

    def _shown(self, stored: Value) -> Value:
        if self.is_float or self.scale == 1 or math.isinf(stored):
            return stored
        return stored * self.scale

    def read_stored(self, raw: bytes, base: int = 0) -> Value:
        return struct.unpack_from(self.format, raw, base + self.offset)[0]

    def read(self, raw: bytes, base: int = 0) -> Value:
        return self._shown(self.read_stored(raw, base))

    def name_of(self, stored: Value) -> str | None:
        return next((name for value, name in self.enum if value == stored), None)

    def text(self, raw: bytes, base: int = 0) -> str:
        stored = self.read_stored(raw, base)
        name = self.name_of(stored)
        if name is not None:
            return name
        if self.enum:
            return f"Unknown ({stored})"
        value = self._shown(stored)
        if self.is_float:
            return f"{value:g}"
        return f"{value:g}" if self.scale != 1 else str(value)

    def check_stored(self, stored: Value) -> None:
        """Raise ValueError when the game must not receive this stored value."""
        if self.is_float:
            if not isinstance(stored, (int, float)) or not math.isfinite(stored):
                raise ValueError(f"{self.label} must be a finite number")
        elif type(stored) is not int:
            raise ValueError(f"{self.label} must be a whole number")
        if self.enum and self.name_of(stored) is None:
            raise ValueError(f"{self.label}: {stored} is not one of the allowed values")
        low, high = self.stored_range
        if not low <= stored <= high:
            raise ValueError(f"{self.label} must be in {self._shown(low):g}..{self._shown(high):g}")

    def to_stored(self, shown: Value | str) -> Value:
        """Convert a typed or picked value (number or enum name) to the stored value."""
        if isinstance(shown, str):
            text = shown.strip()
            match = next((value for value, name in self.enum if name == text), None)
            if match is not None:
                return match
            try:
                shown = float(text) if self.is_float or self.scale != 1 or "." in text else int(text, 0)
            except ValueError as error:
                raise ValueError(f"{self.label}: {shown!r} is not a number") from error
        if self.is_float:
            stored: Value = float(shown)
        else:
            stored = shown / self.scale if self.scale != 1 else shown
            if isinstance(stored, float):
                if not math.isfinite(stored) or abs(stored - round(stored)) > 1e-6:
                    raise ValueError(f"{self.label} must be a multiple of {self.scale:g}")
                stored = int(round(stored))
        self.check_stored(stored)
        if self.is_float:
            # Round trip through f32 so the stored value is the one the game reads.
            stored = struct.unpack(">f", struct.pack(">f", stored))[0]
        return stored

    def write(self, raw: bytes, value: Value | str, base: int = 0) -> bytes:
        if self.read_only:
            raise ValueError(f"{self.label} is read-only")
        out = bytearray(raw)
        struct.pack_into(self.format, out, base + self.offset, self.to_stored(value))
        return bytes(out)


@dataclass(frozen=True)
class Schema:
    """Records inside one entry of a section (or every entry when ``index`` is None).

    ``count`` fixes the number of records; None means as many whole records as
    fit after ``start``. ``labels`` names each record (e.g. a character).
    """
    section: AssetType
    index: int | None
    title: str
    record_size: int
    fields: tuple[Field, ...]
    start: int = 0
    count: int | None = None
    labels: Callable[[int], str] | None = None
    notes: tuple[str, ...] = field(default=())
    source: str = ""

    def __post_init__(self) -> None:
        if self.record_size <= 0 or self.start < 0:
            raise ValueError(f"{self.title}: invalid record layout")
        keys = [f.key for f in self.fields]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{self.title}: duplicate field keys")
        used: dict[int, str] = {}
        for item in self.fields:
            if item.offset + item.size > self.record_size:
                raise ValueError(f"{self.title}: {item.key} runs past the {self.record_size}-byte record")
            for byte in range(item.offset, item.offset + item.size):
                if byte in used:
                    raise ValueError(f"{self.title}: {item.key} overlaps {used[byte]}")
                used[byte] = item.key

    def field(self, key: str) -> Field:
        for item in self.fields:
            if item.key == key:
                return item
        raise KeyError(key)

    def records(self, raw: bytes) -> int:
        fit = max(0, (len(raw) - self.start) // self.record_size)
        if self.count is None:
            return fit
        if self.count > fit:
            raise ValueError(f"{self.title}: entry holds {fit} records, expected {self.count}")
        return self.count

    def base(self, record: int) -> int:
        return self.start + record * self.record_size

    def label(self, record: int) -> str:
        return self.labels(record) if self.labels is not None else str(record)

    def value(self, raw: bytes, record: int, key: str) -> Value:
        return self.field(key).read(raw, self.base(self._record(raw, record)))

    def text(self, raw: bytes, record: int, key: str) -> str:
        return self.field(key).text(raw, self.base(self._record(raw, record)))

    def with_value(self, raw: bytes, record: int, key: str, value: Value | str) -> bytes:
        return self.field(key).write(raw, value, self.base(self._record(raw, record)))

    def _record(self, raw: bytes, record: int) -> int:
        if type(record) is not int or not 0 <= record < self.records(raw):
            raise ValueError(f"{self.title}: record {record} does not exist")
        return record

    def problems(self, raw: bytes, original: bytes | None = None) -> tuple[str, ...]:
        """Fields outside their allowed values. With ``original``, only changed fields count,
        so values the original game already stores are never refused."""
        found: list[str] = []
        try:
            count = self.records(raw)
        except ValueError as error:
            return (str(error),)
        for record in range(count):
            base = self.base(record)
            for item in self.fields:
                stored = item.read_stored(raw, base)
                if original is not None and len(original) == len(raw) and stored == item.read_stored(original, base):
                    continue
                if item.read_only and original is not None:
                    found.append(f"{self.label(record)}: {item.label} is read-only")
                    continue
                try:
                    item.check_stored(stored)
                except ValueError as error:
                    found.append(f"{self.label(record)}: {error}")
        return tuple(found)


# (section, entry index or None for every entry) -> schema
SCHEMAS: dict[tuple[AssetType, int | None], Schema] = {}


def register_schema(schema: Schema) -> Schema:
    key = schema.section, schema.index
    if key in SCHEMAS and SCHEMAS[key] != schema:
        raise ValueError(f"{schema.section.name} {schema.index} already has a layout")
    SCHEMAS[key] = schema
    return schema


def unregister_schema(section: AssetType, index: int | None) -> None:
    SCHEMAS.pop((section, index), None)


def schema_for(section: AssetType, index: int) -> Schema | None:
    return SCHEMAS.get((section, index)) or SCHEMAS.get((section, None))


def make_validator(section: AssetType) -> Callable[["EditSession", int, bytes, bytes], None]:
    """Validator for a section whose entries are described by registered schemas."""
    def validate(session: "EditSession", index: int, original: bytes, raw: bytes) -> None:
        schema = schema_for(section, index)
        if schema is None:
            if raw != original:
                raise ValueError(f"{section.name} {index} has no known layout and cannot change")
            return
        problems = schema.problems(raw, original if original else None)
        if problems:
            raise ValueError("; ".join(problems[:5]) + (" …" if len(problems) > 5 else ""))
    return validate


# Short descriptions for the Game Data window's section list.
SECTION_DESCRIPTIONS: dict[AssetType, str] = {
    AssetType.AI_BEHAVIOUR: "AI racer behaviour presets (10 × 24 B).",
    AssetType.TEXTURES_3D: "Track and object textures. Edit them in the Texture & Sprite Browser.",
    AssetType.TEXTURES_2D: "HUD, menu and sprite textures. Edit them in the Texture & Sprite Browser.",
    AssetType.GAME_TEXT: "In-game textboxes and dialogue.",
    AssetType.MENU_TEXT: "Menu strings in four languages.",
    AssetType.SCREENS: "Empty in USA Rev 1.",
    AssetType.SPRITES: "Sprite frame tables. Edit them in the Texture & Sprite Browser.",
    AssetType.EMPTY_14: "Empty in USA Rev 1.",
    AssetType.MISC: "70 tables: racer stats, acceleration curves, weapon tables, track lists, magic codes and more.",
    AssetType.HUD_ELEMENT_IDS: "Texture and sprite IDs used by the HUD.",
    AssetType.MENU_ELEMENT_IDS: "Texture and sprite IDs used by menus.",
    AssetType.WEATHER_PARTICLES: "Particle IDs used by weather effects.",
    AssetType.LEVEL_OBJECT_MAPS: "Object placements per map. Edit them in the viewport and inspector.",
    AssetType.LEVEL_HEADERS: "Level settings. Edit them in the Level panel.",
    AssetType.LEVEL_NAMES: "Course names. Edit them with Course Names.",
    AssetType.LEVEL_MODELS: "Track geometry. Edit it with Import Track and the Materials and Geometry panels.",
    AssetType.OBJECT_MODELS: "Object models. Edit them in the Model Editor.",
    AssetType.ANIMATION_IDS: "First animation clip of each object model.",
    AssetType.OBJECT_ANIMATIONS: "Object animation clips.",
    AssetType.OBJECTS: "Object definitions. Edit them in Global Object Properties.",
    AssetType.LEVEL_OBJECT_TRANSLATION_TABLE: "Maps object-map IDs to object definitions.",
    AssetType.EMPTY_37: "Empty in USA Rev 1.",
    AssetType.AUDIO: "Sound banks, music sequences and sound tables.",
    AssetType.PARTICLES: "Particle descriptors (70 × 24 B).",
    AssetType.PARTICLE_BEHAVIORS: "Particle emitters (75 × 160 B).",
    AssetType.FONTS: "Font metrics.",
    AssetType.JAPANESE_FONTS: "Japanese font glyphs (not used by the USA game).",
    AssetType.DUMMY_PARTICLE_IDS: "Particle ID list.",
    AssetType.TTGHOSTS: "Staff time-trial ghosts.",
}

_WORDS = {"AI": "AI", "HUD": "HUD", "IDS": "IDs", "2D": "2D", "3D": "3D", "TTGHOSTS": "T.T. ghosts"}


def section_title(section: AssetType) -> str:
    """Readable section name, e.g. ``HUD_ELEMENT_IDS`` -> ``HUD element IDs``."""
    words = [_WORDS.get(word, word.lower()) for word in section.name.split("_")]
    title = " ".join(words)
    return title[:1].upper() + title[1:]
