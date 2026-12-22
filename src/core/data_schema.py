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
REFERENCE_KINDS = frozenset({"", "level", "texture_2d", "texture_3d", "texture", "sprite", "object",
                             "particle", "particle_behavior", "misc", "text", "sound", "song",
                             # Row-dependent: the picker depends on another field of the same record.
                             "particle_texture", "slot_asset", "weather_asset", "font_texture", "colour_cycle"})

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
    bias: int = 0  # shown = stored * scale + bias (e.g. fog distances stored minus 900)
    # "time": frames at 60 Hz shown as M:SS.hh; "initials": three letters packed 5 bits each.
    display: str = ""
    # Nonzero: the value is these bits of the stored word (other bits are kept on write).
    mask: int = 0

    def __post_init__(self) -> None:
        if self.kind not in FIELD_KINDS:
            raise ValueError(f"{self.key}: unknown field type {self.kind!r}")
        if self.offset < 0:
            raise ValueError(f"{self.key}: negative offset")
        if self.reference not in REFERENCE_KINDS:
            raise ValueError(f"{self.key}: unknown reference kind {self.reference!r}")
        if self.display not in ("", "time", "initials") or (self.display and (self.is_float or self.enum or self.scale != 1)):
            raise ValueError(f"{self.key}: invalid display {self.display!r}")
        if self.scale <= 0 or ((self.scale != 1 or self.bias) and self.is_float):
            raise ValueError(f"{self.key}: invalid scale")
        low, high = _limits(self.kind)
        for value, _ in self.enum:
            if not low <= value <= high:
                raise ValueError(f"{self.key}: enum value {value} does not fit {self.kind}")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError(f"{self.key}: minimum above maximum")
        if self.mask and (self.is_float or self.kind.startswith("s") or self.mask > high):
            raise ValueError(f"{self.key}: bit masks need an unsigned integer field")

    @property
    def shift(self) -> int:
        return (self.mask & -self.mask).bit_length() - 1 if self.mask else 0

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
        if self.mask:
            low, high = 0, self.mask >> self.shift
        if self.minimum is not None:
            low = max(low, self.minimum if self.is_float else math.ceil((self.minimum - self.bias) / self.scale - 1e-9))
        if self.maximum is not None:
            high = min(high, self.maximum if self.is_float else math.floor((self.maximum - self.bias) / self.scale + 1e-9))
        return low, high

    @property
    def shown_range(self) -> tuple[Value, Value]:
        low, high = self.stored_range
        return self._shown(low), self._shown(high)

    def _shown(self, stored: Value) -> Value:
        if self.is_float or math.isinf(stored):
            return stored
        if self.scale == 1:
            return stored + self.bias
        return stored * self.scale + self.bias

    def read_stored(self, raw: bytes, base: int = 0) -> Value:
        value = struct.unpack_from(self.format, raw, base + self.offset)[0]
        return (value & self.mask) >> self.shift if self.mask else value

    def read(self, raw: bytes, base: int = 0) -> Value:
        return self._shown(self.read_stored(raw, base))

    def name_of(self, stored: Value) -> str | None:
        return next((name for value, name in self.enum if value == stored), None)

    def text(self, raw: bytes, base: int = 0) -> str:
        stored = self.read_stored(raw, base)
        if self.display == "time":
            return format_time(int(stored))
        if self.display == "initials":
            return format_initials(int(stored))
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
        if isinstance(shown, str) and self.display == "time":
            shown = parse_time(shown)
        elif isinstance(shown, str) and self.display == "initials":
            shown = parse_initials(shown)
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
            shown = shown - self.bias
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
        stored = self.to_stored(value)
        if self.mask:
            word = struct.unpack_from(self.format, raw, base + self.offset)[0]
            stored = (word & ~self.mask) | (int(stored) << self.shift)
        struct.pack_into(self.format, out, base + self.offset, stored)
        return bytes(out)


