"""Menu text (sections 8/9): every menu string in English, French, German and Japanese. No Qt/GL.

Sources: menu.c:1942-2117 (load_menu_text DMAs one language block into the
5120-byte gMenuText buffer from menu.c:2475 and turns its offsets into
pointers in place), menu.c:3725 (the USA menu switches English/French; German
and Japanese are reachable only through save bits), the decomp's
buildMenuText.cpp (block layout) and dkr_assets_tool_extract.json (string names).

Table 9: [strings per language (192), English, French, German, Japanese block
offsets, total size, -1, 0]. Each block: 192 big-endian offsets from the block
start (0xFFFFFFFF = no string), then the strings with NUL terminators, padded
to 8 bytes. The Japanese block uses two-byte codes the USA fonts cannot draw
and is kept as stored.
"""
from __future__ import annotations

import struct
from collections.abc import Mapping
from typing import TYPE_CHECKING

from src.core.rom import AssetType
from src.core.section_writer import SectionSpec, register

if TYPE_CHECKING:
    from src.core.editing import EditSession

MENU_TEXT, MENU_TEXT_TABLE = AssetType.MENU_TEXT, AssetType.MENU_TEXT_TABLE
STRINGS = 192
LANGUAGES = ("English", "French", "German", "Japanese")
EDITABLE = (0, 1, 2)
BUFFER = 5120  # gMenuText (menu.c:2475); blocks are DMA'd with no size check
MAX_LINE = 255  # render_dialogue_text's char[256] (font.c:924)
NONE = 0xFFFFFFFF
MUSIC_TEST = 7  # menu.c:3853 overwrites the first digit and the byte after it
NAMES = (
    'STEREO', 'MONO', 'HEADPHONES', 'SFXVOLUME', 'MUSICVOLUME', 'RETURN', 'AUDIOOPTIONS', 'MUSICTEST',
    'ENTERINITIALS', 'BESTTIME', 'BESTLAP', 'SILVERCOIN', 'GOLDCOIN', 'CHALLENGE', 'ENTERCODE', 'CLEARALLCODES',
    'CODELIST', 'MAGICCODES', 'BADCODE', 'ALLCODESDELETED', 'MAGICCODESLIST', 'ON', 'OFF', 'TRYAGAIN',
    'SELECTTRACK', 'RETURNTOLOBBY', 'SELECTCHARACTER', 'SAVEGHOST', 'QUIT', 'LAPTIMES', 'OVERALLTIME',
    'RACEORDER', 'RECORDTIMES', 'RANKINGS', 'LANGUAGE', 'CONTPAK', 'OPTIONS', 'CHANGEVEHICLE', 'HELP',
    'CHALLENGES', 'VEHICLESELECT', 'CAR', 'HOVERCRAFT', 'PLANE', 'MAINMENU', 'CHALLENGESELECT', 'CARCHALLENGE',
    'HOVERCHALLENGE', 'PLANECHALLENGE', 'LOSETOTAJ_0', 'LOSETOTAJ_1', 'EXIT', 'TTINTRO_0', 'TTINTRO_1',
    'TTINTRO_2', 'TTINTRO_3', 'TTINTRO_4', 'TTINTRO_5', 'TTINTRO_6', 'TTINTRO_7', 'TTINTRO_8', 'TTINTRO_9',
    'TTINTRO_10', 'TTINTRO_11', 'PAKERROR', 'TIMETRIALON', 'TIMETRIALOFF', 'NOCONTPAK', 'CONTPAKFULL',
    'BADCONTPAK', 'TROPHYRACE', 'STATUS', 'GAMEA', 'GAMEB', 'GAMEC', 'NEW', 'GAMESELECT', 'GAMETOCOPY',
    'GAMETOCOPYTO', 'GAMETOERASE', 'COPY', 'ERASE', 'GHOSTDATA', 'NOGHOSTSSAVED', 'ERASEGHOST', 'CANCEL',
    'CONTPAK1', 'CONTPAK2', 'CONTPAK3', 'CONTPAK4', 'CONTPAKX', 'CONTPAKNOTPRESENT', 'CONTPAKTRYAGAIN',
    'CONTPAKHASCORRUPTDATA_0', 'CONTPAKHASCORRUPTDATA_1', 'CONTPAKISDAMAGED_0', 'CONTPAKISDAMAGED_1',
    'CONTPAKISFULL', 'CONTINUE', 'CONTPAKDIFFERENT_0', 'CONTPAKDIFFERENT_1', 'CONTPAKRETRY',
    'CANNOTSTOREANYMOREGHOSTS_0', 'CANNOTSTOREANYMOREGHOSTS_1', 'ADVTWOLOADERROR_0', 'ADVTWOLOADERROR_1',
    'ADVTWOLOADERROR_2', 'ADVTWOLOADERROR_3', 'ADVTWOLOADERROR_4', 'ADVTWOLOADERROR_5', 'PAKNOTES',
    'DELETENOTEX', 'DELETE', 'CANCELDELETE', 'FREEPAGESX', 'NOTE', 'FILENAME', 'PAGES', 'MORE', 'GAMEPAK',
    'TIMES', 'GHOSTS', 'EMPTYSLOT', 'VIEWGHOSTS', 'PLEASEWAIT', 'GAMEERROR', 'RESTARTRACE', 'RESTARTCHALLENGE',
    'ABANDONCHALLENGE', 'QUITTROPHYRACE', 'QUITTROPHYRACETITLE', 'QUITGAME', 'QUITGAMETITLE', 'PAUSEOPTIONS',
    'OK', 'PLAYERSELECT', 'NUMBEROFRACERS', 'START', 'ROUNDONE', 'ROUNDTWO', 'ROUNDTHREE', 'ROUNDFOUR',
    'ADVENTURE', 'ADVENTURETWO', 'TRACKS', 'TROPHYCEREMONY', 'ADVENTURE2', 'ADVENTURETWO2',
    'CLEARALLCODESTITLE', 'CLEARALLCODESCONFIRM', 'CLEARALLCODESCANCEL', 'CONTROLLERNOTCONNECTED', 'CAUTION',
    'RUMBLEPAKDETECTED_0', 'RUMBLEPAKDETECTED_1', 'RUMBLEPAKDETECTED_2', 'INSERTDEVICE_0', 'INSERTDEVICE_1',
    'INSERTDEVICE_2', 'INSERTDEVICE_3', 'INSERTDEVICE_4',
)


