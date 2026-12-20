# Phase 4 of 15: shared writers, ROM growth, Game Data window (2026-12-20)

Phase 4 adds what the data editors in Phases 5–15 build on. It changes no game
data by itself: with no edits, export is still byte-identical to the original.

## Shared table rebuild

`src/core/section_writer.py` `rebuild_indexed` rebuilds an index table and its
data section from replaced and appended entries. It keeps every unchanged entry
byte for byte, keeps the table terminator and tail and the data-section tail,
writes offsets in the table's unit (32-bit words for MISC, `get_misc_asset`),
and re-parses the result before returning it. Appending grows the table by one
word per entry and re-pads it to 16 bytes.

The object-map, track-model, texture/sprite, object-art and course-name writers
now all use it, replacing five near-identical loops. Their output is unchanged
(the existing export tests pass, and every plain table in the ROM rebuilds to
identical bytes).

`AssetType` now names all 50 master sections. `TABLE_UNITS` records that MISC
offsets are words, and `RomImage.index_table` always returns byte spans.

## Generic data-section writers

A section becomes editable by registering a `SectionSpec`:

| Kind | Meaning | Written by |
|---|---|---|
| `fixed` | Indexed entries that keep their size | In place at the entry's span |
| `indexed` | Indexed entries that may change size or be appended | `rebuild_indexed` |
| `record` | A section without an index table, edited as one entry | The whole section is replaced (same size) |

Each spec has a validator the session runs before installing an edit, when a
project loads and again at export, plus an optional append validator and limit.
Edits are stored with the other asset overlays, so undo/redo, dirty state, the
export report and the in-place read view (`EditedRom`) work the same way as for
every other asset. No section is registered yet; Phase 5 registers MISC.

## Project format 16

Version 16 adds three optional keys, and older projects (v1–15) still load:

- `section_edits`: `{section, index, base_sha1, data}` per changed entry of a
  registered section. `base_sha1` must match the original entry; `data` is hex.
- `section_appends`: `{section, entries: [hex, …]}` per section with new entries.
- `rom_size`: the exported ROM size when it is not the original 12 MiB.

Unregistered sections, duplicate rows, a wrong base, bad hex, too many appended
entries, an unsupported size and any of these keys in a version below 16 are
refused. A project uses version 16 only when it holds one of them.

## ROM growth (opt-in)

Exports can be 12, 16 or 32 MiB. Growing only adds 0xFF padding after the
original end of the file: the boot code, the checksummed first megabyte and the
asset table stay where they are, and the game finds every section through that
table (`asset_loading.c`), so no code depends on the ROM size. The checksums are
recalculated as for any export.

- The export report shows the size and, when only space blocks an export, the
  smallest size that fits.
- Saving a ROM or patch that needs more space offers to grow it; File → ROM Size
  chooses the size directly. The status bar shows "Needs a 16 MiB ROM" when
  that is the only problem.
- BPS and xdelta patches carry the new size. A 2 MiB growth test produces a
  patch well under 1 MiB, since the added padding copies from the original's.
- A non-padding byte after the original assets would stop growth (none exists in
  USA Rev 1).

## Game Data window (Edit → Game Data…)

Lists every data section except plain index tables (which are browsed through
the section they index). Sections with a writer are marked Editable.

- Entries with a registered layout (`src/core/data_schema.py`) open as a table:
  one row per record, one column per field, with the field's range, type,
  offset and decomp source in the column tooltip. Enum fields edit with a list.
  Each cell edit is one undoable step; changed cells are bold with the original
  value in their tooltip. Revert entry restores the original bytes.
- Everything else shows as read-only hex (the first 64 KiB of large entries),
  with its size and ROM location.
- Layout fields check type, range, enum values and fixed-point steps.
  `make_validator` uses the same checks for export, only for changed fields, so
  values the original game already stores are never refused. Entries without a
  layout in an editable section cannot change.

## Tests

`tests/test_section_writer.py` (rebuilds, writer kinds, undo, v16 projects and
refusals, growth, patches) and `tests/test_data_editor.py` (field conversion and
checks, validators, the window in read-only and table modes). The main-window
menu, ROM Size dialog, growth prompt and closing the window on a new session
were checked off-screen.
