# Phase 11 of 15: track water, animation and visibility (2026-12-20)

Phase 11 makes segment visibility editable and bakeable, opens the remaining
track effects in the Materials panel, and lets the importer set flags with
readable material names. Every rule below comes from the code that reads the
data (`tracks.c`, `textures_sprites.c`, `waves.c`).

Already done before this phase, so not repeated: the wave and animated-texture
previews, the minimap generator and the importer's water, wave, animation,
pulse and void support (Phase 3).

## Visibility (`src/core/track_visibility.py`)

**Format.** Each segment has a row of bits at `segmentsBitfields + unk28`
(model header 0x10, segment 0x28), one bit per segment, little-endian within
each byte. The renderer finds the camera's segment (the box that strictly
contains its X/Z, nearest in height; `tracks.c:2079`) and draws only the
segments whose bit is set in that row; objects in hidden segments are skipped
too. When the camera is outside every box, everything is drawn. All 50
multi-segment stock models use one row per segment, each with its own bit
set; imported tracks used to write all-ones rows.

**Editing.** `read_visibility` / `write_visibility` give and take an n×n
boolean array (`rows[camera, segment]`). A row must keep its own segment, and
the padding bits are kept. The rows are part of the material edit mask, so
the usual validation (`validate_material_edit`) covers them.

**Bake.** `bake_visibility` / `bake_track`:
- Camera positions: a grid of points over each segment's floor (vertical hits
  on its triangles), at two heights above it (35 and 110 units by default).
  Each point is assigned to a segment with the game's own camera rule.
- From each point, a software cube map (6 faces, 64×64 by default) is drawn
  with a depth buffer. Occluders are opaque, non-cutout, non-water, drawn
  faces; back faces are culled unless two-sided; see-through textures and
  textures the editor cannot classify hide nothing.
- A segment counts as seen when any of its pixels passes the depth test
  within the draw distance (the game's far plane, 15,000 units).
- Then each row also gets the neighbours (touching boxes) of everything it
  sees, so fast camera moves do not pop. Segments with no camera position
  draw everything.
- Options: heights, floor points, draw distance, the neighbour margin, and
  "only near checkpoints and AI nodes".

Results on stock tracks (default settings): the bake is conservative. Ancient
Lake draws 95% of segments against Rare's 61%, Central Area 93% against 53%.
It occasionally hides a pair Rare draws (2 pairs in Ancient Lake, 3.6% of
Rare's pairs in Snowball Valley), which is why the stock rows stay as they
are unless you bake them. It is meant mostly for imported tracks, which
otherwise draw everything everywhere.

**Budget.** `track_budget_issues` now counts the busiest row (batches drawn
from the worst camera segment) instead of all batches.

## Track effects (`src/core/materials.py`)

New editable batch bits, each checked against what it depends on:

| Bits | Effect | Check |
|---|---|---|
| `2000` | Water: the first vertex sets the segment's water height | Only on a batch in the see-through pass (translucent texture, not a decal); the game skips a batch drawn in the wrong pass |
| `10000` + mode | Animated texture: Loop, Loop backwards (`4000000`), Ping-pong (`2000000`), Random play (`800000`: waits on frame 0, then at random plays forward to the end and back once) | One mode at a time; not on untextured batches. Turning it on sets the sub-frame bit (`80000000`) and miscData 0 like stock tracks, and the header count (0x1E) follows, since `track_tex_anim` only runs while it is nonzero |
| `40000` | Pulsing lights | Every level using the track needs a pulsing light (header 0xAC) |
| bits 28–30 | Colour cycle 1–7 | Every level using the track needs that cycle (header 0x74) |
| bits 19–21 | Shade objects on these faces by n/8 (`tracks.c:3498`) | — |
| `400000`, `1000000` | Wave height, wave grid reference | — |

Segment flags:
- **Waves** (segment 0x2B): newly turned on only when the track has a wave
  grid reference, the segment's tile is inside the game's 32×64 grid, and the
  segment has a visible water batch with the wave-height bit.
- **Fill the void below** (bit 2 of segment 0x3F).

The pulsing-light and colour checks run when the edit is made and again at
export, so removing a level's entry afterwards cannot slip through.

Left out on purpose: env-map `8000` (never read for tracks) and the
per-triangle no-collision bit `80`. The game builds collision planes assuming
those triangles come last, so toggling it on arbitrary faces would desync the
stored collision links. Batch-level No collision (`200`) already covers
passable faces.

## Importer

- Readable tags in material names (`_water`, `_hidden`, `_nocollide`,
  `_anim`, `_pingpong`, …), documented in `docs/CUSTOM_TRACK_IMPORT.md`.
- The animation modes random play (bit 23) and backwards (bit 26) are
  carried too. The bit 25 label is corrected to "Animation ping-pong".
- "Bake visibility" (on by default) bakes the rows in the build worker, with
  progress, and stores them on top of the compiled baseline in the same undo
  step. Compiler version 7.

## Projects

Version 18, written only when a track's effect bits or visibility rows
differ from their original (stock tracks) or import baseline. Older versions
refuse those edits. The structural, import, texture, name and rebuild
records now accept every version from the one that introduced them up to the
current one (the old lists stopped at 17).

## UI

- **Geometry → Track visibility…** A window with its own 3D preview:
  camera segment list (segments and batches drawn), the selected row as
  checkboxes, "Follow the preview camera", Draw all / Only itself / Mirror,
  Bake (with settings and Cancel), Draw everything everywhere, Revert to
  original. The preview hides the segments the game would skip. Apply is one
  undo step.
- **Materials → Effects** tab: Water, Animation, Pulsing lights, Colour,
  Shade objects, Wave height, Wave grid reference, and the segment's Waves
  and Fill the void below.
- Import dialog: the Bake visibility box and a visibility line in the report.

## Tests

`tests/test_phase11_visibility.py` (11) and `tests/test_phase11_effects.py`
(16): stock rows read and write back byte for byte, occlusion and draw
distance on synthetic scenes, the camera rule, the bake and its
cancellation, route sampling, session edits with undo, project v18 round
trips and v17 refusal, export, imports with baked rows, the busiest-row
budget, tags, every effect and its refusal, miscData protection, and the
Effects tab.

## Possible follow-ups

- Faster bakes (the bake is NumPy; about 20–60 ms per camera position).
- A tighter bake for stock-style open tracks, for example with distance
  culling like Rare's rows seem to use.
