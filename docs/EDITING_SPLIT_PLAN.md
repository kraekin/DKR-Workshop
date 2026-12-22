# Plan: splitting `src/core/editing.py`

**Steps 1-4 are done (2026-12-21); steps 5-8 are not started.** The file went from 3,110 to 2,359 lines.
Names used by several of the new modules went into a small extra one, `edit_common.py`.

The reasons below describe the file before the split.

## Why

- `EditSession` holds every kind of edit: objects, tracks, textures, clips, new types, history, export and saving.
- `_prepare_export` is one 248-line method covering every section.
- A new kind of change must be added to three separate `isinstance` chains (undo, redo and focus) and to
  `_signature`. Missing one is easy, and shows up only when that path runs.

## What stays the same

- `EditSession` stays the one public class, with the same methods. About 100 files import from
  `src.core.editing`, so every moved name is still importable from there.
- No behaviour, project format or ROM output changes. Bugs found on the way get their own commits.

## Steps

One commit each. The project works after every step, so it can stop at any point.

| Step | Moves | To | About |
| --- | --- | --- | --- |
| 1 | Change records, `_change_size` | `edit_changes.py` | 150 lines |
| 1 | Checksums, ROM assembly, atomic writes, compression helpers | `rom_writer.py` | 110 lines |
| 2 | `EditedRom` | `edited_rom.py` | 75 lines |
| 3 | `_prepare_export` (one function per section group), `_level_checks`, texture/sprite change text | `export_builder.py` | 310 lines |
| 4 | Undo, redo and focus: one table entry per change type instead of three chains | `edit_history.py` | 130 lines |
| 5 | New models and animation clips | `session_models.py` | 330 lines |
| 5 | New object types | `session_types.py` | 150 lines |
| 6 | Textures, sprites and image lists | `session_images.py` | 380 lines |
| 7 | Track import, materials, geometry, visibility, minimap | `session_tracks.py` | 330 lines |
| 8 | Object maps, groups, dragging, structure edits | `session_objects.py` | 400 lines |

That leaves roughly 750 lines in `editing.py`: state, the signature, generic asset and section edits, and saving.

Steps 1-4 are plain functions and classes, like `model_editing.py` and `project_io.py`. Steps 5-8 are mixin
classes that `EditSession` inherits. Mixins make the files manageable but still share one set of state; separate
objects would be cleaner, but would mean changing callers and tests that use session internals. That can follow
later for one area at a time, if it proves worthwhile.

`edited_rom.py` and `export_builder.py` need the session only for type hints, so they import it under
`TYPE_CHECKING` to avoid circular imports.

## Order

- **Steps 1-4 before Phase 14.** They are the simplest and remove the easiest places to make mistakes.
- **Steps 5-8 before Phase 15.** Phase 14 only reads audio. Phase 15 adds audio editing, which should start as its
  own module rather than grow this file again.

## Checks after each step

1. Full test suite and smoke test.
2. For every project in `artifacts/`: the exported ROM's SHA-1 and the export report match those from before the split.
3. Undo everything in a session that uses each change type: the ROM equals the original.
4. The moved code is the same code: review with `git diff --color-moved`.

For steps 1-4, checks 2 and 3 matched the original after every step: 11 projects, and an undo/redo run over all
12 kinds of change.