@dataclass(frozen=True)
class Schema:
    """Records inside one entry of a section (or every entry when ``index`` is None).

    ``count`` fixes the number of records; None means as many whole records as
    fit after ``start``. ``labels`` names each record (e.g. a character).
    ``header`` fields sit at absolute offsets before the records (counts and
    the like). ``check`` returns whole-entry problems the field ranges cannot
    express (a count larger than the space, durations that sum to zero).
    ``colours`` lists (r, g, b) field keys to show as a swatch, and ``plot``
    lists field keys the window draws as a curve across the records.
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
    header: tuple[Field, ...] = ()
    check: Callable[[bytes], tuple[str, ...]] | None = None
    colours: tuple[tuple[str, str, str], ...] = ()
    plot: tuple[str, ...] = ()
    plot_records: int | None = None  # Records drawn by the plot (default: all)
    # Entries whose records are found by parsing (lists with terminators):
    # ``bases`` returns each record's offset, ``row_labels`` their names.
    bases: Callable[[bytes], tuple[int, ...]] | None = None
    row_labels: Callable[[bytes], tuple[str, ...]] | None = None
    # (kind, id) of the asset a record shows, for a thumbnail: kind is "texture"
    # (bit 15 = 3D table), "sprite", "model" or "object"; None for no picture.
    thumbnail: Callable[[bytes, int], tuple[str, int] | None] | None = None

    def __post_init__(self) -> None:
        if self.record_size <= 0 or self.start < 0:
            raise ValueError(f"{self.title}: invalid record layout")
        keys = [f.key for f in self.fields] + [f.key for f in self.header]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{self.title}: duplicate field keys")
        for item in self.header:
            if self.bases is None and item.offset + item.size > self.start:
                raise ValueError(f"{self.title}: header field {item.key} overlaps the records")
        for triple in self.colours:
            for key in triple:
                if key not in keys:
                    raise ValueError(f"{self.title}: colour field {key} does not exist")
        for key in self.plot:
            if key not in keys or not FIELD_KINDS[self.field(key).kind]:
                raise ValueError(f"{self.title}: plot field {key} does not exist")
        for n, item in enumerate(self.fields):
            if item.offset + item.size > self.record_size:
                raise ValueError(f"{self.title}: {item.key} runs past the {self.record_size}-byte record")
            for other in self.fields[:n]:
                if item.offset < other.offset + other.size and other.offset < item.offset + item.size:
                    # Fields may share a word only as disjoint bit masks of the same word.
                    if not (item.mask and other.mask and item.offset == other.offset and item.size == other.size
                            and not item.mask & other.mask):
                        raise ValueError(f"{self.title}: {item.key} overlaps {other.key}")

    def field(self, key: str) -> Field:
        for item in (*self.fields, *self.header):
            if item.key == key:
                return item
        raise KeyError(key)

    def records(self, raw: bytes) -> int:
        if self.bases is not None:
            return len(self.bases(raw))
        fit = max(0, (len(raw) - self.start) // self.record_size)
        if self.count is None:
            return fit
        if self.count > fit:
            raise ValueError(f"{self.title}: entry holds {fit} records, expected {self.count}")
        return self.count

    def base(self, record: int, raw: bytes | None = None) -> int:
        if self.bases is not None:
            if raw is None:
                raise ValueError(f"{self.title}: record positions depend on the entry")
            return self.bases(raw)[record]
        return self.start + record * self.record_size

    def label(self, record: int, raw: bytes | None = None) -> str:
        if self.row_labels is not None and raw is not None:
            names = self.row_labels(raw)
            if record < len(names):
                return names[record]
        return self.labels(record) if self.labels is not None else str(record)

    def value(self, raw: bytes, record: int, key: str) -> Value:
        return self.field(key).read(raw, self.base(self._record(raw, record), raw))

    def text(self, raw: bytes, record: int, key: str) -> str:
        return self.field(key).text(raw, self.base(self._record(raw, record), raw))

    def with_value(self, raw: bytes, record: int, key: str, value: Value | str) -> bytes:
        return self.field(key).write(raw, value, self.base(self._record(raw, record), raw))

    def header_value(self, raw: bytes, key: str) -> Value:
        return self._header(key).read(raw)

    def header_text(self, raw: bytes, key: str) -> str:
        return self._header(key).text(raw)

    def with_header(self, raw: bytes, key: str, value: Value | str) -> bytes:
        return self._header(key).write(raw, value)

    def _header(self, key: str) -> Field:
        for item in self.header:
            if item.key == key:
                return item
        raise KeyError(key)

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
            if original is not None and self.bases is not None and self.bases(original) != self.bases(raw):
                return (f"{self.title}: the list's structure (number of rows and where they start) cannot change",)
        except (ValueError, IndexError, struct.error) as error:
            return (str(error),)
        for item in self.header:
            stored = item.read_stored(raw)
            if original is not None and len(original) == len(raw) and stored == item.read_stored(original):
                continue
            if item.read_only and original is not None:
                found.append(f"{item.label} is read-only")
                continue
            try:
                item.check_stored(stored)
            except ValueError as error:
                found.append(str(error))
        if self.check is not None and (original is None or raw != original):
            whole = tuple(self.check(raw))
            if original is not None and len(original) == len(raw):
                # Problems the original game data already has are not the user's.
                whole = tuple(p for p in whole if p not in set(self.check(original)))
            found.extend(whole)
        for record in range(count):
            base = self.base(record, raw)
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
    AssetType.HUD_ELEMENT_IDS: "Artwork for every HUD element (70 slots).",
    AssetType.MENU_ELEMENT_IDS: "Artwork for menus and the title screen (106 slots).",
    AssetType.WEATHER_PARTICLES: "Snow and rain textures and the rain splash sprite.",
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
    AssetType.AUDIO: "Sound banks, music sequences and sound tables. Play, edit, import and export them in Edit → Audio Browser.",
    AssetType.PARTICLES: "Particle looks: kind, texture, lifetime, fade, colour (24 B each; new ones can be added).",
    AssetType.PARTICLE_BEHAVIORS: "Particle emitters: timing, direction, speed, randomness (160 B each; new ones can be added).",
    AssetType.FONTS: "Font metrics.",
    AssetType.JAPANESE_FONTS: "Japanese font glyphs (not used by the USA game).",
    AssetType.DUMMY_PARTICLE_IDS: "Sprites kept loaded for particles.",
    AssetType.TTGHOSTS: "T.T.'s Time Trial runs. Edit them in Edit → T.T. Ghosts.",
}

_WORDS = {"AI": "AI", "HUD": "HUD", "IDS": "IDs", "2D": "2D", "3D": "3D", "TTGHOSTS": "T.T. ghosts"}


def section_title(section: AssetType) -> str:
    """Readable section name, e.g. ``HUD_ELEMENT_IDS`` -> ``HUD element IDs``."""
    words = [_WORDS.get(word, word.lower()) for word in section.name.split("_")]
    title = " ".join(words)
    return title[:1].upper() + title[1:]


TIME_FRAMES = 60  # Race timers count 60 frames per second (get_timestamp_from_frames).
INITIALS_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ.?    "  # menu.c:1394


def format_time(frames: int) -> str:
    minutes, rest = divmod(frames, 60 * TIME_FRAMES)
    seconds, frame = divmod(rest, TIME_FRAMES)
    return f"{minutes}:{seconds:02d}.{frame * 100 // TIME_FRAMES:02d}"


def parse_time(text: str) -> int:
    """'M:SS.hh' (or seconds) to frames; hundredths round to the nearest frame."""
    value = text.strip()
    try:
        minutes, _, seconds = value.rpartition(":")
        total = (int(minutes) if minutes else 0) * 60 + float(seconds)
    except ValueError as error:
        raise ValueError(f"{text!r} is not a time like 1:23.45") from error
    if total < 0 or not math.isfinite(total):
        raise ValueError("Times cannot be negative")
    if minutes and not 0 <= float(seconds) < 60:
        raise ValueError(f"{text!r}: seconds must be below 60")
    return int(round(total * TIME_FRAMES))


def format_initials(value: int) -> str:
    return "".join(INITIALS_ALPHABET[(value >> shift) & 31] for shift in (10, 5, 0)).rstrip() or "(blank)"


def parse_initials(text: str) -> int:
    letters = text.upper()[:3].ljust(3)
    if len(text.strip()) > 3 or any(c not in INITIALS_ALPHABET for c in letters):
        raise ValueError("Initials are up to three of A-Z, '.' and '?'")
    codes = [INITIALS_ALPHABET.index(c) for c in letters]
    return codes[0] << 10 | codes[1] << 5 | codes[2]
