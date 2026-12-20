# Review fixes and data editors, Phase 5 of 15 (2026-12-20)

Branch `fixes-and-data-editors` (local, not pushed). Phase 0 (test hygiene)
is commit e2dff74, Phase 1 (core and export safety) is e847ada, Phase 2 (UI
and renderer) is b921466, Phase 3 is b9f29f4 plus follow-ups (full stock audit
c5ebc0f), and Phase 4 (shared writers, ROM growth, Game Data window) is
4a98057. The user confirmed the Phase 4 grown ROMs work. Details:
`docs/FIXES_2026_12_PHASE1.md` to `docs/FIXES_2026_12_PHASE5.md`.

Phase 5 (MISC section, `docs/FIXES_2026_12_PHASE5.md`):
- All 70 MISC entries have named layouts with checks from the reading code
  (`src/core/misc_tables.py`). They are written in place, and the table
  offsets never move.
- Racer stats, acceleration curves (draggable plot), collision spheres,
  balloon weapons, boost/shield/magnet, Taj and boss speeds, records and ghost
  times (M:SS.hh and initials), fog/fade presets, rumble, level lists (pickers
  limited to the game's ranges), cinematic playlists, title demos, boss pairs,
  story levels, credits and colour cycles (swatches).
- Magic codes (`src/core/magic_codes.py`): decrypt and encrypt, and edit codes
  and menu names within the entry's space. Duplicates and keys the keyboard
  cannot type are refused.
- The export report names each changed field.

Test ROM: `artifacts/phase5-test/DKR_phase5_misc.z64` plus CHECKLIST.md
(magic codes, tracks menu swap, default record, ghost time, 5 rockets,
Diddy acceleration).

Next: user in-game check of Phase 5, then Phase 6 (level headers, AI
presets, object headers).

## Phase 4: shared foundation (2026-12-20)

Phase 4 (shared foundation, `docs/FIXES_2026_12_PHASE4.md`):
- One shared table rebuild (`section_writer.rebuild_indexed`) now serves the
  object-map, track, image, object-art and course-name writers; output unchanged.
- `AssetType` names all 50 sections; MISC offsets are read as words.
- Generic writers for data sections (`SectionSpec`: fixed, indexed with appends,
  whole-section records) with validation, undo and export reporting.
- Project format 16: `section_edits`, `section_appends`, `rom_size`; v1–15
  projects still load.
- Opt-in ROM growth to 16 or 32 MiB (0xFF padding after the game data; code,
  checksummed region and asset table unchanged), offered when space is the only
  thing blocking an export, or under File → ROM Size.
- Edit → Game Data…: every data section browsable as hex; sections with a
  registered layout edit as tables.

## Phase 3: track import (2026-12-19)

Phase 3 fixed:
- The import dialog lists animator and texture-scroll objects and keeps,
  retargets or removes them in the same undo step as the import.
- Draw-command budget: error above the 4,500-command one-player frame;
  warnings above the busiest stock course and the largest stock heap.
- Unchanged exported textures keep their slot or ROM asset; edited ones keep
  the slot's surface.
- Tiled UVs wrap per triangle.
- Automatic cell size retries after a bounds overflow.
- Dropped faces and slivers are reported.
- "Draw both sides" and vertex-alpha notes.
- Non-manifold, two-sided and folded edges import as open collision edges.
- The 120-faces-per-cell limit is replaced by the exact 495-face 2×2 query
  window. When no cell size fits that, dense cells (up to 2,000 faces) are
  checked through the game's 8×8 segment collision grids for queries up to
  456 units, the envelope every stock track meets.
- Projects record the compiler version, so baselines from older compilers
  load after layout-independent checks.
- Batch flags survive export and re-import through `_flags_<hex>` material
  names: hidden collision shells stay hidden, no-collision decorations stay
  passable, water, decals, shadows and animated textures keep working.
- Decals draw after their surfaces; one water level per segment is respected
  (stock grid or shifted origins when needed); void segment flags follow the
  stock ones (compiler version 3). Double-sided faces stay double-sided through
  `_twosided` material names (compiler version 4).
- Imported tracks keep the game's waves on the original's wave grid (22 of the
  25 wave tracks), compiler version 5.
- Full export/re-import audit of all 55 stock tracks (compiler version 6):
  vertex alpha, untextured faces, translucent order, animation sub-frame,
  pulsing lights and start frames are kept; clipped pieces and their UVs match
  the original; water levels match the original's dry and flooded floor.

Stock round trip (export OBJ, re-import with Automatic): all 55 stock tracks
import with their batch flags (3 before Phase 3); 28 use dense cells. Dense
layouts may exceed 6,000 stored triangles up to the game's track memory (model
1 without flags: 6,178 triangles, 515,312 of 535,040 B; with flags, its unused
hidden + no-collision faces drop out: 5,941).

