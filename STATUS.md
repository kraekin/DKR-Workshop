# Review fixes and data editors, Phase 9 (2026-12-22) — v0.33.0

Branch `fixes-and-data-editors` (pushed to `main` up to v0.33.0). Phase 0 (test hygiene)
is commit e2dff74, Phase 1 (core and export safety) is e847ada, Phase 2 (UI
and renderer) is b921466, Phase 3 is b9f29f4 plus follow-ups (full stock audit
c5ebc0f), Phase 4 (shared writers, ROM growth, Game Data window) is 4a98057,
Phase 5 (MISC section, magic codes) is 134a9e6, Phase 6 (level headers, AI
presets, object headers) is 68f037d, and Phase 7 (particles, emitters, ID
lists) is 3ad7031. The user confirmed the Phase 4-8 test ROMs work. Details:
`docs/FIXES_2026_12_PHASE1.md` to `docs/FIXES_2026_12_PHASE12.md`.

Second code review (2026-12-22): its seven serious bugs were each reproduced and
fixed, with a test that failed before the fix (`tests/test_review2_serious.py`):
- Audio Browser values were not stored after a pause (`Fields.flush`).
- Undo stuck after removing an object type and adding one from another object; the
  source of each new type is now part of the undo step.
- Projects whose edits depend on each other could not be saved. The loader installs
  a refused entry anyway and checks it again once everything is loaded.
- Refused now: a sound effect pitch that makes the game divide by zero or overflow,
  and a textbox page that never closes. Both were confirmed by running the game's own
  machine code from the ROM in a small interpreter.
- Game Data: a typed value goes to the entry it was typed in, and Tab moves on to the
  next cell (tables are updated in place).
Its 19 medium bugs were also each reproduced and fixed
(`tests/test_review2_medium.py`, `tests/test_review2_medium_ui.py`):
- Tracks: a merged prop that would shift the track's waves is refused; merged props
  no longer count against object limits; resized 3D textures can be used by a track.
- Import: constant glTF keys, mirrored glTF parts, apostrophes and # in OBJ/MTL names,
  16-bit greyscale PNGs.
- Audio: effect volume stops at 127 (128 and up is silent in the game; older projects
  with such a value still open, and the export report warns). Songs repeat with the same
  bend, pedal and reverb, and keep the final-lap speed. Sound effects below 22,050 Hz
  free their slot in time. Songs and effects imported earlier keep their old data until
  they are imported again.
- Models: a copied model can be saved without clips, and types can use one with more
  clips. "Remove newest" is refused while particles, headers, fonts or menu slots use it.
- Windows: unapplied game text is kept per entry, and asked about on save, export and
  close; saving includes an audio value typed a moment ago; undo waits for a WAV import
  and closing drops it; the texture, sprite, visibility, model and object windows keep
  the right choice or entry.
Later fix: nine of the ten racer portrait names in Game Data's HUD list were wrong
(found with the big combined test ROM); they now match the pictures.
The minor findings (27-38) were reproduced with failing tests too and are fixed
(`tests/test_review2_low.py`, `tests/test_review2_low_ui.py`). Two are now warnings, because the limit is
the game's: more than 10 stacked surfaces in an imported track, and more than 64 frames
in a 3D texture. Exports move the animators of old imports whose draw batches are split.

Phase 9 (`docs/FIXES_2026_12_PHASE9.md`), confirmed by the user in game:
- Edit → T.T. Ghosts: watch, drag, retime, import and export the 20 staff runs, and
  set their unlock times. Runs saved on a Controller Pak can be imported (tested
  with made-up pak files only).
- Also fixed: the Audio Browser did not close with Esc or its close box.
- Test ROM: `artifacts/phase9-test/DKR_phase9_ghosts.z64` (CHECKLIST.md).

Phase 16 (`docs/FIXES_2026_12_PHASE16.md`), confirmed by the user in game:
- Merge into track (Objects tab): 3D props become solid track triangles on export
  and stay editable objects in the project (version 22).
- New object types can be solid, with the shape of their model.
- First in-game test: the user got stuck in the large sign (its post fits between
  the wheels). Fixed with hidden posts around thin parts, confirmed in the retest.
- Test ROM: `artifacts/phase16-test/DKR_phase16_solid_props.z64` (CHECKLIST.md).
- Fixed afterwards: about 1 in 400 edits to a track (fewer for models and clips)
  stopped the export with an "inflater lookahead" message. `compress_asset` now
  adds 16 bytes when the game's inflater would read past the end.