def label(string: int) -> str:
    return f"{string} {NAMES[string]}" if string < len(NAMES) else str(string)


def split(table: bytes, data: bytes) -> tuple[bytes, ...]:
    words = struct.unpack_from(">6I", table, 0)
    offsets = words[1:6]
    if words[0] != STRINGS or list(offsets) != sorted(offsets) or offsets[-1] > len(data):
        raise ValueError("Unexpected menu text table")
    return tuple(data[offsets[i]:offsets[i + 1]] for i in range(4))


def join(table: bytes, data: bytes, updates: Mapping[int, bytes]) -> tuple[bytes, bytes]:
    blocks = list(split(table, data))
    total = struct.unpack_from(">I", table, 20)[0]
    for index, raw in updates.items():
        blocks[index] = raw
    offsets = [0]
    for block in blocks:
        offsets.append(offsets[-1] + len(block))
    new_table = bytearray(table)
    struct.pack_into(">5I", new_table, 4, *offsets)
    new_data = b"".join(blocks) + data[total:]
    return bytes(new_table), new_data + bytes(-len(new_data) % 16)


def parse_block(raw: bytes) -> tuple[bytes | None, ...]:
    """Each string's bytes without its terminator (None where there is no string)."""
    if len(raw) < STRINGS * 4:
        raise ValueError("Menu text block is shorter than its offset list")
    strings: list[bytes | None] = []
    for offset in struct.unpack_from(f">{STRINGS}I", raw, 0):
        if offset == NONE:
            strings.append(None)
            continue
        end = raw.find(b"\0", offset)
        if offset < STRINGS * 4 or end < 0:
            raise ValueError("Menu text offset outside its block")
        strings.append(raw[offset:end])
    return tuple(strings)


