# Phase 1 fixes: core and export safety (2026-12)

Fixes from `DKR_Workshop_Review.md` (high H1, medium M1–M3, low L1–L10, L13, L27–L30, L33).
Decomp references are to the local `research/Diddy-Kong-Racing` checkout.

## Textures (H1)
`load_texture` inflates in place: it DMAs the compressed asset to the end of the
`decoded + 32` allocation (`textures_sprites.c:508-521`). Recompressed edits that
compress poorly could start before the allocation or overrun the output. Every
repack is now checked with `texture_inplace_error` (the same model as
`audit_inplace_rare`, including the 16-byte tail the game allocates for display
lists). A texture that fails is stored uncompressed (header byte 0x1D = 0), which
the loader supports, and the export report says "Stored uncompressed". All 2,324
stock textures pass the check when repacked.

## Objects
- **Door rotation (M1).** A door's `openRotation` is an absolute yaw
  (`object_functions.c:3528`). Rotating a door now turns the low six bits of
  `openRotation` with `closedRotation`.
- **Shared door/trigger/balloon IDs (M2).** Doors (`doorID`), triggers (`index`) and
  golden balloons (`balloonID`) register in one unchecked 16-slot table
  (`objects.c:261`, `:1028`) and use the saved course flag `0x10000 << ID`. Edits
  outside −1..15 are refused. Duplicate IDs within a level (both object maps) are an
  export warning. Adding or duplicating these objects picks the next unused ID.
- **AI nodes and weapon balloons (L3).** More than 128 AI nodes with IDs below 128
  is an export error (`objects.c:7341`); copies get a free node ID. `balloonType`
  is limited to the balloon's model count (`object_functions.c:4674`).
- **Empty checkpoint sets (M3).** If a level's header selects a checkpoint set that
  had main checkpoints and now has none, the export report warns.
- **Delete warnings (L6).** Deleting now lists ramp-switch ↔ bridge timer links,
  world key ↔ door `keyID` links and shared door/trigger/balloon IDs.
- **Lane order (L5).** The "lane offsets cross their numeric order" warning is gone;
  the game has no such rule (765 of 1,256 stock checkpoints tripped it).
- **Preview angles (L4).** The laser gun uses 256 units per turn; the lens flare uses
  a raw 16-bit angle. The character flag's `<< 10` matches the default 64.
- **Extracted decomp assets (L2).** `_gltf_map` resolves `Enum:`, `AssetId:` and
  `Object` hints written as names by `cStructGltfHelper.cpp`, and restores the −1
  values the extractor omits.

## Models (L1)
Vertex edits and OBJ position imports that move geometry outside the collision reach
(ObjectModel 0x3C) now widen it, as the topology rebuild already did.

## Tracks
- **Material/minimap-only edits (L7)** now run the compressed-stream staging check and
  the runtime heap estimate at export.
- **Vertex-alpha marker (L8).** Painting R=1, G=1 is refused unless the vertex already
  carries the marker (`tracks.c:2909`).
- **Minimap rotation (L9)** is limited to 0–359.
- **Texture clamping (L10).** Only power-of-two sizes from 1 to 64 wrap; 128 clamps
  (`textures_sprites.c:1477`).
- **Folded edges (L13).** Stock vertex moves are refused if they newly create a
  degenerate collision bisector, as imports are.

## Pipeline
- Saves `fsync` before the atomic swap (L27).
- Deferred cell edits restart their timer after an exception (L28).
- Undo history is capped at 256 MiB (`EditSession.history_budget`); the oldest steps
  are dropped first (L29).
- Bytes freed when assets shrink are refilled with the ROM's padding byte (L30).
- The saved/current comparison reports decoded size changes and one-sided custom
  assets instead of raising, and summarises long byte runs (L33).
- Export reports carry warnings as well as errors.
