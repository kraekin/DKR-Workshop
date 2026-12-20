# Phase 3 fixes: track import (2026-12)

Fixes from `DKR_Workshop_Review.md` (medium M5–M8, low L11, L12, L14–L16).
The compiler version is now 2 (`track_import.COMPILER_VERSION`).

## Animators and texture scrollers (M5)
Animator objects (behaviour 4) scroll one batch, picked by batch number in the
segment under the object (`tracks.c:2079`, `object_functions.c:1653`). Texture
scrollers (behaviour 29) scroll every batch using one texture slot. After an
import, those numbers point at unrelated faces.

The import dialog has a new **Controllers** tab listing every animator and
texture scroller in levels that use the track model. After Build preview each
gets a choice:
- **Keep**: the imported faces still use the same slot or batch and texture.
- **Retarget**: another slot, or another batch in the segment at the object's
  position, with the texture the object moved before.
- **Remove**: the default when no imported material deliberately uses that
  texture (materials that fell back to slot 0 don't count).

Animators are matched to batches jointly. Each imported batch goes to the
animator whose old faces it covers most, judged by face centres, and no batch
gets two animators (that would scroll it twice as fast). An animator left
without a batch of its own is removed. Known limitation: the importer groups
faces by texture slot, so separately animated pieces with the same texture can
end up in one batch and then scroll together. Keeping them apart needs
material-naming conventions in the exporter and importer (Phase 11).

Any choice can be changed by hand. The import and these object changes are one
undo step. Undo and redo also refresh the object lists. Core logic lives in
`src/core/track_controllers.py`.

## Draw-command and memory budgets (M6)
Imported tracks mark every segment visible, so all rendered batches can be
drawn at once. At about 8 commands per batch (`render_level_segment`) against
the 4,500-command one-player frame (`thread3_main.c:85`):
- above 4,500 commands: **error** (the game does not check this);
- above 403 batches (the busiest stock view, measured on the ROM): **warning**;
- runtime track memory above 313,376 B (the largest stock track): **warning**.

These checks run in the preview and in the export report. The preview text
shows the worst-case batches and commands, and the memory compared with stock.

## Texture reuse on re-import (M7)
Materials named `texture_N_frame_M` (as the exporter writes them) map to the
slot holding texture N. When the PNG is unchanged (exact pixels, white Kd,
opacity 1), the dialog keeps that slot instead of building a new texture. If the
texture isn't one of this track's slots, it offers "Existing texture N" and
reuses the ROM asset. An edited PNG becomes a new texture but keeps the original
slot's driving surface.

## Batch flags on re-import
Found while testing the Central Area hub: re-imported stock tracks lost every
batch flag, so the hub's hidden collision shells (lavender texture 72) were drawn
over the Wizpig face and the log, decorations without collision became solid,
and water stopped being water.

- The exporter writes the flags into material names:
  `texture_72_frame_0_flags_4102`. The MTL defines one material per texture,
  frame and flag set.
- Both compilers read them back and never merge faces with different flags
  into one batch. Water draws in the second pass, as in the game.
- No-collision faces are not collision candidates. They are left out of
  collision links and of the collision-query limits.
- Hidden + no-collision faces are dropped, because the game never uses them.
- The animated-texture header count is set, so animated textures run.
- Validators accept the carried flags, and refuse others and hidden +
  no-collision on drawn batches.
- Plain material names import exactly as before (flags 0), so existing projects
  and OBJs from other tools are unchanged.
- Full list and the flags that are not carried: `CUSTOM_TRACK_IMPORT.md`,
  "Batch flags".
- Stock round trip with flags: all 55 tracks still import.

Second test ROM, three more issues traced to the import (compiler version 3):
- **Whale Bay waterfall partly missing:** decal batches were sorted among the
  other first-pass batches, so some drew before the surface under them. Decals
  now follow every other first-pass batch, as in all 55 stock tracks.
- **Crescent Island "in water" on a beach:** a large cell held water at -2358
  and -2227; the game uses one water level per segment (the highest), so the
  beach between them was underwater. Layouts are now checked for this, and
  Automatic tries the stock grid (2,551 units here, 24 segments as in the
  original) and shifted origins until the levels are apart.
- **Central Area black screen areas:** the hub uses the game's void fill, which
  stock tracks bound with a segment flag (0x3C bit 2) around the sea. Imports
  wrote 0; once the sea kept its No collision flag, the void showed through.
  Imported segments now get the flag where they overlap flagged stock segments.
- Baselines from compiler versions 1 and 2 still load (structural checks).

Third test ROM (compiler version 4):
- **Whale Bay waterfall still partly missing:** the waterfall faces are drawn
  from both sides in the original (triangle flag 0x40); export and re-import
  lost that flag, so the game culled them when seen from behind. The exporter
  now names those faces `_twosided` and both compilers set the flag again. All
  55 stock tracks keep their double-sided area (5,263 faces in total).

Fourth test ROM (compiler version 5):
- **Whale Bay waterfall, the real cause:** the original draws Whale Bay's water
  with its wave system, which in single player replaces the stored water and
  draws after every see-through face. Imports had waves off, so the flat stored
  water and the waterfall painted over each other by segment order, giving the
  missing triangle (and a different water colour). Imports now keep waves on
  the original's wave grid: 22 of the 25 wave tracks keep every wave tile that
  has water. Whale Bay goes back to the original's 1,290-unit grid (53
  segments, 1,835 triangles, 301 drawn batches instead of 498).

