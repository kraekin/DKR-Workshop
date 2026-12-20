# Phase 8 of 15: menu text, game text, fonts (2026-12-20)

Phase 8 makes every menu string, every textbox and voice subtitle, and the
font metrics editable in the Game Data window. Text is checked against the
code that loads and draws it, and a preview draws it with the game's own font
glyphs.

## Block sections (`section_writer.py`)

A new writer kind, `blocks`, covers sections with their own table format:
`split(table, data)` cuts out the stored entries and `join(table, data,
updates)` rebuilds both sections. Entries may change size; none can be added.
The session, projects (as v16 `section_edits`), the export report and the
window treat these entries like any other.

## Menu text (sections 8/9), `src/core/menu_text.py`

- 192 strings per language: English, French, German and Japanese blocks
  (menu.c:1942 `load_menu_text`). Names come from the decomp tool's ID list;
  IDs from 161 on have stale names there, so they show their number only.
- Checks:
  - A language block must fit the 5,120-byte `gMenuText` buffer (the game
    loads it with no size check).
  - Strings that are missing on purpose stay missing (the game uses the gaps
    as list ends, menu.c:2086, 14501), and no string can be removed.
  - Printable ASCII only, not empty (a space is the stock blank line), at most
    255 bytes.
  - 7 MUSICTEST needs a digit followed by another character (menu.c:3853
    writes the track number there).
  - Japanese stays as stored: the USA fonts cannot draw its two-byte codes.
- Warnings: characters FunFont has no glyph for, and strings wider than the
  screen in FunFont.
- Only English and French can be chosen in the USA game; German is reachable
  through save data.

## Game text (sections 6/7), `src/core/game_text.py`

The table holds each entry's offset with 0x80000000 set for voice subtitles,
then the total, -1 and padding. There is no obfuscation: the earlier review's
"XOR" only strips that flag. 340 entries: English 0-84, German 85-169, French
170-254, Japanese 255-339.

Each entry is edited as a script:
- **Textbox:** one line per text line plus `[font]`, `[box left top right
  bottom]`, `[colour]`, `[align centre|left]`, `[indent]`, `[gap]`,
  `[lineheight]`, `[timer]`, `[input on|off]`, `[pause]` and `[page]`
  (game_text.c:489-563). `[box]` shows the real right edge (the game adds 65).
- **Subtitle:** `[screen …]` or `[line …]` (second line on the same screen)
  with colour, opacity, font, alignment and time, then the text
  (game_text.c:107-204).

An unchanged script keeps the stored bytes exactly; every stock entry reads
and re-encodes to the same content. Some subtitles keep leftover bytes after
their end marker, which the game never reads; edited entries pad with zeros.

Checks:
- **Size:** textboxes at most 952 bytes (960-byte buffer, the game writes an
  end byte after the entry, 8-byte padding); subtitles at most 960.
- **Fonts:** only FunFont and SmallFont are loaded during play (font.c:201).
- **Lines:** printable ASCII, at most 255 bytes after `~` expansion
  (char[256] buffers, font.c:924).
- **Textboxes:** `[input off]` needs a timer, or the box never closes; timers
  0-127 s; the box's right/bottom edges must be past its left/top edges; at
  least one line of text.
- **Subtitles:** at most two lines per screen, a time of at least 0.1 s,
  non-empty lines.
- **Japanese** stays as stored.

Warnings: missing glyphs in the line's font, and lines wider than their box.
The tree shows what each text is used for (doors, Taj, T.T., battle rules)
with its first line.

## Fonts (section 44), `src/core/fonts.py`

Per font: fixed advance, line height, space width, tab stop. Per glyph (4 ×
96): texture slot, advance, x/y offset, position and size on its texture
(font.h:45, font.c:466-500). Checks: the texture slot must be one of the
font's textures, and the glyph must lie inside that texture. Names, the
runtime fields and the texture list stay as stored. Course name checks now use
the edited fonts.

Japanese fonts (45/46) stay view-only: the USA game never loads them
(font.c:1293-1666 are inside `#if REGION == REGION_JP`).

## Window

- **Menu text:** a string table with FunFont widths and a three-font preview.
- **Game text:** a script editor with Apply/Discard and a preview of each page
  or subtitle screen drawn with the ROM's glyphs.
- **Fonts:** the metrics row and a glyph table.
- The header row now leaves room for its scroll bar.

## Tests

`tests/test_phase8_text.py` (12): block-section rules; stock sections split
and rebuild unchanged; menu blocks canonical and named; menu edit rules;
menu export and project round trip; every stock game text entry reads as a
script and re-encodes; textbox and subtitle rules; export with entries
growing, flags kept, and a project round trip; warnings; font parsing,
measuring and edit rules; the window.

Test ROM: `artifacts/phase8-test/DKR_phase8_text.z64` plus CHECKLIST.md.
