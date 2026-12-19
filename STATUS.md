# Review fixes, Phase 1 of 15: core and export safety (2026-12-19)

Branch `fixes-and-data-editors` (local, not pushed). Phase 0 (test hygiene)
is commit e2dff74; Phase 1 is the next commit. Details:
`docs/FIXES_2026_12_PHASE1.md`.

Fixed: texture in-place inflate safety with an uncompressed fallback; door
open angle follows rotation; door/trigger/golden-balloon IDs limited to
−1..15, duplicates warned and new copies given free IDs; AI node (128) and
weapon-balloon type limits; empty checkpoint-set warning; model collision
reach grows with vertex edits; extracted-decomp hint names resolved; preview
yaw for laser guns and lens flares; false lane-order warning removed; delete
warnings for bridge timers, keys and shared IDs; material/minimap export
checks; vertex-alpha marker guard; minimap rotation 0–359; 128 px clamping;
folded-edge check; save fsync; deferred-edit restart; 256 MiB undo cap;
padding refill; comparison fixes.

Next: user in-game test of Phase 1, then Phase 2 (UI and renderer fixes).
