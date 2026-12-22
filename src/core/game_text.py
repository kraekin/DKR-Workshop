"""Game text (sections 6/7): textboxes and voice subtitles, as an editable script. No Qt/GL.

Sources: game_text.c:240-344 (each entry is DMA'd on demand into a 960-byte
buffer; the game writes an end byte after a textbox entry), game_text.c:405-567
(textbox commands), game_text.c:107-204 (subtitle records), the decomp's
buildGameText.cpp / gameText.hpp (layout, 8-byte padding).

Table 7: one word per entry, the offset with 0x80000000 set for subtitle
entries, then the total size, -1 and padding. 340 entries: English 0-84,
German 85-169, French 170-254, Japanese 255-339 (the game adds the language
offset to an ID of 0-84). The Japanese block uses two-byte codes the USA fonts
cannot draw and is kept as stored.
"""
from __future__ import annotations

import re
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.core.rom import AssetType
from src.core.section_writer import SectionSpec, register

if TYPE_CHECKING:
    from src.core.editing import EditSession

GAME_TEXT, GAME_TEXT_TABLE = AssetType.GAME_TEXT, AssetType.GAME_TEXT_TABLE
PER_LANGUAGE = 85
LANGUAGES = ("English", "German", "French", "Japanese")
LANGUAGE_CODES = ("EN", "DE", "FR", "JP")
EDITABLE_LANGUAGES = (0, 1, 2)
SUBTITLE_FLAG = 0x80000000
MAX_TEXTBOX = 952  # 960-byte buffer, the game writes one byte after the entry, 8-byte padding
MAX_SUBTITLE = 960
MAX_LINE = 255  # char[256] line buffers (font.c:924, 1221)
GAMEPLAY_FONTS = (0, 1)  # only FunFont and SmallFont are loaded during play (font.c:201)
FONT_NAMES = ("FunFont", "SmallFont", "BigFont", "SubtitleFont")
DEFAULT_BOX = (10, 15, 180, 125)  # game_text.c:413

# What the game shows each text in (language-relative IDs 0-84).
USES = {
    0: "Wrong route (challenges)", 4: "Trophy cabinet locked", 7: "Taj: tutorial", 9: "Taj: car challenge",
    10: "Taj: hovercraft challenge", 11: "Taj: plane challenge", 17: "Taj: challenge lost",
    18: "Taj: challenge won (car)", 19: "Taj: challenge won (hovercraft)", 20: "Taj: challenge won (plane)",
    21: "Taj: all challenges won", 33: "Door message", 34: "Door message", 35: "Door message", 36: "Door message",
    42: "Door: balloons needed", 44: "Door message", 49: "T.T. door", 60: "Battle rules: world 1",
    61: "Battle rules: world 2", 62: "Battle rules: world 3", 63: "Battle rules: world 4",
    82: "T.T.: beat my time", 83: "T.T.: time trial result", 84: "T.T.: all times beaten",
}

# Textbox commands: byte -> (script name, argument count) (game_text.c:489-563).
COMMANDS = {3: ("font", 1), 4: ("box", 4), 5: ("colour", 4), 6: ("align", 1), 7: ("indent", 1), 8: ("gap", 1),
            9: ("lineheight", 1), 10: ("timer", 1), 11: ("input", 1), 12: ("pause", 1)}
BY_NAME = {name: (code, count) for code, (name, count) in COMMANDS.items()}
BOX_RIGHT = 65  # the game adds 65 to the stored right edge

HELP_TEXTBOX = ("One line per text line. Commands in brackets: [font 0|1], [box left top right bottom], "
                "[colour r g b a], [align centre|left], [indent px], [gap px], [lineheight px], [timer seconds], "
                "[input on|off], [page]. ~ shows a number (e.g. balloons needed). Blank lines are ignored.")
HELP_SUBTITLE = ("Each subtitle is a settings line, then its text. [screen ...] starts a new screen, [line ...] adds a "
                 "second line to the same screen. Settings: colour r g b, opacity, font 0|1, centre|left|right, "
                 "time in seconds (e.g. 1.7s).")