Phase 15 (`docs/FIXES_2026_12_PHASE15.md`, 6e1539a + 11f378b + 8b7e0d9), confirmed by the user in game:
- The Audio Browser edits: MIDI import, WAV import for instruments and sound
  effects, their settings, song volume/tempo/reverb, engine sounds, music reverb.
- `core/audio_edit.py` (changes, limits, project data), `audio_build.py`
  (section writer), `audio_encode.py` (WAV, ADPCM encoder), `audio_midi.py`,
  `session_audio.py` (undo, export), `ui/audio_editor.py` (import windows).
- Audio memory: 141,988 B in the original; warning above +48 KiB, refused above
  +128 KiB. Project version 21, only with audio edits.
- Fix: a ROM is now built when only audio changed.
- Test ROM: `artifacts/phase15-test/DKR_phase15_audio.z64` (CHECKLIST.md).

Phase 14 (`docs/FIXES_2026_12_PHASE14.md`, 8c21331 + 5ec4655), confirmed by the user:
- Audio Browser (Edit menu): play songs, instruments, sound effects and stored
  sounds; mute channels or use a level's channel mask; export WAV, MIDI, raw
  samples or everything.
- `core/audio_bank.py` (sections 38/39, ADPCM decoder, 145 of 148 stored loop
  states match exactly), `audio_sequence.py` (compact MIDI, MIDI export),
  `audio_synth.py` (preview player and reverb), `audio_export.py`.
- Level Settings → Play this level's music. No test ROM needed.
- Not checked yet: playback in the packaged EXE.

Phase 13 (`docs/FIXES_2026_12_PHASE13.md`, 9a85912 + b8b7e71), confirmed by the user in game:
- Clip lists per model: add, replace (any keyframe count), duplicate,
  reorder and remove clips; sections 30-32 rebuilt, unchanged clips kept.
  Limits: 512 vertex groups, 127 clips per model, decoded size + 0x80 each.
- Frame headers are the racer head pivot and tilt (`camera.c`); new clips
  copy them from an existing clip.
- glTF export (one joint per vertex group, one animation per clip) and import
  (skins, morph targets; matched by joint name or rest position); OBJ
  sequences in and out.
- Animated mesh rebuilds from glTF (`compile_animated`) for the 90 animated
  models without matrix-split batches; animated models can be copied.
- Project version 20 (`clip_layouts`, `animated-model` rebuilds).
- Fix: a ROM is now built when only new models or clips changed.
- Follow-up b8b7e71: glTF export puts the selected clip first (Blender opens
  the first animation); group joints match by rest pose (all 470 clips exact).
- Test ROM: `artifacts/phase13-test/DKR_phase13_animation_clips.z64` (CHECKLIST.md).
- Review fixes (2026-12-21): restoring or removing rebuilt models, Blender
  keyframe counts, per-clip head motion, report text, and a check that every
  saved project reopens. Details at the end of the Phase 13 document.

Phase 12 (`docs/FIXES_2026_12_PHASE12.md`, 744da37), confirmed by the user in game:
- New object types: a named copy of any definition under one of the 208
  unused object IDs, with the source's behaviour (compiled) and its own
  artwork and properties, checked against the source header. Appended to
  sections 33/34; the translation table (35) changes only unused IDs.
  Global Object Properties → New type from this… / Rename… / Remove newest
  type; Add Objects lists them under "New object types".
- New object models: copies of stock static models (Object Models → New
  model from this), editable and OBJ-rebuildable like any model; one
  clip-less ANIMATION_IDS row each.
- Project version 19, only when a project adds types or models.
- Fix: opening a project now resets the main window's model library.
- Test ROM: `artifacts/phase12-test/DKR_phase12_object_types.z64` (CHECKLIST.md).

