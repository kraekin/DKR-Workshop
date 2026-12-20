# DKR Workshop v0.30.0 — Game data editors

This release fixes every issue from the December code review and opens up most
of the game's remaining data for editing. A new **Edit → Game Data…** window
browses every ROM section and edits the data sections described below.

## New editors

- **MISC section (70 entries):**
  - Every entry has named fields with checks taken from the game code that reads it:
    - racer stats
    - acceleration curves, shown as a graph you can drag
    - collision spheres
    - balloon weapons
    - boost, shield and magnet tables
    - T.T. times and default records
    - fog and fade presets
    - rumble patterns
    - track and hub lists
    - cinematics and credits
    - colour cycles
  - Magic codes can be decrypted, edited and re-encrypted.
- **Level headers:** 172 of the 200 bytes are now editable. This includes waves, the flat sky, the void colour, HUD flags, AI skill per character and pacing. Save budgets are enforced.
- **AI behaviour presets and object headers:**
  - Object headers can now set the shadow, water effect, cull radius, MISC assets, UV scrolling, particles and lights.
  - A list shows which objects share each header.
- **Particles and emitters:**
  - Both are editable, with a live preview that draws the real sprites and textures, animated, tinted and fading as in the game.
  - The preview is resizable.
  - New entries can be added.
  - HUD, menu, weather and particle-sprite ID lists show the artwork as pictures.
- **Text:**
  - All menu strings in English, French and German.
  - Every textbox and voice subtitle, as an editable script with a preview drawn in the game's own font.
  - Font metrics and glyph placement.
  - Japanese text and fonts can be viewed but not edited, because the USA game never loads them.

## Choosing instead of typing

- Sprites and textures are chosen in a picture picker:
  - A thumbnail grid with search and an animated preview.
  - Frame-count rules are enforced.
  - "None" is offered where the game allows it.
- Game texts, objects, levels, emitters, particles, MISC entries and colour cycles are chosen from named lists.
- This applies in the Game Data window, level settings, the object inspector and Global Object Properties.

## ROM and project

- **Bigger ROMs:** optionally grow the ROM to 16 or 32 MiB when edits don't fit. BPS and xdelta patches carry the new size.
- **Projects:** project format 16 stores the new data edits. Older projects still open.
- **Texture safety:** re-compressed textures are checked against the game's in-place decompression, and are stored uncompressed if they would fail.

## Track import

- Animator and texture-scroll objects are listed on import, and can be kept or removed.
- **Draw-command budget:** warnings, with an error above the one-player frame budget.
- **UVs and collision:**
  - Tiled UVs wrap per triangle.
  - Non-manifold and two-sided edges import as open collision edges.
- **Batch flags and water:**
  - Batch flags survive an export and re-import.
  - Decals draw in order.
  - Water levels and waves match the original.
- All 55 stock tracks export and re-import with their flags.

## Fixes

- **Doors and triggers:**
  - Door rotation now follows the door when you rotate it.
  - Door and trigger IDs are limited to the game's range, and duplicates are reported.
- **Checkpoints:** checkpoint references are checked for every level.
- **Unsaved drafts:**
  - Esc asks before discarding a draft.
  - Undo discards an open edit instead of committing it.
- **Errors:**
  - Revert and restore show errors instead of failing silently.
  - Background tasks always finish cleanly.
- **Viewport:** the viewport recovers after a render error, and redraws only when needed.
- **Saving:** saves are flushed to disk before they replace the old file.
- **Memory:** undo history is capped by memory.
- Plus about 30 smaller validation and preview fixes. Details are in `docs/FIXES_2026_12_PHASE1.md` to `docs/FIXES_2026_12_PHASE8.md` and `docs/FIXES_2026_12_PICKERS.md`.