def label(index: int) -> str:
    language, local = divmod(index, PER_LANGUAGE)
    lang = LANGUAGE_CODES[language] if language < len(LANGUAGE_CODES) else "?"
    use = USES.get(local)
    return f"{lang} {local}" + (f" · {use}" if use else "")


# Table ------------------------------------------------------------------------------------------

def _words(table: bytes) -> tuple[int, ...]:
    words = struct.unpack(f">{len(table) // 4}I", table)
    count = words.index(0xFFFFFFFF) - 1
    if count < 1:
        raise ValueError("Unexpected game text table")
    return words[:count + 1]


_SUBTITLES: set[int] = set()  # entry kinds of the last table read, for the export report


def split(table: bytes, data: bytes) -> tuple[bytes, ...]:
    words = _words(table)
    _SUBTITLES.update(i for i, w in enumerate(words[:-1]) if w & SUBTITLE_FLAG)
    offsets = [w & 0xFFFFFF for w in words]
    if offsets != sorted(offsets) or offsets[-1] > len(data):
        raise ValueError("Unexpected game text table")
    return tuple(data[offsets[i]:offsets[i + 1]] for i in range(len(words) - 1))


def join(table: bytes, data: bytes, updates: Mapping[int, bytes]) -> tuple[bytes, bytes]:
    words = _words(table)
    entries = list(split(table, data))
    for index, raw in updates.items():
        entries[index] = raw
    new_table = bytearray(table)
    cursor = 0
    for index, entry in enumerate(entries):
        struct.pack_into(">I", new_table, index * 4, (words[index] & 0xFF000000) | cursor)
        cursor += len(entry)
    if cursor > 0xFFFFFF:
        raise ValueError("Game text offsets are 24-bit")
    struct.pack_into(">I", new_table, len(entries) * 4, cursor)
    new_data = b"".join(entries) + data[words[-1] & 0xFFFFFF:]
    return bytes(new_table), new_data + bytes(-len(new_data) % 16)


def is_subtitle(table: bytes, index: int) -> bool:
    return bool(_words(table)[index] & SUBTITLE_FLAG)


# Text escaping ----------------------------------------------------------------------------------

def _show(raw: bytes) -> str:
    out = []
    for b in raw:
        if b == 0x5C:
            out.append("\\\\")
        elif 0x20 <= b <= 0x7E:
            out.append(chr(b))
        else:
            out.append(f"\\x{b:02X}")
    return "".join(out)


def _read(text: str) -> bytes:
    out, i = bytearray(), 0
    while i < len(text):
        c = text[i]
        if c == "\\" and text[i + 1:i + 2] == "\\":
            out.append(0x5C)
            i += 2
        elif c == "\\" and re.fullmatch(r"x[0-9A-Fa-f]{2}", text[i + 1:i + 4]):
            out.append(int(text[i + 2:i + 4], 16))
            i += 4
        elif c == "\\" and text[i + 1:i + 2] == "[":
            out.append(0x5B)
            i += 2
        else:
            if not 0x20 <= ord(c) <= 0x7E:
                raise ValueError(f"Use printable ASCII (no accents): {c!r}")
            out.append(ord(c))
            i += 1
    return bytes(out)


def _pad(raw: bytes) -> bytes:
    return raw + bytes(-len(raw) % 8)


# Textboxes --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Item:
    kind: str  # "text", "page" or a command name
    args: tuple[int, ...] = ()
    text: bytes = b""


def decode_textbox(raw: bytes) -> tuple[Item, ...]:
    items, pos = [], 0
    while pos < len(raw):
        b = raw[pos]
        if b == 0:
            pos += 1
        elif b == 1:
            items.append(Item("page"))
            pos += 1
        elif b == 2:
            break
        elif b in COMMANDS:
            name, count = COMMANDS[b]
            if pos + 1 + count > len(raw):
                raise ValueError("Textbox command runs past the entry")
            items.append(Item(name, tuple(raw[pos + 1:pos + 1 + count])))
            pos += 1 + count
        else:
            end = raw.find(b"\0", pos)
            end = len(raw) if end < 0 else end
            items.append(Item("text", text=raw[pos:end]))
            pos = end
    return tuple(items)


