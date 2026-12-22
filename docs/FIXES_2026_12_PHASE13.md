# Phase 13 of 15: animation clips (2026-12-21)

Phase 13 lets a project add, replace, reorder and remove the vertex-animation
clips of any animated object model, import clips from Blender (glTF or an OBJ
sequence), export them back, give an animated model a new mesh with new
clips, and copy animated models. Every rule below comes from the code that
reads the data (`object_models.c`, `src/hasm/obj_animate.s`, `objects.c`,
`camera.c`).

## Clip format and limits (`src/core/animation_clips.py`)

- **Clip data (section 32, table 31).** u32 keyframe count F (at least 2;
  the last keyframe is the interpolation endpoint, so a clip plays F−1 steps
  of 16 sub-frames). Each keyframe starts with a 12-byte header; keyframe 0
  then holds s16 x, y, z per vertex group relative to the group's base-mesh
  position, and later keyframes s8 x, y, z steps. Decoded clips are
  zero-padded to 16 bytes like every stock clip.
- **Frame header.** `obj_animate` skips it for the vertices but interpolates
  bytes 0-5 (s16 x, y, z) into ModelInstance offsetX/Y/Z and bytes 10-11
  (s16) into headTilt; bytes 6-9 are unused. `camera.c:mtx_head_push` turns a
  racer's head around that pivot by that tilt. New clips copy the header from
  an existing clip (stretched over the new keyframe count) or use zeros.
- **Per-model range (section 30).** A model's clips are
  `gAnimationTable[model]`..`[model+1]` (`object_models.c:905`), so adding a
  clip shifts every later model's first clip. The whole table and sections
  31/32 are rebuilt from the clip lists; unchanged clips keep their stored
  bytes.
- **Limits.** At most 512 vertex groups (the 0xC00-byte group buffer,
  `object_models.c:57`); at most 127 clips per model (the clip number is an s8
  in `Object.animationID` and in animation nodes' `objAnimIndex`); at most
  32767 clips in all (s16 table). Each loaded clip takes its decoded size +
  0x80 (in-place inflate, checked at export); the report shows clip memory
  per model before and after.
- **Who picks a clip.** Animation nodes (`objAnimIndex`, `objects.c:8563`)
  and behaviour code ask for clips by number; a number past the model's last
  clip falls back to the last one. Objects animate only when spawned with
  `OBJECT_BEHAVIOUR_ANIMATION`, so clips on a scenery model never play.
  Racer ghosts load only clip 0 and the park warden its first 7
  (`model_anim_offset`).

## Editing (`src/core/editing.py`)

- Each model has a clip list of stock clips (by asset ID, still edited in
  place by the Object Models table/JSON as before) and new clip data.
  `add_clip`, `replace_clip` (the replaced stock clip's in-place edit goes
  with it), `remove_clip`, `move_clip`, `duplicate_clip`; each is one undo
  step. A replaced clip may have a different keyframe count.
- `rebuild_animated_model` installs a new mesh and vertex groups together
  with all of the model's clips as one step (`AnimatedModelChange`).
- New models may now copy animated models; the source's original clips come
  along as new clips of the copy.
- The preview view (`EditedRom`) serves the rebuilt section 30 and
  animation IDs, so the main window, Object Models and every preview play the
  current clips. A ROM is built whenever clips or new models change, even with
  no other edit (previously a project with only new models could export the
  original ROM).

## Files (`src/core/animation_io.py`)

- **glTF out.** Export model + clips (glTF) writes a .glb with the artwork,
  batch_N materials, one joint per vertex group (named group_N) and one
  animation per clip (1/3 s per keyframe: 8 frames at 24 fps).
- **glTF in.** Meshes with skins and/or morph targets, LINEAR/STEP/
  CUBICSPLINE keys, sampled at evenly spaced times. Groups come from the
  group_N joints when present, else from the vertices at each group's rest
  position (so reordered or seam-split vertices still match). A group the file
  does not cover (hidden reference points) follows the nearest group, with a
  warning.
- **OBJ sequences.** One OBJ per keyframe (Blender: OBJ export with
  Animation), sorted by the last number in the file name, with the exported
  model's vertex rows. Export clip as OBJ sequence writes the same.
- **Keyframes.** As many as the file has (more are added where a step would
  exceed ±127 units), or a set number; replacing a clip defaults to its
  keyframe count because more keyframes play longer at the same speed. A loop
  option ends the clip on its first pose.

## Animated mesh rebuilds (`src/core/object_rebuild.py`)

- `compile_animated` turns a glTF rest pose (batch_N materials, UVs, colours)
  and its animations into a rebuilt model plus clips. Rows that move the same
  way from the same place become one vertex group; rows that never move stay
  static. The static compiler gained `row_groups` (written as the vertex-group
  mapping, appended in canonical order) and `nearest_references` (attachment
  and collision-sphere vertices take the nearest new row, reported).
- Allowed for models that started with clips and have no batch split between
  transform matrices (90 of 183 animated models; racers' bodies are not).
  `validate_rebuild` accepts the mapping only for those models.
- Animated models keep their batches at export (`rebatch_static_model` would
  break the mapping).

## Projects

Version 20 adds `clip_layouts` (per model: stock clip IDs and new clip hex)
and the `animated-model` rebuild encoding; version 19 and older projects load
as before and refuse these records.

## UI

Object Models: Add clip…, Replace…, Duplicate, Remove, Move up/down under the
timeline; Export model + clips (glTF)…, Export clip as OBJ sequence…, Import
animated model (glTF)…. The import window chooses the animation, keyframes,
looping and the head pivot source, and shows the result and warnings live.
The clip list names stock and new clips; new clips are edited directly (each
edit one undo step) rather than as drafts.

## Tests

`tests/test_phase13_animation_clips.py` (10): stock clips re-encode exactly,
format limits, clip-list edits/export/undo, replacing an edited stock clip,
limits and static models, project round trip and version gate, glTF and OBJ
sequence round trips (exact), animated rebuild from glTF with export/project/
undo, animated copies, and the Object Models controls and import window.

## Review fixes (2026-12-21)

- **Restore original after a rebuild.** It restored the mesh but kept the
  rebuilt clips. Of 30 models tried, 17 could then no longer be exported and
  their project would not reopen, and 12 played scrambled animation.
  `restore_object_model` now restores both as one step, and `plan_models`
  refuses a mesh whose vertex groups differ from those its clips were made for.
- **Undoing the removal of a rebuilt copy** restored its clips before its mesh
  and was refused. The order is corrected.
- **Keyframes after Blender.** Blender saves a key per frame, so Add clip and
  Import animated model made clips about 8 times too long. Files that started
  as an export now default to the exported spacing, per clip.
- **Head motion.** A rebuild repeated one frame header on every keyframe of
  every clip; 60 of the 90 rebuildable models have headers that vary. Each clip
  now keeps its own.
- **Steps of exactly −128** are allowed by the format but made the importer add
  a keyframe.
- **Export report:** two clip lines showed garbled arrows.
- **Saving** now opens the written project before it replaces the old file. A
  project that would not reopen, or would open differently, is not saved.
- **Tests** that need the ROM are skipped without one (865 failed before).
