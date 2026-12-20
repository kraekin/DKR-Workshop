# Phase 6 of 15: level headers, AI presets, object headers (2026-12-20)

Phase 6 makes the rest of the level header, the AI behaviour presets and most
of the shared object header editable. Each new value is checked against the
decomp code that reads it. Two existing labelling mistakes are fixed.

## Level headers (Settings tab, `src/core/level_settings.py`)

The serialized header is 0xC8 bytes. 172 bytes are now editable, up from about
45. New fields, by group:

| Group | Fields |
|---|---|
| Race and vehicles | Level type 0x4C, World 0x00, Boss setup 0xB8, Height ceiling 0x08 (float), Racer speed cap 0x4A, Floating racers lose distance 0x02 |
| AI difficulty | AI skill per character 0x0C, Trophy race AI skill 0x16, Challenge AI chances 0x2A |
| Performance | Lowest frame rate per player count 0x04 |
| Environment | Sky mode 0x49, Flat sky texture 0xA4, repeat 0xA0, scroll 0xA2; Colour cycles 0x74; Pulsing light 0xAC; Void colour 0xB4 and Draw the void 0xB7; Force anti-aliasing 0xBD; HUD 0xBC |
| Music | Voice limit 0xB3 |
| Water waves | Every field in 0x56-0x71 |

Still locked:
- **Geometry and object-map IDs (0x34, 0x36, 0xBA).** The editor's track and
  object editing is keyed by them.
- **Bytes the game never reads**, or overwrites at load: 0x01, 0x03,
  0x44-0x48, 0x53, 0x72-0x73, 0xA8-0xAB, 0xB0-0xB2, 0xB9 and the tool tail
  0xC4-0xC7.

Checks that come from the game code:
- **Save budgets.** The progress save gives 2 bits to each race, challenge and
  boss: 34 levels, already full (save_data.c:379). The time-record save holds
  47 race and vehicle pairs, also full (save_data.c:498). A level can join
  either set only if another leaves it.
- **Save layout warning.** Any change to which levels own those save slots
  adds an export warning: existing save files will be read differently.
- **Boss levels** must be in MISC 67, which the game searches without a bound
  (game.c:417).
- **Races** need a world from Dino Domain to Future Fun Land. The results
  screen indexes a table by world (menu.c:10512).
- **The flat sky** needs a valid texture.
- **Colour cycles** must be MISC 57-63, and the pulsing light MISC 64.
  An existing reference cannot be removed, because the track model may use it
  and the game would read address 0xFFFFFFFF.
- **Wave sizes** (subdivisions, tiles, height-table size) set the wave memory,
  so they are capped at the stock maximum (waves.c:153). Zero divisors are
  refused.
- **AI preset IDs** stay within 0..count−1. The game checks only the top
  (game.c:744).

**Fixed label:** the five Adventure AI presets are first visit, race won,
silver coins won, Tracks mode and trophy race (game.c:712). The old label had
the middle two swapped.

## AI behaviour presets (section 0, `src/core/ai_behaviour.py`)

There are ten presets of 24 bytes (racer.h:140). One is loaded per level,
chosen by the header's AI preset IDs.

- **Rearmost and leading AI bananas** (two floats) are virtual bananas: +2.5%
  top speed each (racer.c:7536). The editor keeps them within ±20; below
  −22.4 the game's square root fails.
- **Four rows:** empowered boost, balloon upgrade, weapon attack and blue
  balloon/boost. Each row has rearmost and leading chances (%) and the steps
  the game adds while the leading human does the same action (racer.c:544).
  All four values are limited to 0..100.
- Preset 5 is used by menus and demos, and preset 9 by the Ultimate AI cheat.

They appear in Edit → Game Data… → 00 AI behaviour.

## Object headers (Edit → Global Object Properties…, `src/core/global_objects.py`)

Properties are now grouped. New in-place fields:

| Field | Offset | Check |
|---|---|---|
| Shadow bottom / top | 0x42 / 0x44 | bottom < top |
| Shadow group, shadow texture | 0x32, 0x34 | 0-2; texture must exist |
| Water-effect group, texture, animation speed | 0x36, 0x38, 0x00 | 0-2; texture must exist |
| Cull radius | 0x50 | 0-32767 |
| Held egg attach point | 0x58 | -1 or a model attach point |
| MISC assets 1-4 | 0x5C-0x5F | Same kind of MISC table: acceleration curves, footsteps or collision spheres |
| UV scroll texture, model, U, V | 0x72-0x75 | texture slot exists; "all models" only with one model |
| Flags: not drawn, water effect, removed in Time Trial, removed in multiplayer, draw-order bias | 0x30 | The two "removed" flags are refused for racers. They would delete the racers, which already exist when the game applies them (objects.c:1381). Bits with no known reader stay locked. |
| Particle emitters | 0x1C array | Behaviour 0-74, particle 0-69, X/Y/Z offsets |
| Vehicle parts | 0x14 / 0x18 arrays | Replacement header must have the same artwork type; attach point must exist |

**Fixed label:** offsets 0x46/0x48 were labelled as shadow bounds, but the game
reads them only for the water-effect projection (tracks.c:3565). They are now
labelled as water-effect bounds, and the real shadow bounds (0x42/0x44) are
editable.

Still locked: behaviour, artwork type, array counts and offsets, light entries
(no stock header has any), the internal name, and bytes with no known reader.

## Object entries

- **AI nodes:** destination tag (0x08: ordinary, weapon target, recovery,
  banana deposit per racer), elevation layer (0x0E) and the unused byte 0x0F
  are labelled. Out-of-range tags and layers are export errors.
- **Info points:** text, visibility and range bytes, and yaw, are labelled.

## Tests

`tests/test_phase6_headers.py` (10 tests) covers:
- field layout and the full stock budgets
- new fields reaching the ROM, with only the header section changing
- budget refusals and the save-layout warning
- boss, world, sky, texture and colour-cycle rules
- AI presets: layout, edits, range and NaN refusals
- every stock object header, grouping, object-header edits and refusals
  (unknown flags, array counts), and an export round trip
- AI node labels

The existing level-settings and global-object tests now expect the new
editable fields.