def build_block(strings: tuple[bytes | None, ...]) -> bytes:
    if len(strings) != STRINGS:
        raise ValueError(f"A language has {STRINGS} strings")
    offsets, body, cursor = [], bytearray(), STRINGS * 4
    for string in strings:
        if string is None:
            offsets.append(NONE)
            continue
        offsets.append(cursor + len(body))
        body += string + b"\0"
    raw = struct.pack(f">{STRINGS}I", *offsets) + bytes(body)
    return raw + bytes(-len(raw) % 8)


def text_of(string: bytes | None) -> str:
    return "" if string is None else string.decode("latin-1")


def encode(text: str) -> bytes:
    bad = sorted({c for c in text if not 0x20 <= ord(c) <= 0x7E})
    if bad:
        raise ValueError("Use printable ASCII (no accents or control codes): " + " ".join(repr(c) for c in bad))
    return text.encode("ascii")


def with_string(block: bytes, string: int, text: str) -> bytes:
    strings = list(parse_block(block))
    if strings[string] is None:
        raise ValueError(f"{label(string)} has no string in this language; the game relies on that")
    strings[string] = encode(text)
    return build_block(tuple(strings))


def validate(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
    if index not in EDITABLE:
        if raw != original:
            raise ValueError("The Japanese menu text uses codes the USA fonts cannot draw; it stays as stored")
        return
    if raw == original:
        return
    try:
        strings, before = parse_block(raw), parse_block(original)
    except ValueError as error:
        raise ValueError(f"{LANGUAGES[index]}: {error}") from error
    problems: list[str] = []
    if build_block(strings) != raw:
        problems.append("Menu text blocks are rebuilt by the editor (offsets, terminators, padding)")
    if len(raw) > BUFFER:
        problems.append(f"{LANGUAGES[index]} text is {len(raw):,} B; the game loads it into {BUFFER:,} B")
    for n, (new, old) in enumerate(zip(strings, before)):
        if (new is None) != (old is None):
            problems.append(f"{label(n)}: strings cannot be added or removed (the game uses the gaps as list ends)")
        elif new is not None and new != old:
            try:
                encode(new.decode("latin-1"))
            except ValueError as error:
                problems.append(f"{label(n)}: {error}")
            if not new:
                problems.append(f"{label(n)}: empty; use a space for a blank line")
            if len(new) + 2 * new.count(b"~") > MAX_LINE:
                problems.append(f"{label(n)}: longer than {MAX_LINE} bytes")
            if n == MUSIC_TEST:
                digit = next((i for i, b in enumerate(new) if 0x30 <= b <= 0x39), None)
                if digit is None or digit + 1 >= len(new):
                    problems.append(f"{label(n)}: needs a digit followed by another character (the track number goes there)")
    if problems:
        raise ValueError("; ".join(problems[:5]))


def warnings(session: EditSession, raw: bytes, original: bytes) -> tuple[str, ...]:
    """Strings that may not draw fully: missing FunFont glyphs or wider than the screen."""
    from src.core.fonts import parse_fonts
    fun = parse_fonts(session.asset_source.section(AssetType.FONTS))[0]
    found = []
    for n, (new, old) in enumerate(zip(parse_block(raw), parse_block(original))):
        if new is None or new == old:
            continue
        text = text_of(new)
        missing = "".join(dict.fromkeys(c for c in text if not fun.has(c) and c != "~"))
        if missing:
            found.append(f"{label(n)}: FunFont has no {missing!r} (menu items use FunFont; SmallFont has every character)")
        if fun.width(text) > 320:
            found.append(f"{label(n)}: {fun.width(text)} px in FunFont, wider than the 320 px screen")
    return tuple(found)


def describe(index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
    lines = [f"{LANGUAGES[index]} menu text: {len(original):,} → {len(raw):,} B (loaded into {BUFFER:,} B)"]
    for n, (new, old) in enumerate(zip(parse_block(raw), parse_block(original))):
        if new != old:
            lines.append(f"{label(n)}: {text_of(old)!r} → {text_of(new)!r}")
    return tuple(lines)


SPEC = SectionSpec(MENU_TEXT, "blocks", "Menu text", "menu.c:1942 load_menu_text", validate=validate,
                   describe=describe, table=MENU_TEXT_TABLE, split=split, join=join)


def register_menu_text() -> None:
    register(SPEC)
