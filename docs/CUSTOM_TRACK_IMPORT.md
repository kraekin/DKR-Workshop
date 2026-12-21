# Small custom-track import

This page documents the original v1.17.0 single-segment mode. v1.18.0 adds
Automatic and Spatial segments modes, larger meshes and per-material surfaces;
see [SEGMENTED_TRACK_IMPORT.md](SEGMENTED_TRACK_IMPORT.md) for the current workflow.
Single segment mode retains the bounds below.

Current track exchange (v1.25.5): suite exports XYZ at1/100 size; Blender
import/export Scale1; suite import multiplier100 restores game units before
rounding/collision. Offsets remain game units. Historical sample files below
are unchanged raw-coordinate assets and use explicit multiplier1.

For current Blender authoring/export instructions, use the
[Blender track guide](BLENDER_TRACK_GUIDE.md), including Automatic/Spatial
segmentation and custom MTL/PNG artwork.

v1.17.0 adds **Geometry → Import OBJ…**. Select a target level, open your OBJ,
choose the scale/XYZ offset and map each OBJ material to an existing texture
slot. The independent preview supports the usual RMB/WASD/F camera controls.
It can overlay existing objects and racing lines. Changing an option disables
Apply until **Build preview** succeeds again. Apply replaces the shared track
model as one undo step. Cancel and rejected imports preserve the current project.

Save a `.dkrproj` and use the normal edited-ROM exporter for your gameplay test.
The original ROM remains read-only. No ROM is created by opening/building the
preview. **Restore stock track** returns the complete model to its original ROM
state (geometry, materials and minimap settings) as one reversible operation.
The existing individual revert buttons return their respective fields to the
import baseline. Objects and other asset edits have their own history.

The user-requested local sample is in
`artifacts/samples/ancient-lake-test-track/ancient-lake-test-track.obj`, with a
README and rendered previews beside it. Select Ancient Lake, import the file,
and use Scale1, offsets0 and the default material mappings. Its 462-triangle road
follows the existing car checkpoint route and covers all eight starting spots.
Existing scenery/pickups and the minimap retain their stock placements/artwork.
The sample has passed compiler, floor-coverage, budget and native preview checks.
The user also completed a race on it in place of Ancient Lake with no reported
issues, completing the representative23B gameplay gate. The user subsequently
authorized23C, now implemented as described in the segmented import guide.
Its inherited surfaces are slot6 default/road (road and center stripe), slot0
grass (shoulders) and slot1 stone (walls). Tools → Materials → Textures lets you
change a slot’s surface independently of its image; all faces using that slot
share the new surface. Standard OBJ does not carry DKR surface codes.

## Preparing a mesh

- Y is up; compact OBJ coordinates are multiplied by100 by default. Game XYZ
  rounds to signed16 integers after scaling and game-space offsets. Scale
  and translate your mesh into the target level’s coordinate range. A useful
  first test is a small replacement road/platform near the existing start.
- Up to **499 triangles in one segment**. This guarantees every face fits the
  game’s 500-entry collision candidate array, including its segment marker.
  Use [segmented import](SEGMENTED_TRACK_IMPORT.md) for larger tracks.
- UTF-8 OBJ, at most 4 MiB and 20,000 input vertices. Positive and negative indices,
  vertex RGB/RGBA colors in 0..1, UVs and normals are read. Normals are recomputed
  for collision. Triangles and planar convex polygons work; triangulate concave,
  collinear or nonplanar polygons in your modeling application first.
- Shared edges should have consistent, opposite directed winding. Triangles that
  lose all area in coordinate rounding are dropped and counted. Edges shared by
  more than two faces, by a face and its back-to-back copy, by faces with the same
  winding or by faces folded flat collide as open edges; the preview reports how
  many. Road faces should face up. **Reverse face winding** reverses both render
  and collision orientation. **Draw both sides** changes rendering only:
  collision stays one-sided and uses the face’s own normal. Model a wall that
  needs collision on both sides as two faces.
