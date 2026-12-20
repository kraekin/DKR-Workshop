# Phase 5 of 15: MISC section, all 70 entries (2026-12-20)

Section 15 (MISC, table 16) holds 70 small tables the game loads into RAM as
one block (`objects.c:752`) and reads through `get_misc_asset(n)`. Phase 5
gives every entry a named layout in Edit → Game Data…, with checks taken from
the code that reads it.

## How MISC is written

- Entries are written in place and keep their size. The table offsets are
  32-bit words and never move. This matters for entry 65: the magic-code
  decryption length is the gap between entries 65 and 66 (`objects.c:759`).
- `src/core/misc_tables.py` registers the section (`SectionSpec` kind `fixed`)
  and one `data_schema.Schema` per entry. `register_misc()` runs when
  `src.core.editing` is imported, so every session can edit MISC.
- Each edit is checked when it is made, when a project loads and at export.
  Problems that were already in the original entry are not reported again.
- The export report lists every changed field by name, for example
  `Ancient Lake, Time to beat: 1:07.00 → 5:00.00`.

## Layout additions (`src/core/data_schema.py`)

- `Field.bias` (shown = stored × scale + bias).
- `Field.display`: `time` shows 1/60 s frames as M:SS.hh; `initials` shows
  three 5-bit letters (the records alphabet `A-Z . ?` and blanks).
- `Schema.header` holds fields before the records (counts and similar).
- `Schema.check` runs whole-entry checks that field ranges cannot express.
- `Schema.colours` lists swatch columns; `Schema.plot` lists curve fields.
- `Schema.bases` and `Schema.row_labels` support lists the game parses up to a
  terminator. For these, the number of records and their terminators cannot
  change: the game code fixes how many it reads.

## Entries

| Entries | Content | Notes |
|---|---|---|
| 0–4 | Place-marker height, CPU rivalry grid, weapon hold time, bump class, LOD scale | 10 × 10 rivalry grid per character |
| 5–7 | Detail distances per vehicle | |
| 8–11 | Slide resistance, weight, handling, an unread stat | Per character |
| 12 | Balloon weapons | 5 balloons × 5 levels, weapon and count |
| 13–15 | Cutscene fog presets, fade colours, unused bytes | Colour swatches |
| 16–18 | Taj balloon thresholds, Taj and boss race speed | |
| 19 | Rumble patterns | |
| 20–22 | Boost flames, shield and magnet placement | Boost sprite/texture IDs are range-checked |
| 23–24 | Default time records, T.T. ghost unlock times | Time and initials editing |
| 25, 31 | Story and trophy cinematic playlists | Level, players and cutscene per scene |
| 26–30 | Tracks menu, hubs, main track list, two unused lists | Level pickers |
| 32 | Stone surface slowdown | |
| 33–45 | Acceleration curves | Draggable curve; speeds 0–12 used, 13 with weight 0 |
| 46–50 | Boss and dinosaur footsteps | Header count and camera shake |
| 51–56 | Collision spheres, simple collision radius | Radius at least 0.5 |
| 57–64 | Colour cycles, pulsing light | Colour count limited to the entry's space |
| 65 | Magic codes | See below |
| 66–69 | Title demos, boss cutscene levels, story event levels, credits backgrounds | Boss race levels are read-only |

Level fields offer the project's level names. The game's own limits apply:
the tracks menu and main track list accept IDs up to 52, and only the arena
column and the lists that allow it accept -1 (none). The main track list keeps
20 entries; replacing a track moves that position's T.T. save bit, ghost time
and credits line to the new level.

## Magic codes (`src/core/magic_codes.py`)

- `crypt` is the game's own transform (`menu.c:2472`). It swaps 2-bit pairs in
  4 × 4 blocks, then swaps odd and even bits, and it is its own inverse.
- `parse` and `build` read and write the decrypted table of string offsets
  and the strings. The stock entry rebuilds byte for byte (1,517 of 1,520
  bytes used).
- Each slot's effect is fixed in the game code, so only its code and menu name
  change. Codes are 1–19 letters A-Z (the in-game keyboard has nothing else),
  and names are up to 30 printable characters. Codes are stored in capitals.
- A code another slot already uses is refused, because only the first match
  can be entered. The Japanese names are not editable. Changes that run out of
  space are refused.
- Four stock codes are digit strings the keyboard cannot type; they are shown
  with a note.

## Game Data window

- A header row for entry-level fields.
- Colour swatch columns.
- A curve plot for acceleration tables. Drag a point to change it; the
  original curve is drawn dashed.
- Pick lists for level and enum fields.
- A magic-codes page with slot, effect, code and name, plus the space used.
- MISC entries are named in the section tree.
- Changed cells are bold, with the original value in the tooltip.
- Read-only columns do not open an editor.

## Tests

`tests/test_misc_tables.py` (12 tests) covers:
- every stock entry passing its checks and converting for display
- layouts fitting their entries without overlapping fields
- decomp cross-checks
- level-list limits and read-only boss levels
- parsed-list structure, time and initials conversion
- colour-cycle and footstep counts, the acceleration curve
- magic-code decrypt, rebuild and edit refusals
- export-report wording, a v16 project round trip, and the window pages

Every exported ROM keeps the MISC table offsets and changes no other section.
The Phase 4 tests that used MISC as a stand-in now take the real layouts out
for their duration.