def encode_textbox(items: tuple[Item, ...], *, closed: bool = True) -> bytes:
    """Entry bytes. The game always draws a line after a page's commands (game_text.c:447), whatever comes next: the
    next page's mark, or what an older text left in the buffer. So a page that ends in no text gets an empty line.
    closed=False leaves those out, as the editor did before.
    """
    out = bytearray()
    drawn = False  # The last thing written was a line.
    for item in items:
        if closed and item.kind == "page" and not drawn:
            out.append(0)
        drawn = item.kind == "text"
        if item.kind == "text":
            if not item.text or item.text[0] < 13:
                raise ValueError("A text line cannot be empty or start with a control byte")
            out += item.text + b"\0"
        elif item.kind == "page":
            out.append(1)
        else:
            code, count = BY_NAME[item.kind]
            if len(item.args) != count or any(not 0 <= a <= 255 for a in item.args):
                raise ValueError(f"[{item.kind}] takes {count} value(s) of 0-255")
            out += bytes((code, *item.args))
    if closed and items and not drawn:
        out.append(0)
    return _pad(bytes(out))


def textbox_script(raw: bytes) -> str:
    lines = []
    for item in decode_textbox(raw):
        if item.kind == "text":
            shown = _show(item.text)
            lines.append("\\" + shown if shown.startswith("[") else shown)
        elif item.kind == "page":
            lines.append("[page]")
        elif item.kind == "box":
            left, top, right, bottom = item.args
            lines.append(f"[box {left} {top} {right + BOX_RIGHT} {bottom}]")
        elif item.kind == "align":
            lines.append("[align centre]" if item.args[0] == 0 else "[align left]" if item.args[0] == 1 else f"[align {item.args[0]}]")
        elif item.kind == "input":
            lines.append("[input off]" if item.args[0] == 0 else "[input on]" if item.args[0] == 1 else f"[input {item.args[0]}]")
        else:
            lines.append(f"[{item.kind} {' '.join(map(str, item.args))}]")
    return "\n".join(lines)


_COMMAND_LINE = re.compile(r"\[\s*([a-z]+)((?:\s+[a-z0-9]+)*)\s*\]")


def parse_textbox_script(script: str) -> tuple[Item, ...]:
    items = []
    for number, line in enumerate(script.split("\n"), 1):
        if not line.strip():
            continue
        match = _COMMAND_LINE.fullmatch(line.strip()) if line.lstrip().startswith("[") else None
        if line.lstrip().startswith("[") and match is None:
            raise ValueError(f"Line {number}: unknown command {line.strip()!r} (write \\[ for a bracket)")
        if match is None:
            items.append(Item("text", text=_read(line)))
            continue
        name, values = match.group(1), match.group(2).split()
        try:
            if name == "page" and not values:
                items.append(Item("page"))
                continue
            if name == "align" and values in (["centre"], ["center"], ["left"]):
                values = ["0" if values[0] != "left" else "1"]
            if name == "input" and values in (["on"], ["off"]):
                values = ["1" if values[0] == "on" else "0"]
            if name not in BY_NAME:
                raise ValueError("unknown command")
            args = [int(v) for v in values]
            if name == "box" and len(args) == 4:
                args[2] -= BOX_RIGHT
                if not 0 <= args[2] <= 255:
                    raise ValueError(f"the right edge must be {BOX_RIGHT}-{BOX_RIGHT + 255}")
            if len(args) != BY_NAME[name][1] or any(not 0 <= a <= 255 for a in args):
                raise ValueError(f"takes {BY_NAME[name][1]} value(s) of 0-255")
        except ValueError as error:
            raise ValueError(f"Line {number}: [{name}] {error}") from None
        items.append(Item(name, tuple(args)))
    return tuple(items)