- OBJ vertex colors are imported. Vertex alpha below 1 only shows in-game after
  **Vertex alpha** is turned on for those batches in Tools → Materials.
- UVs use OBJ’s V convention and convert to signed s10.5 texels using the assigned
  texture’s dimensions. On wrapping textures, whole repeats are removed per
  triangle, so ordinary tiling (U from 0 to 100) fits. A single triangle spanning
  more than about 2,000 texels, or tiling a clamped texture, is refused. Missing UVs receive a local
  dominant-axis projection per triangle; supply UVs for intentional artwork.
- `usemtl` names map to existing ROM texture slots. `slot_N` and the exporter’s
  `texture_ID_frame_N` names get suggested mappings. Review every mapping. When an
  exported `texture_ID_frame_N` material keeps its unchanged PNG (white Kd, d 1),
  the original texture is reused instead of re-encoded, and an edited PNG keeps
  the original slot’s driving surface.
- Animator and texture-scroll objects in levels using the track pick faces by
  batch number or texture slot. The **Controllers** tab lists them after Build
  preview: each is kept, retargeted onto faces with the texture it moved before,
  or removed (the default when nothing matches). The import and these object
  changes are one undo step.
  External MTL/PNG files are not imported here. Use the Texture & Sprite Browser
  to replace ROM artwork, and Tools → Materials for surfaces, UVs and colors.
  Group/object/smoothing names do not create segments.

## Retained data and alignment

Replacement affects every level referencing the target geometry ID; those levels
are listed before Apply and in the export report. Existing texture slots and
their driving surfaces remain available, even when a slot has no imported faces.
Current minimap settings and slot assignments survive importing.

Objects, player starts, checkpoints, AI paths, scripted animation paths, minimap
artwork and level settings keep their existing values. They are not automatically
retargeted to the new mesh. Use their editors to align them before racing.
The preview overlay helps assess placement; a valid mesh alone is not a playable
race. Static geometry is compiled. New animated wave geometry, segment-specific
water behaviors and larger segmented layouts need later compiler work. This
milestone replaces existing models; it does not add level IDs or save slots.

## Batch flags

The track exporter names each material after its texture, frame and batch
flags, for example `texture_72_frame_0_flags_4102`. The importer reads the
suffix back (Blender `.001` copy suffixes are ignored), so an exported stock
track keeps its invisible collision shells, decorations without collision,
water, decals, shadows and animated textures. Faces with different flags are
never merged into one batch. Plain material names import with no flags.

**Readable tags** (compiler version 7). Instead of a hex suffix, a material
name can end in one or more tags, in any order, before any `_flags_` suffix:
`lake_water`, `cliff_hidden_twosided`, `lava_anim_pingpong`.

| Tag | Flags |
|---|---|
| `_water` | Water (`2000`) |
| `_hidden`, `_collision`, `_collisiononly` | Hidden (`100`): collides but is not drawn |
| `_nocollide`, `_nocollision` | No collision (`200`) |
| `_decal`, `_noshadow`, `_cutout`, `_vertexalpha`, `_pulse` | `800`, `4000`, `10`, `8000000`, `40000` |
| `_anim`, `_animated` | Animated texture with the sub-frame bit (`10000` + `80000000`) |
| `_pingpong`, `_backwards` (`_reverse`), `_blink` | Animated, plus that mode (`2000000`, `4000000`, `800000`) |
| `_twosided` | Drawn from both sides (face flag `40`) |

Tags combine with a `_flags_` suffix (the bits are added) and are stripped
before texture-name matching, so `texture_72_frame_0_water` still matches
texture 72. A name that is only a tag word (`water`) is a plain name.

Faces drawn from both sides (triangle flag `40`, `BACKFACE_DRAW`: waterfalls,
fences, foliage) get a `_twosided` part before any flags suffix, for example
`texture_230_frame_0_twosided_flags_404000`. It is per face, so these faces
share batches with one-sided faces of the same texture. The game also leaves
them out of the void fill. **Draw both sides** in the import dialog still marks
every face.