Phase 11 (`docs/FIXES_2026_12_PHASE11.md`, 05dd858 + 7d6a4cf), confirmed by the user in game:
- Segment visibility rows edited by hand or baked (software cube-map depth
  test from camera points over each segment's floor, conservative), in
  Geometry → Track visibility… with its own preview. Imports bake by
  default. The draw-command budget uses the busiest row.
- Materials → Effects: water (see-through pass only), animation and its four
  modes (header 0x1E kept in step), pulsing lights and colour cycles (checked
  against every level's header, also at export), object shading, wave bits,
  segment waves (checked against the wave grid) and void fill.
- Importer: readable material tags (`_water`, `_hidden`, `_anim`, …) and
  animation bits 23/26; compiler version 7.
- Project version 18, only when effects or visibility change.
- Test ROMs: `artifacts/phase11-test/DKR_phase11_tracks.z64` (CHECKLIST.md)
  and `DKR_phase11_retest.z64` (CHECKLIST_RETEST.md: animation modes on a
  gauge texture, shading on Ancient Lake). Bit 23 is "random play" (waits,
  then plays forward and back once), not a blink.

Phase 10 (`docs/FIXES_2026_12_PHASE10.md`, 945088b), confirmed by the user in game and in the editor:
- Textures rebuild at a new size, format (RGBA16/32, IA4/8/16, I4/8; CI4
  kept only where it is), transparency, clamping, frames and timing, checked
  against the 4 KB TMEM, 8-byte line and power-of-two clamp rules. Textures
  that models use keep their size and opaque/translucent class.
- New 2D textures and new sprites (appended; the game counts both tables);
  sprite artwork replaced at any size and frame count; sprite frame tables
  edited directly. No new 3D textures (the custom track-artwork pool follows
  that table).
- Project version 17 (`image_appends`, `image_rebuilds`), written only when
  needed. Texture & Sprite Browser: Edit texture…, New 2D texture…, New
  sprite…, Replace artwork…, Edit frame table…, Remove newest.
- Test ROM: `artifacts/phase10-test/DKR_phase10_textures.z64` plus
  CHECKLIST.md.

## Phase 8: text (2026-12-20)

Phase 8 (`docs/FIXES_2026_12_PHASE8.md`):
- Menu text (sections 8/9): all 192 strings in English, French and German,
  checked against the 5,120-byte load buffer and the code's fixed uses;
  Japanese view-only.
- Game text (sections 6/7): every textbox and voice subtitle as an editable
  script, with a preview drawn with the game's font glyphs; size, font,
  timer/input and line checks; Japanese view-only.
- Fonts (section 44): metrics and every glyph's placement; course name checks
  follow font edits. Japanese fonts stay view-only (never loaded in the USA
  game).
- New `blocks` writer kind for sections with their own table format.

Test ROM: `artifacts/phase8-test/DKR_phase8_text.z64` plus CHECKLIST.md.
The user confirmed Phase 8 in game and in the editor.

After Phase 8 (`docs/FIXES_2026_12_PICKERS.md`): a picture picker for
sprites and textures, plus named lists for texts, objects, levels, emitters,
particles, MISC entries and colour cycles. These cover the Game Data window,
level settings, the object inspector and Global Object Properties, so IDs
are no longer typed by hand. The particle preview now draws each particle's
real artwork, with animation frames, tint, opacity, size, spin, forward
movement and trails.

The preview and curve graph are resizable (414f9eb). Released as v0.30.0
and pushed to GitHub `main` at the user's request.

Autosave (2026-12-22, `src/core/recovery.py`, `src/ui/autosave.py`): every 30 s unsaved
edits go to a recovery copy in the app's local data folder, never to the project
file. The copy goes away on save, on undo back to the saved state and on a normal
close. The next start offers copies whose editor is gone (a lock file tells). Only
`main.py` starts it, so tests and the smoke test leave nothing behind.

Track guide (2026-12-22): `docs/BLENDER_TRACK_GUIDE.md` is rewritten around an example
track in `docs/samples/first-track` (original artwork). Every step was run in Blender
4.4 and through the import window, Course Builder, minimap and ROM export; not yet
played in game. Older notes that no longer matched the editor were corrected or
marked as history.

DKR-R (2026-12-22): exporting a course as a track mod is feasible. DKR-R's own checker
accepted four test packages; not run in DKR-R, and no exporter written yet
(`docs/RECOMP_COMPATIBILITY.md`).

Deferred at the user's request, each to be done as its own later phase:
automatic UV rescaling so model textures can change size (research and plan in
`docs/UV_RESCALE_NOTES.md`). Phases 9 and 16 were deferred too and are done above.
The `editing.py` split is done (`docs/EDITING_SPLIT_PLAN.md`): 3,110 to about
750 lines, and no behaviour changed. GitHub runs the ROM-free tests on every push.
Phases 10-15 are released as v0.31.0; Phases 9 and 16 and the second review's fixes as v0.33.0. All planned phases are done. Next: the deferred phases, when the user starts them.

## Phase 7: particles, emitters, ID lists (2026-12-20)

- Particles (41) and emitters (43) with checks from particles.c; new entries
  up to 255; preview-only particle model.
- HUD, menu, weather and particle-sprite ID lists with artwork pictures.
- Projects load new section entries before object headers. Commit 3ad7031.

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