# Subtitles ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Subtitle:
    join: str  # "screen" (0x0C, or the first), "line" (0x0A) or "next" (header follows directly)
    header: bytes  # 8 bytes: id, r, g, b, opacity, font, align, tenths of a second
    text: bytes


ALIGN = {4: "centre", 1: "right", 0: "left"}
ALIGN_BY_NAME = {"centre": 4, "center": 4, "right": 1, "left": 0}


def decode_subtitles(raw: bytes) -> tuple[Subtitle, ...]:
    records, pos, join_kind = [], 0, "screen"
    while pos < len(raw) and raw[pos] != 0:
        if pos + 8 > len(raw):
            raise ValueError("Subtitle header runs past the entry")
        header, pos = raw[pos:pos + 8], pos + 8
        end = raw.find(b"\0", pos)
        if end < 0:
            raise ValueError("Subtitle text has no terminator")
        records.append(Subtitle(join_kind, header, raw[pos:end]))
        pos = end + 1
        if pos < len(raw) and raw[pos] in (0x0A, 0x0C):
            join_kind = "line" if raw[pos] == 0x0A else "screen"
            pos += 1
        else:
            join_kind = "next"
    return tuple(records)


def encode_subtitles(records: tuple[Subtitle, ...]) -> bytes:
    out = bytearray()
    for n, record in enumerate(records):
        if n:
            if record.join == "line":
                out.append(0x0A)
            elif record.join == "screen":
                out.append(0x0C)
        if len(record.header) != 8 or record.header[0] == 0:
            raise ValueError("Subtitle headers are 8 bytes and start with a non-zero byte")
        if not record.text:
            raise ValueError("Subtitle lines cannot be empty")
        out += record.header + record.text + b"\0"
    out.append(0)
    return _pad(bytes(out))


def subtitle_script(raw: bytes) -> str:
    lines = []
    for record in decode_subtitles(raw):
        ident, r, g, b, opacity, font, align, tenths = record.header
        words = [record.join, f"colour {r} {g} {b}", f"opacity {opacity}", f"font {font}",
                 ALIGN[align] if align in ALIGN else f"align {align}", f"{tenths / 10:g}s"]
        if ident != 1:
            words.append(f"id {ident}")
        lines.append(f"[{' '.join(words)}]")
        shown = _show(record.text)
        lines.append("\\" + shown if shown.startswith("[") else shown)
    return "\n".join(lines)


def parse_subtitle_script(script: str) -> tuple[Subtitle, ...]:
    records: list[Subtitle] = []
    header: tuple[str, bytes] | None = None
    for number, line in enumerate(script.split("\n"), 1):
        if not line.strip():
            continue
        if line.lstrip().startswith("["):
            if header is not None:
                raise ValueError(f"Line {number}: the previous subtitle has no text")
            body = line.strip()
            if not body.endswith("]"):
                raise ValueError(f"Line {number}: missing ]")
            words = body[1:-1].split()
            if not words or words[0] not in ("screen", "line", "next"):
                raise ValueError(f"Line {number}: start with [screen ...] or [line ...]")
            values = {"colour": [255, 255, 255], "opacity": [255], "font": [1], "align": [4], "time": [20], "id": [1]}
            i = 1
            try:
                while i < len(words):
                    key = words[i]
                    if key in ALIGN_BY_NAME:
                        values["align"] = [ALIGN_BY_NAME[key]]
                        i += 1
                    elif re.fullmatch(r"\d+(\.\d+)?s", key):
                        values["time"] = [round(float(key[:-1]) * 10)]
                        i += 1
                    elif key == "colour":
                        values[key] = [int(v) for v in words[i + 1:i + 4]]
                        i += 4
                    elif key == "align":
                        value = words[i + 1]
                        values[key] = [ALIGN_BY_NAME[value] if value in ALIGN_BY_NAME else int(value)]
                        i += 2
                    elif key == "time":
                        values[key] = [round(float(words[i + 1]) * 10)]
                        i += 2
                    elif key in values:
                        values[key] = [int(words[i + 1])]
                        i += 2
                    else:
                        raise ValueError(f"unknown setting {key!r}")
                flat = [values["id"][0], *values["colour"], values["opacity"][0], values["font"][0],
                        values["align"][0], values["time"][0]]
                if len(values["colour"]) != 3 or any(not 0 <= v <= 255 for v in flat):
                    raise ValueError("values are 0-255 (time 0.1-25.5 s)")
            except (IndexError, KeyError, ValueError) as error:
                raise ValueError(f"Line {number}: {error}") from None
            header = words[0], bytes(flat)
        else:
            if header is None:
                raise ValueError(f"Line {number}: text needs a [screen ...] or [line ...] line above it")
            records.append(Subtitle(header[0] if records else "screen", header[1], _read(line)))
            header = None
    if header is not None:
        raise ValueError("The last subtitle has no text")
    return tuple(records)