| Flag | Meaning | On import |
|---|---|---|
| `100` | Hidden | Not drawn; still collides (collision shells) |
| `200` | No collision | Drawn; never a collision candidate, never linked to collidable faces |
| `100`+`200` | Hidden and no collision | Never used by the game: the faces are dropped |
| `2000` | Water | Drawn in the second (transparent) pass, as `render_level_segment` does |
| `800` | Decal | Drawn in the first pass even when translucent or water, after every other first-pass batch of its segment (as in all 55 stock tracks; a decal drawn earlier has no surface under it yet) |
| `10000` | Animated texture | Flip-book frames; the header count (0x1E) is set so `track_tex_anim` runs. The start frame comes from the `frame_M` part of the name (two stock tracks start mid-animation) |
| `80000000` | Animation sub-frame | Kept; `miscData` is stored as 0 (`track_tex_anim` keeps the sub-frame there; without the bit slow animations never advance) |
| `40000` | Pulsing lights | Kept only on tracks whose original uses it (the colours come from the level header's pulse data) |
| `4000` | No shadow | Kept |
| `1 2 4 8 10`, `80000`–`200000`, `400000`, `1000000`, `8000000` | AA, depth compare, semi-transparent, fog, cutout, object shading, wave height and wave grid reference, vertex alpha | Kept as stored |
| `800000`, `2000000`, `4000000` | Animation modes: random blink, ping-pong, backwards (`tex_animate_texture`) | Kept (bits 23 and 26 since compiler version 7) |

Not carried: bits that come from the texture (`material_set` ORs palette `20`,
clamp `40`/`80` and line swap `400` in from it), env-map `8000` and the
env-colour index (bits 28–30); no stock track batch uses those. Colour cycles
can be set after import in Materials → Effects, which checks the levels'
headers.

**Visibility.** The import dialog bakes segment visibility by default
(**Bake visibility**, see `docs/FIXES_2026_12_PHASE11.md`). The compiled
baseline keeps all segments visible; the baked rows are stored on top of it
as part of the same undo step, so the baseline stays reproducible.

**Vertex alpha.** Stock tracks fade surfaces out with a loader encoding: a
vertex with R = G = 1 holds its alpha in B, and the loader turns it into grey
`80` with that alpha and turns on vertex alpha (`8000000`) for its batch
(`generate_track`). The exporter writes the loaded colour and alpha (a fourth
colour value on `v` lines, only where alpha is below 1) and names the batch
with `8000000`. An import stores literal RGBA in a vertex-alpha batch, which
also gives clipped points between a faded and an opaque corner their blended
colour.

**Untextured faces.** Materials named `untextured` (as the exporter names
batches with no texture) stay untextured: drawn in vertex colour only, and
never hit by collision, since the game takes the surface type from the
texture. The import dialog offers **No texture (vertex colours, no collision)**
for any material.

**Draw order.** Batches keep the order their materials appear in (the exporter
writes one group per original segment, in batch order; a topological sort over
those orders gives one order for every cell). See-through faces do not write
depth, so this keeps them blending as in the original. A material that is
named nowhere else draws after the others of its pass.

**One water level per segment.** The game takes a segment's water level from
the highest first vertex of its Water batches (`func_8002C71C`) and applies it
to the whole segment (`get_level_segment_waves`). Water at two heights in one
segment therefore misbehaves: dry floor below the level counts as underwater,
and the other water floats at the wrong height or not at all. The segmented
compiler checks every layout for this (`false_water`): floor more than 10
units below its segment's level counts as wrongly flooded unless water lies
above it within 160 units (lake beds and shores). Floor the original itself
treats that way, at about the same level, is accepted (stock models 10 and 29
have some). When a layout mixes levels, Automatic tries the stock track's own
segment grid (most common box width, within 3 units, on the most common box
corner: Crescent Island 2,551 units), then shifted grid origins at the same
size, then smaller cells, and keeps the layout with the least affected area. If
none separates them, the preview says so. A one-unit strip (20,000 square units
in total) is tolerated.

Because the level is the highest *first* vertex of the Water batches, the
compiler also picks each Water batch's first vertex: the original segment's
level when its water is in the cell, else the first Water batch's own level,
with every other Water batch starting at or below it. Without this, a sloped
river split into two batches (model 10: -115 to -21, level -112) could start a
batch at -30 and flood the floor beside it.

**Waves.** 25 stock tracks (Whale Bay, Crescent Island, the Central Area
and others) use the game's wave system. In single player, the game skips the
Water batches of wave segments (segment byte 0x2B, `hasWaves`) near the camera
and draws its own animated surface after every other see-through face. Without
it, flat water and see-through faces such as waterfalls paint over each other
by segment order, because see-through faces do not write depth. The game maps
each segment to one wave tile, sized from the box of the first segment holding
a Water batch with flag `1000000`, at the height of its last Water batch with
`400000`. Automatic therefore tries the original's wave grid first (Whale Bay:
1,290 units). On that grid, segments whose original tile had waves and that
hold water get `hasWaves`, and the reference segment gets a box of exactly one
cell so the game's tiles match the cells. Model 43 cannot keep waves (its wave
tiles are 2,388 × 2,393 units, not square); the preview says so, and its water
is drawn flat. Models 4 and 50 drop one or two wave tiles that hold no water.

