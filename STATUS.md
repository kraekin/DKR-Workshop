# Review fixes, Phase 3 of 15: track import (2026-12-19)

Branch `fixes-and-data-editors` (local, not pushed). Phase 0 (test hygiene)
is commit e2dff74, Phase 1 (core and export safety) is e847ada, Phase 2 (UI
and renderer) is b921466, and Phase 3 is the next commit. Details:
`docs/FIXES_2026_12_PHASE1.md`, `docs/FIXES_2026_12_PHASE2.md` and
`docs/FIXES_2026_12_PHASE3.md`.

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
  window.
- Projects record the compiler version, so baselines from older compilers
  load after layout-independent checks.

Stock round trip (export OBJ, re-import with Automatic): 24 of 55 stock
tracks import (3 before Phase 3): models 2, 5, 8, 12, 13, 15–19, 22, 25–28,
35, 36, 41, 43, 44, 46, 48–50. The other 31 exceed real game limits:
- 28 have cells too dense for one 500-entry collision query, even at the
  smallest cell size within the 127-segment cap;
- 3 (models 7, 14, 32) exceed 6,000 stored triangles once seam helpers are
  added.

Next: user in-game test of Phase 3, then Phase 4 (generic writers, ROM
growth, schema data editor).