# Script <-> entry ---------------------------------------------------------------------------------

def script(raw: bytes, subtitle: bool) -> str:
    return subtitle_script(raw) if subtitle else textbox_script(raw)


def from_script(original: bytes, text: str, subtitle: bool) -> bytes:
    """Entry bytes for an edited script; an unchanged script keeps the stored bytes exactly."""
    if text.strip() == script(original, subtitle).strip():
        return original
    return encode_subtitles(parse_subtitle_script(text)) if subtitle else encode_textbox(parse_textbox_script(text))


def text_lines(raw: bytes, subtitle: bool) -> tuple[bytes, ...]:
    if subtitle:
        return tuple(r.text for r in decode_subtitles(raw))
    return tuple(i.text for i in decode_textbox(raw) if i.kind == "text")


def first_line(raw: bytes, subtitle: bool) -> str:
    try:
        lines = text_lines(raw, subtitle)
    except ValueError:
        return ""
    return lines[0].decode("latin-1") if lines else ""


# Checks -------------------------------------------------------------------------------------------

def _line_problems(text: bytes) -> list[str]:
    problems = []
    if any(not 0x20 <= b <= 0x7E for b in text):
        problems.append(f"{_show(text)!r}: only printable ASCII can be drawn")
    if len(text) + 2 * text.count(b"~") > MAX_LINE:
        problems.append(f"{_show(text)[:20]!r}…: longer than {MAX_LINE} bytes")
    return problems


