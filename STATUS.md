# Review fixes and data editors, Phase 7 of 15 (2026-12-20)

Branch `fixes-and-data-editors` (local, not pushed). Phase 0 (test hygiene)
is commit e2dff74, Phase 1 (core and export safety) is e847ada, Phase 2 (UI
and renderer) is b921466, Phase 3 is b9f29f4 plus follow-ups (full stock audit
c5ebc0f), Phase 4 (shared writers, ROM growth, Game Data window) is 4a98057,
Phase 5 (MISC section, magic codes) is 134a9e6, and Phase 6 (level headers,
AI presets, object headers) is 68f037d. The user confirmed the Phase 4-6 test
ROMs work. Details: `docs/FIXES_2026_12_PHASE1.md` to
`docs/FIXES_2026_12_PHASE7.md`.

Phase 7 (`docs/FIXES_2026_12_PHASE7.md`):
- Particles (section 41) and emitters (43): every field named, one field per
  row, with checks from particles.c (spawn interval at least 1, kinds, texture
  and sprite ranges, locked runtime bits, colour cycles). New entries can be
  added, up to 255 per table; object headers are checked against the live
  counts.
- A preview-only CPU particle model in the window, paired with the emitters
  or particles object headers use.
- HUD (17), menu (18), weather (19) and particle-sprite (47) ID lists: named
  slots, fixed type bits, artwork pictures, frame-count and table checks.
- Bit-mask fields and picture columns in data schemas.
- Fixed: projects load new section entries before the object headers that
  use them.

Test ROM: `artifacts/phase7-test/DKR_phase7_particles.z64` plus CHECKLIST.md.

Next: user in-game check of Phase 7, then Phase 8 (menu text, game text,
fonts).

## Phase 6: level headers, AI presets, object headers (2026-12-20)

- Level headers: 172 of 0xC8 bytes editable; save budgets enforced.
- AI behaviour presets (section 0) in Game Data.
- Object headers: shadow, water effect, cull radius, MISC assets, UV
  scrolling, flags, particle emitters, vehicle parts. Commit 68f037d.

## Phase 5: MISC section (2026-12-20)

- All 70 MISC entries have named layouts with checks from the reading code;
  written in place with the table offsets unchanged.
- Magic codes: decrypt/encrypt, codes and menu names editable within the
  entry's space.
- The export report names each changed field. Commit 134a9e6.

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

