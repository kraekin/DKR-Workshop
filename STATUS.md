# Review fixes, Phase 2 of 15: UI and renderer (2026-12-19)

Branch `fixes-and-data-editors` (local, not pushed). Phase 0 (test hygiene)
is commit e2dff74, Phase 1 (core and export safety) is e847ada, and Phase 2
is the next commit. Details: `docs/FIXES_2026_12_PHASE1.md` and
`docs/FIXES_2026_12_PHASE2.md`.

Phase 2 fixed: Esc, Close/Cancel and the close box ask before discarding a
Course Builder, Model Editor, Global Objects or Course Names draft; revert and
restore errors are shown; object panels refresh after a failed load; menu
Undo drops a half-typed value; viewport picks stay on the Tools tab; closed
dialogs are deleted; the viewport recovers from a render error on level
change; Ctrl on the centre handle snap-drags; cinematic preview keeps camera
speed and FOV, Fit keeps FOV, model previews scale fly speed; the viewport no
longer redraws while idle; import and rebuild workers always report back.

Next: user in-game and UI test of Phase 2, then Phase 3 (track import).
