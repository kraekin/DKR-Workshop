# Phase 2 fixes: UI and renderer (2026-12)

Fixes from `DKR_Workshop_Review.md` (medium M4, low L17–L26).

## Draft editors (M4)
Course Builder, the Model Editor, Global Object Properties and Course Names keep
an unapplied draft. Pressing Esc in one of their fields, the Close/Cancel button
or the window close box now asks before the draft is thrown away. With no draft
they close at once. The shared behaviour lives in `src/ui/draft_guard.py`
(`DraftDialog`); code that calls `reject()` directly still closes without asking.
Course Builder counts as having a draft when its current state differs from the
state it opened with (undoing back to the start clears it).

## Main window
- **Revert errors (L17).** Revert selected object, Revert minimap, Revert
  geometry, Revert materials and Restore original track show a warning when the
  session refuses, instead of failing silently.
- **Stale panels (L22).** When track geometry, objects or sprites fail to load,
  or a new ROM/project is opened, the Placement and Routes panels and the
  duplicate/delete actions are refreshed, so they no longer point at the previous
  level's object.
- **Menu Undo with an open editor (L24).** Undo/Redo now drop a half-typed value
  in an open table cell or spin box, then undo the last committed edit. Before,
  they committed the typed value and undid that instead.
- **Tools tab (L20).** Picking an object in the viewport no longer switches the
  inspector from the Tools tab (Placement, Routes, Minimap, Cinematics) to
  Objects, so Routes lane dragging stays active.
- **Dialog leaks (L21).** The stock rebuild, export report, project comparison and
  graphics dialogs are deleted after closing.

## Viewport and camera
- **Render errors (L18).** After a rendering exception, opening another level,
  ROM or project clears the error and restarts the viewport.
- **Ctrl on the centre handle (L19).** Ctrl-dragging the white centre handle
  starts a view-plane drag that snaps to Step, as the tooltip says. Ctrl-clicking
  anywhere else still toggles selection.
- **Camera (L23).** Camera speed and FOV changed during a cinematic camera
  preview are kept when the preview is released. Fit (F) keeps the current FOV.
  The Model Editor and object palette previews scale fly speed to the model size.
- **Idle redraw (L26).** The viewport no longer repaints at 60 FPS while idle;
  it redraws on changes, while flying with WASD/QE, and during animation
  playback. The status bar shows "Idle" instead of a frame rate. The smoke test
  checks that an idle viewport stops drawing and benchmarks with continuous
  redraw switched on.

## Workers (L25)
The track import and stock rebuild workers catch any exception, log it, and
report the failure, so the dialog never stays on "Verifying…".

## Tests
`tests/test_ui_review_fixes.py` covers each item above headlessly.
