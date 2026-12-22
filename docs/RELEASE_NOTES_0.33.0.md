# DKR Workshop v0.33.0 — T.T. ghosts, solid objects and many fixes

This release adds a T.T. ghost editor, solid objects and props merged into
tracks, and fixes for 26 bugs found in a second review of the code.

## T.T. ghosts (Edit → T.T. Ghosts…)

- Watch T.T.'s 20 Time Trial runs on the track, and drag his path into a new shape.
- Change his time, and the time that unlocks him.
- Export and import runs as JSON or CSV.
- Import your own ghost from a Controller Pak file, for example to give a new track a ghost. This has only been tested with made-up files so far, not with one saved by the game.

## Solid objects

- **Merge into track** (Objects tab): a 3D prop becomes part of the track on export, solid with its real shape. It stays a normal object in your project.
- New object types can be solid, with the shape of their model.
- Flat, picture-style trees and plants can't be merged. They keep the simple solid post the game gives them.

## Fixes

- **Export:** edited tracks, models and clips no longer fail to export in rare cases.
- **Projects:** projects whose edits depend on each other can be saved. Values you just typed in the Audio Browser and Game Data are no longer lost or put in the wrong entry.
- **Undo:** it no longer gets stuck after you remove a new object type and add another.
- **Track and model import:** fixes for mirrored parts and constant animation keys in glTF, apostrophes and # in OBJ and MTL names, and 16-bit greyscale PNGs.
- **Audio:** imported songs repeat with the right bend, pedal and reverb, and keep their final-lap speed. Settings that would crash or silence the game are refused. Import a song or sound again to get its fixes.
- **Text:** a textbox page that would never close is refused, and unapplied text is kept.
- **Game Data:** nine racer portraits in the HUD list had the wrong name.
- Several windows now keep the right choice or entry selected.

## Projects

Projects from older versions still open. Projects with merged props can't be
opened in v0.31.0 or earlier.

Technical details are in `docs/FIXES_2026_12_PHASE9.md`,
`docs/FIXES_2026_12_PHASE16.md` and `STATUS.md`.
