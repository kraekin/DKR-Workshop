"""Named choices for every value that refers to something else, so editors never ask for a bare ID. No Qt/GL.

Pictured assets (2D/3D textures, sprites) are chosen in the UI's asset picker;
everything with a name (game texts, objects, levels, MISC entries, particle
emitters, object models) gets a list built here from the current session.
Texture values use the game's encoding: bit 15 selects the 3D table
(textures_sprites.c:471).
"""
from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from src.core.rom import AssetType

if TYPE_CHECKING:
    from src.core.editing import EditSession

Choices = list[tuple[int, str]]

SPRITE, TEXTURE_2D, TEXTURE_3D = "sprite", "texture_2d", "texture_3d"
TEXTURES = (TEXTURE_2D, TEXTURE_3D)
KIND_NAMES = {SPRITE: "Sprites", TEXTURE_2D: "2D textures", TEXTURE_3D: "3D textures"}
TEXTURE_3D_BIT = 0x8000


def encode_texture(kind: str, ident: int) -> int:
    """A texture value as the game stores it (bit 15 = 3D table); sprites are plain IDs."""
    return ident | TEXTURE_3D_BIT if kind == TEXTURE_3D else ident


def decode_texture(value: int) -> tuple[str, int]:
    return (TEXTURE_3D, value & 0x7FFF) if value & TEXTURE_3D_BIT else (TEXTURE_2D, value)


def table_of(kind: str) -> AssetType:
    return {SPRITE: AssetType.SPRITES, TEXTURE_2D: AssetType.TEXTURES_2D, TEXTURE_3D: AssetType.TEXTURES_3D}[kind]


def describe_asset(kind: str, ident: int) -> str:
    return {SPRITE: "Sprite", TEXTURE_2D: "2D texture", TEXTURE_3D: "3D texture"}.get(kind, kind) + f" {ident}"


# Named lists ------------------------------------------------------------------------------------

def game_text_choices(session: EditSession, none: int | None = 255) -> Choices:
    """Text IDs 0-84 (the game adds the language offset itself), with their use and first English line."""
    from src.core import game_text
    table = session.rom.section(AssetType.GAME_TEXT_TABLE)
    out: Choices = [(none, f"{none}: None")] if none is not None else []
    for index in range(game_text.PER_LANGUAGE):
        raw = session.current_asset(AssetType.GAME_TEXT, index)
        first = game_text.first_line(raw, game_text.is_subtitle(table, index))
        use = game_text.USES.get(index)
        out.append((index, f"{index}: " + " · ".join(part for part in (use, f"“{first}”" if first else "") if part)))
    return out


def object_choices(session: EditSession, none: int | None = -1) -> Choices:
    """Level object IDs (translation table, section 35) named by their object header."""
    names = {d.header_id: d.name for d in session.database.definitions}
    table = session.asset_source.section(AssetType.LEVEL_OBJECT_TRANSLATION_TABLE)
    out: Choices = [(none, f"{none}: None")] if none is not None else []
    for ident in range(len(table) // 2):
        header = struct.unpack_from(">h", table, 2 * ident)[0]
        if 0 <= header < len(names) or header in names:
            out.append((ident, f"{ident}: {names.get(header, f'header {header}')}"))
    return out


def level_choices(session: EditSession, none: int | None = None) -> Choices:
    out: Choices = [(none, f"{none}: None")] if none is not None else []
    return out + [(level.index, f"{level.index}: {level.name}") for level in session._catalog.levels]


def misc_choices(entries: range | tuple[int, ...] | None = None, none: int | None = None) -> Choices:
    from src.core import misc_tables
    out: Choices = [(none, f"{none}: None")] if none is not None else []
    return out + [(i, f"{i}: {misc_tables.TITLES.get(i, 'MISC entry')}") for i in (entries if entries is not None else range(70))]


def colour_cycle_choices() -> Choices:
    from src.core.particles import COLOUR_CYCLES
    return misc_choices(tuple(sorted(COLOUR_CYCLES)), none=-1)


def _pair_users(session: EditSession) -> dict[tuple[str, int], list[str]]:
    names = {d.header_id: d.name for d in session.database.definitions}
    users: dict[tuple[str, int], list[str]] = {}
    for header in range(session.asset_source.count(AssetType.OBJECTS)):
        raw = session.current_asset(AssetType.OBJECTS, header)
        start = struct.unpack_from(">I", raw, 0x1C)[0]
        for i in range(raw[0x57]):
            base = start + 8 * i
            if base < 0x78 or base + 8 > len(raw):
                break
            pair = (raw[base + 2], raw[base + 3]) if raw[base:base + 2] == b"\xff\xff" else (raw[base], raw[base + 1])
            for key in (("behaviour", pair[0]), ("descriptor", pair[1])):
                name = names.get(header, str(header))
                if name not in users.setdefault(key, []):
                    users[key].append(name)
    return users


def particle_choices(session: EditSession, kind: str) -> Choices:
    """Emitters ("behaviour") or particles ("descriptor"), named by the objects that use them."""
    section = AssetType.PARTICLE_BEHAVIORS if kind == "behaviour" else AssetType.PARTICLES
    word = "Emitter" if kind == "behaviour" else "Particle"
    users = _pair_users(session)
    out: Choices = []
    for index in range(session.section_count(section)):
        names = users.get((kind, index), [])
        shown = ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
        out.append((index, f"{index}: {word}" + (f" · used by {shown}" if names else " · unused")))
    return out


def model_choices(session: EditSession) -> Choices:
    """Object models (section 29), named by the object headers that show them."""
    users: dict[int, list[str]] = {}
    for definition in session.database.definitions:
        if definition.model_type == 0:
            for model in definition.model_ids:
                users.setdefault(model, []).append(definition.name)
    out: Choices = []
    for index in range(session.asset_source.count(AssetType.OBJECT_MODELS)):
        names = users.get(index, [])
        out.append((index, f"{index}: " + (", ".join(names[:3]) if names else "Object model")))
    return out


def parameter_choices(session: EditSession, name: str, label: str, value: object) -> Choices:
    """Named values for object-entry parameters that refer to texts, objects or levels."""
    if not isinstance(value, int):
        return []
    if name in ("messageId", "textID") or label == "Message ID":
        # Stock maps store "none" as 255 (or -1 where the field is signed).
        return game_text_choices(session, none=-1 if value < 0 else 255)
    if name == "objectIdToSpawn":
        return object_choices(session, none=-1)
    if name == "destinationMapId":
        return level_choices(session)
    return []


def choice_value(text: str) -> str:
    """The number at the start of a "N: name" choice (or the text as typed)."""
    head = text.split(":", 1)[0].strip()
    try:
        int(head, 0)
    except ValueError:
        return text
    return head