def validate(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
    if raw == original:
        return
    if index // PER_LANGUAGE not in EDITABLE_LANGUAGES:
        raise ValueError("The Japanese text uses codes the USA fonts cannot draw; it stays as stored")
    subtitle = is_subtitle(session.rom.section(GAME_TEXT_TABLE), index)
    problems: list[str] = []
    if len(raw) % 8:
        problems.append("Entries are padded to 8 bytes")
    try:
        if subtitle:
            records = decode_subtitles(raw)
            if encode_subtitles(records) != raw:
                problems.append("Subtitle entries are rebuilt by the editor")
            if len(raw) > MAX_SUBTITLE:
                problems.append(f"{len(raw)} B; subtitles are loaded into {MAX_SUBTITLE} B")
            if not records and decode_subtitles(original):
                problems.append("A subtitle entry needs at least one line (the game would show stale text)")
            run = 0
            for record in records:
                run = run + 1 if record.join == "line" else 1
                if run > 2:
                    problems.append("At most two lines share a screen")
                if record.header[5] not in GAMEPLAY_FONTS:
                    problems.append(f"Font {record.header[5]} is not loaded during play; use 0 or 1")
                if record.header[7] == 0:
                    problems.append("A subtitle needs a time of at least 0.1 s")
                problems += _line_problems(record.text)
        else:
            items = decode_textbox(raw)
            if raw not in (encode_textbox(items), encode_textbox(items, closed=False)):  # The latter: older projects.
                problems.append("Textbox entries are rebuilt by the editor")
            if len(raw) > MAX_TEXTBOX:
                problems.append(f"{len(raw)} B; textboxes hold at most {MAX_TEXTBOX} B")
            if not any(i.kind == "text" for i in items) and any(i.kind == "text" for i in decode_textbox(original)):
                problems.append("A textbox needs at least one line of text")
            # The game reads the commands of the pages up to the shown one, so a [timer] further on can't close it.
            timer, takes_input = False, True
            for item in (*items, Item("page")):
                if item.kind == "timer":
                    timer = timer or item.args[0] > 0
                elif item.kind == "input":
                    takes_input = item.args[0] != 0
                elif item.kind == "page" and not takes_input and not timer:
                    problems.append("[input off] needs a [timer] on the same page or an earlier one, or the box never closes")
            for item in items:
                if item.kind == "font" and item.args[0] not in GAMEPLAY_FONTS:
                    problems.append(f"Font {item.args[0]} is not loaded during play; use 0 or 1")
                elif item.kind == "timer" and item.args[0] > 127:
                    problems.append("Timers are 0-127 seconds")
                elif item.kind == "box" and (item.args[0] >= item.args[2] + BOX_RIGHT or item.args[1] >= item.args[3]):
                    problems.append("The box's right/bottom edges must be past its left/top edges")
                elif item.kind == "text":
                    problems += _line_problems(item.text)
    except ValueError as error:
        problems.append(str(error))
    if problems:
        raise ValueError("; ".join(dict.fromkeys(problems[:5])))


def warnings(session: EditSession, index: int, raw: bytes) -> tuple[str, ...]:
    """Lines that may not show fully: missing glyphs, or wider than the box."""
    from src.core.fonts import parse_fonts
    fonts = parse_fonts(session.asset_source.section(AssetType.FONTS))
    subtitle = is_subtitle(session.rom.section(GAME_TEXT_TABLE), index)
    found = []
    try:
        if subtitle:
            lines = [(fonts[min(r.header[5], 3)], r.text, 256) for r in decode_subtitles(raw)]
        else:
            font, box, lines = fonts[0], DEFAULT_BOX, []
            items = decode_textbox(raw)
            if raw != encode_textbox(items) and raw != session.original_asset(GAME_TEXT, index):
                found.append("A page without text at its end may show leftover text; change this entry and apply it again")
            for item in items:
                if item.kind == "font":
                    font = fonts[min(item.args[0], 3)]
                elif item.kind == "box":
                    box = (item.args[0], item.args[1], item.args[2] + BOX_RIGHT, item.args[3])
                elif item.kind == "text":
                    lines.append((font, item.text, box[2] - box[0]))
    except ValueError:
        return ()
    for font, text, room in lines:
        shown = text.decode("latin-1").replace("~", "00")
        missing = "".join(dict.fromkeys(c for c in shown if not font.has(c)))
        if missing:
            found.append(f"{font.name} has no {missing!r} in {shown!r}")
        if font.width(shown) > room:
            found.append(f"{shown!r} is {font.width(shown)} px, wider than its {room} px box")
    return tuple(found)


def describe(index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
    lines = [label(index)]
    try:
        before, after = text_lines(original, index in _SUBTITLES), text_lines(raw, index in _SUBTITLES)
    except ValueError:
        return (label(index), f"{len(original)} → {len(raw)} B")
    for old in before:
        if old not in after:
            lines.append(f"- {old.decode('latin-1')}")
    for new in after:
        if new not in before:
            lines.append(f"+ {new.decode('latin-1')}")
    if len(lines) == 1:
        lines.append("Settings changed (box, font, colour, timing or layout); the text is the same")
    return tuple(lines)


SPEC = SectionSpec(GAME_TEXT, "blocks", "Game text", "game_text.c:300 set_current_text", validate=validate,
                   describe=describe, table=GAME_TEXT_TABLE, split=split, join=join)


def register_game_text() -> None:
    register(SPEC)
