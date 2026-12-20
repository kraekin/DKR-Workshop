"""Font metrics (section 44): line spacing, advances and every glyph's place on its texture. No Qt/GL.

Sources: font.h:45-57 (FontData), font.c:139-205 (load_fonts: the whole
section is loaded in place; word 0 is the font count), font.c:219-230
(texture IDs load until the first -1), font.c:442-500 (drawing: glyph =
texture slot, advance, x/y offset, u, v, width, height), font.c:719-758
(get_text_width). Glyph art is ordinary 2D textures (section 4).

Bytes the game overwrites at load (0x28 reference count, 0x80-0xFF texture
pointers) and the unused name/padding stay as stored.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.core.data_schema import Field, Schema, register_schema
from src.core.rom import AssetType
from src.core.section_writer import SectionSpec, register

if TYPE_CHECKING:
    from src.core.editing import EditSession

FONTS = AssetType.FONTS
RECORD = 0x400
FONT_NAMES = ("FunFont", "SmallFont", "BigFont", "SubtitleFont")
FONT_USES = ("Menu items, dialogue and banners", "Small lists (ghost and save screens)",
             "Menu titles (letters, '.' and '?' only)", "Japanese subtitles (unused by the USA game)")
GLYPHS = 96  # characters 0x20-0x7F
NO_GLYPH = 0xFF
TEXTURE_SLOTS = 32
_HEADER = (("fixed", "Fixed advance", 0x20, "0 = each glyph's own advance"),
           ("line", "Line height", 0x22, "Distance a new line moves down"),
           ("space", "Space width", 0x24, "Advance for spaces and other non-glyph bytes"),
           ("tab", "Tab stop", 0x26, "Tabs move to the next multiple of this"))


def _char(code: int) -> str:
    return "space" if code == 0x20 else "DEL" if code == 0x7F else repr(chr(code))


def _row_label(record: int) -> str:
    font, glyph = divmod(record, GLYPHS)
    return f"{FONT_NAMES[font] if font < len(FONT_NAMES) else font} {_char(0x20 + glyph)}"


def _bases(raw: bytes) -> tuple[int, ...]:
    count = min(struct.unpack_from(">I", raw, 0)[0], len(FONT_NAMES), (len(raw) - 4) // RECORD)
    return tuple(4 + font * RECORD + 0x100 + glyph * 8 for font in range(count) for glyph in range(GLYPHS))


SCHEMA = Schema(FONTS, 0, "Fonts", 8, (
    Field("slot", "Texture slot", 0, "u8", reference="font_texture", note="Which of the font's textures holds this glyph (255 = no glyph: "
          "the character is skipped and takes no space)."),
    Field("advance", "Advance", 1, "u8", unit="px", note="How far the next character starts (unless the font has a fixed advance)."),
    Field("x", "X offset", 2, "u8", unit="px"),
    Field("y", "Y offset", 3, "u8", unit="px"),
    Field("u", "Texture X", 4, "u8", unit="px", note="Left edge of the glyph on its texture."),
    Field("v", "Texture Y", 5, "u8", unit="px", note="Top edge of the glyph on its texture."),
    Field("width", "Width", 6, "u8", unit="px"),
    Field("height", "Height", 7, "u8", unit="px"),
), header=tuple(Field(f"{key}_{font}", f"{FONT_NAMES[font]}: {label}", 4 + font * RECORD + offset, "s16",
                      minimum=0, maximum=255, unit="px", note=note)
                for font in range(len(FONT_NAMES)) for key, label, offset, note in _HEADER),
    start=4, bases=_bases, labels=_row_label, source="font.h:45 FontData, font.c:139-500",
    notes=("Glyph placement for the four fonts. The glyph pictures are 2D textures (FunFont 89-94, SmallFont 0-2, "
           "BigFont 162-189), edited in the image browser.",))


@dataclass(frozen=True)
class Font:
    name: str
    fixed: int
    line: int
    space: int
    tab: int
    textures: tuple[int, ...]
    glyphs: tuple[tuple[int, ...], ...]  # (slot, advance, x, y, u, v, width, height) per character 0x20-0x7F

    def has(self, char: str) -> bool:
        code = ord(char)
        return char == " " or (0x20 < code < 0x80 and self.glyphs[code - 0x20][0] != NO_GLYPH)

    def width(self, text: str, kerning: bool = False) -> int:
        """Pixel width as get_text_width measures it (font.c:719)."""
        total = 0
        for char in text:
            code = ord(char)
            if code <= 0x20 or code >= 0x80:
                if char == "\t":
                    total = (total // self.tab + 1) * self.tab if self.tab else total
                elif char != "\n":
                    total += self.space - kerning
                continue
            glyph = self.glyphs[code - 0x20]
            if glyph[0] != NO_GLYPH:
                total += (self.fixed or glyph[1]) - kerning
        return total

    def line_widths(self, text: str) -> tuple[int, ...]:
        return tuple(self.width(line) for line in text.split("\n"))


def parse_fonts(raw: bytes) -> tuple[Font, ...]:
    if len(raw) < 4:
        raise ValueError("Truncated font section")
    count = struct.unpack_from(">I", raw, 0)[0]
    if not 3 <= count <= 16 or 4 + count * RECORD > len(raw):
        raise ValueError("Invalid font count")
    fonts = []
    for font in range(count):
        start = 4 + font * RECORD
        fixed, line, space, tab = struct.unpack_from(">4h", raw, start + 0x20)
        ids = struct.unpack_from(f">{TEXTURE_SLOTS}h", raw, start + 0x40)
        textures = tuple(ids[:ids.index(-1)] if -1 in ids else ids)
        glyphs = tuple(tuple(raw[start + 0x100 + g * 8:start + 0x108 + g * 8]) for g in range(GLYPHS))
        fonts.append(Font(raw[start:start + 32].split(b"\0", 1)[0].decode("ascii", "replace"),
                          fixed, line, space, tab, textures, glyphs))
    return tuple(fonts)


def validate(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
    if len(raw) != len(original):
        raise ValueError("The font section keeps its size")
    problems = list(SCHEMA.problems(raw, original))
    if raw[:4] != original[:4]:
        problems.append("The font count is fixed")
    fonts, before = parse_fonts(raw), parse_fonts(original)
    for n in range(len(fonts)):
        start = 4 + n * RECORD
        for lo, hi in ((0, 0x20), (0x28, 0x100)):
            if raw[start + lo:start + hi] != original[start + lo:start + hi]:
                problems.append(f"{fonts[n].name}: only metrics and glyphs can change")
        font = fonts[n]
        sizes: dict[int, tuple[int, int]] = {}
        for g, glyph in enumerate(font.glyphs):
            if glyph == before[n].glyphs[g] or glyph[0] == NO_GLYPH:
                continue
            name = f"{font.name} {_char(0x20 + g)}"
            if glyph[0] >= len(font.textures):
                problems.append(f"{name}: texture slot {glyph[0]} is beyond the font's {len(font.textures)} textures")
                continue
            if glyph[0] not in sizes:
                sizes[glyph[0]] = texture_size(session, font.textures[glyph[0]])
            width, height = sizes[glyph[0]]
            if glyph[4] + glyph[6] > width or glyph[5] + glyph[7] > height:
                problems.append(f"{name}: the glyph runs off its {width}×{height} texture")
    if problems:
        raise ValueError("; ".join(problems[:5]))


def texture_size(session: EditSession, texture: int) -> tuple[int, int]:
    from src.core.textures import load_texture
    header = load_texture(session.asset_source, texture, asset_type=AssetType.TEXTURES_2D).frames[0].header
    return header.width, header.height


def describe(index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
    lines = []
    for item in SCHEMA.header:
        if item.read(raw) != item.read(original):
            lines.append(f"{item.label}: {item.text(original)} → {item.text(raw)}")
    for record, base in enumerate(_bases(raw)):
        if raw[base:base + 8] != original[base:base + 8]:
            changed = [f"{f.label} {f.read(original, base)} → {f.read(raw, base)}" for f in SCHEMA.fields
                       if f.read(raw, base) != f.read(original, base)]
            lines.append(f"{_row_label(record)}: " + ", ".join(changed))
    return tuple(lines)


SPEC = SectionSpec(FONTS, "record", "Fonts", "font.c:139 load_fonts", validate=validate, describe=describe)


def register_fonts() -> None:
    register_schema(SCHEMA)
    register(SPEC)