Full import audit (compiler version 6). Every stock track was exported and
re-imported with defaults and compared with the original: header and texture
tables, per-texture/flag face area, each face's position, UVs, colour, alpha
and winding, batch order per pass, triangle flags, wave tiles, void flags,
water levels (which floor counts as underwater), animated-texture data, and
collision heights and surfaces sampled every 32 units with an exact
point-in-triangle test. Found and fixed:
- **Vertex alpha (14 tracks, 836 vertices):** faded-out surfaces came back
  opaque. The exporter now writes alpha, imports store it in vertex-alpha
  batches.
- **Translucent draw order (16 tracks):** batches were sorted by texture slot;
  they now keep the original order, so see-through faces blend as before.
- **Untextured geometry (models 8, 19, 44, 47):** got a texture and collision;
  it now stays untextured and passable, as in the original.
- **Animation sub-frame bit (models 33, 34, 52), pulsing lights (model 18),
  start frames (models 43, 44):** were dropped; now carried.
- **Dropped face pieces:** a clip folded by rounding dropped a whole piece
  (the Central Area's lavender shell lost 49,936 square units); the fold is
  now removed corner by corner.
- **UVs and colours of clipped points:** now taken from the source triangle's
  own mapping at the rounded point (model 51 had 23 faces off).
- **Wrongly flooded floor:** water batches could start on a high vertex of
  sloped water (model 10: 1.16M square units of floor treated as underwater),
  the stock grid origin came from a trimmed edge box (model 23: 1.44M), and
  large cells put a pool and dry ground far from it in one segment (models 29
  and 52: 3.1M and 1.0M; the check took that ground for lake bed). All now
  match the original.

What remains, all checked: two very stretched faces on model 39 have UVs
several texels off (16-unit faces spanning 2,000 texels; rounding a clip point
by a fraction of a unit moves the UV); 3 tracks have opaque-batch order cycles
in the original (opaque faces write depth, so order does not show); collision
points that differ are within one unit of an edge (clip points round to whole
units) or on near-vertical walls.

## Tiled UVs (M8)
On wrapping textures, whole texture repeats are removed per triangle before the
s10.5 range check. Ordinary tiling (U 0→100) now fits. Triangles that already
fit are stored unchanged, so baselines from older projects stay byte-identical.

## Smaller fixes
- **Cell-size retry (L11).** Automatic tries the next smaller cell size when a
  larger one puts segment boxes or collision grids beyond signed16.
- **Dropped faces (L12).** Triangles that collapse in coordinate rounding are
  dropped and counted. Clipping slivers too thin to triangulate are reported.
- **Notes (L14).** "Draw both sides" has a tooltip and doc note: it affects
  rendering only and collision stays one-sided. The preview reports OBJ vertex
  alpha, which needs Vertex alpha turned on in Materials.
- **Topology (L15).** Non-manifold edges, two-sided walls (duplicate faces with
  opposite winding), inconsistent winding and faces folded flat no longer refuse
  the import. Those edges collide as open edges (each face linked to itself),
  and the preview says how many.
  - The old 120-faces-per-cell limit is replaced by the exact collision-query
    bound: any 2×2 block of cells holds at most 495 faces (+4 segment markers
    ≤ 500 candidates).
  - **Dense cells.** When no cell size meets that rule, cells may hold up to
    2,000 faces (the densest stock segment holds 2,061). Collision queries are
    then checked the way the game filters them through each segment's 8×8
    grid: every query up to 456 units across must need at most 499 entries.
    All 55 stock tracks meet that envelope (worst: model 37, 473 entries).
    Meshes that fit the stricter rule compile byte-for-byte as before.
    Validation and geometry edits recheck dense layouts. A cell needing more
    than 255 opaque batches, seam helpers past the triangle bound, or a track
    past the game's 535,040-byte track memory makes Automatic try another size
    instead of failing.
  - **Triangle cap.** Dense layouts may store up to 10,000 triangles; the
    game's real limit is track memory, checked on every compile, validation
    and edit. Nothing in the game or the editor depends on 6,000. The cell
    rule keeps 6,000, otherwise it would prefer heavily clipped small-cell
    layouts (model 14: 6,710 triangles, 99.7% of track memory) over lighter
    dense ones (2,928 triangles).
  - Stock round trip (export each of the 55 stock tracks and re-import): all
    55 import. Every layout that compiled before still compiles byte for byte.
- **Compiler version (L16).** Project files record each import's compiler
  version (older projects: 1). Baselines from another compiler version get
  layout-independent checks instead of byte equality with today's output:
  - sizes and texture slots;
  - the protected header;
  - the batch, face and degenerate-face envelope;
  - both runtime builds;
  - the in-place inflater.

  Version 9 projects still hold single-segment imports only.

## Tests
`tests/test_track_import_phase3.py` and `tests/test_track_flags.py` (flags:
naming, both compilers, collision links, validation, hub round trip). Updated:
- `test_track_import.py`: non-manifold, duplicate and opposite-winding inputs
  now compile with notes.
- `test_track_segments.py`: the window-rule message.