**Void segments.** Levels with `useVoid` (most of them, the hub included) fill
whatever a slice 250 units ahead of the camera does not cross with collidable
geometry or a segment flagged in byte 0x3C (bit 2). Stock tracks flag the
segments around their seas, which have no collision. An imported segment gets
the flag when its box overlaps a flagged stock segment, so the void never covers
more than in the original.

## Compiler and validation

All formats come from the local matching decomp:

| Data | Source / emitted form |
|---|---|
| Header/segment | `include/structs.h`:76 /68 bytes, big endian |
| Vertices/faces/batches |10 /16 /12 bytes; max24 vertices and16 faces per batch (local `buildModelBatch.cpp`; original Rev1 assets) |
| Collision facets |8-byte base/neighbor rows, welded by quantized XYZ across batches/colors/materials |
| Collision candidate bound | `src/collision.h:7`, `src/hasm/collision.c:120–178`:499 faces +1 marker |
| Visibility/BSP | Self bit1, zero BSP nodes; `src/tracks.c:1741–1764` explicitly supports one segment |
| Runtime dependencies | `src/tracks.c:2832–3222`: grid masks, base/edge planes, reciprocal bit15 and aligned allocations |
| Track heap/compression |0x82A00 bytes; production Rare gzip compressor and source inflater overlap audit |

The compiler groups opaque batches before translucent batches, retains real
texture slots, and writes a zero-padded canonical layout with runtime members
zeroed. Bounds contain the original level envelope plus imported geometry and
vertical margin, checked against signed16 grid overflow. Batch flags come from
`_flags_<hex>` material-name suffixes (see "Batch flags" below); plain names give
flags 0. Shared edges use neighboring face ordinals; boundary
edges use their own face. Runtime loading builds the planes and grid from these
records. Folded edges that collapse a bisector are refused.

Apply checks the combined project’s actual compressed ROM layout before changing
history. Export uses the existing bounded assembler, unchanged-asset preservation,
N64 checksums and atomic file publication. v9 projects store original asset hashes,
an independently validated compiler baseline and current fixed-topology edits;
reopening does not depend on the OBJ file. See [PROJECT_FORMAT.md](PROJECT_FORMAT.md).

Automated verification covers parsing/refusals, all 55 original target templates,
499-face batching, slopes/closed surfaces, collision-plane containment and
reciprocal edges, canonical tamper rejection, edit/history/project coexistence,
ROM budget failures, in-memory ROM/OBJ output and untouched assets. Native checks
cover the actual dialog, its separate GL preview, cancellation, failure, Apply,
topology/GPU refresh, numeric geometry edits, project reopen and stock restore.
The user completed the representative single-segment gameplay gate. The larger
segmented compiler has its own collision, camera, race and performance review.
