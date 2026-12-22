# AGENTS.md — working on DKR Workshop

DKR Workshop is a desktop editor for **Diddy Kong Racing** (N64, USA Rev 1):
Python, PySide6 and OpenGL 3.3. This file holds the rules that apply to every
task. Current work is in [STATUS.md](STATUS.md). The original roadmap and the
per-version records that used to be here are in
[docs/AGENTS_HISTORY.md](docs/AGENTS_HISTORY.md); they are history, not instructions.

## Rules

1. **Git.** Commit locally, one commit per phase or fix. Push only when the user
   asks; one push does not authorize the next.
2. **Never commit** ROMs, extracted game data, `artifacts/`, `research/`,
   projects (`*.dkrproj`) or personal files.
3. **One phase at a time.** Finish it, update STATUS.md, then stop for the
   user's in-game test. Deferred work waits until the user picks it.
4. **Testing in game is the user's job.** Never launch an emulator. Give each
   phase a test ROM and a `CHECKLIST.md` in `artifacts/phaseN-test/`.
5. **Don't touch the user's open editors** or their unsaved work, their OBJ
   files or the original ROM.
6. **Assets only.** The game program is never patched; everything before the
   asset table stays byte-identical, apart from the header checksums.
7. **Don't guess formats.** Look them up in the decompilation (below), and
   record offsets and limits with their source in `docs/`.

## Reference material

- **Decompilation:** `research/Diddy-Kong-Racing`, or the folder in `DKR_DECOMP`.
  USA Rev 1 is `us.v80` (SHA-1 `6d96743d46f8c0cd0edb0ec5600b003c89b93755`).
  Start with `include/structs.h`, `include/level_object_entries.h`,
  `include/f3ddkr.h` and `src/`. `tools/dkr_assets_tool_extract.json` has the
  asset order. Don't use the USA 1.0 (`us.v77`) table at `0xECB60`.
- **Formats already worked out:** [docs/FORMAT_REFERENCE.md](docs/FORMAT_REFERENCE.md),
  [docs/PROJECT_FORMAT.md](docs/PROJECT_FORMAT.md) and `docs/FIXES_2026_12_PHASE*.md`.

## Code layout

| Folder | Contents | Rule |
| --- | --- | --- |
| `src/core/` | Parsers, editing, export | No Qt or OpenGL imports; testable without a window |
| `src/renderer/` | OpenGL viewport, camera, meshes | |
| `src/ui/` | Qt windows, docks and dialogs | |
| `tests/` | pytest | |

All application code goes in `src/`; no second package or module aliases.

- `core/editing.py`: `EditSession` owns the edits and the undo history. Its
  methods for one kind of data are in `core/session_objects.py`,
  `session_tracks.py`, `session_images.py`, `session_models.py` and
  `session_types.py`, which it inherits. Put new edits in the matching file, or
  a new module; don't grow `editing.py`
  ([why and how it was split](docs/EDITING_SPLIT_PLAN.md)).
- `core/edit_changes.py` and `core/edit_history.py`: undo records, and how each
  is undone, redone and selected. A new kind of change needs an entry in both,
  and its data in `EditSession._signature`.
- `core/export_builder.py`: builds each ROM section and the report.
  `core/rom_writer.py`: ROM assembly, checksums and safe file writes.
- `core/edited_rom.py`: the original ROM with the edits on top, for loaders.
- `core/project_io.py`: the project file. Older versions must keep loading; new
  data gets a new version, written only when a project uses it.
- `core/tt_ghosts.py`, `renderer/ghost_overlay.py`, `ui/ghost_window.py`: T.T. ghosts
- `core/prop_merge.py`, `session_merges.py`: props merged into tracks on export
  ([rules](docs/FIXES_2026_12_PHASE16.md)). Always starts from the unmerged track.
- `core/section_writer.py`: shared table rebuilds. Use it for new sections.
- `core/export_report.py`: ROM budget and change report.
- `core/audio_bank.py`, `audio_sequence.py`, `audio_synth.py`: audio data, songs
  and the preview player ([layout](docs/FIXES_2026_12_PHASE14.md)).
- `core/audio_edit.py`, `audio_build.py`, `audio_encode.py`, `audio_midi.py`,
  `session_audio.py`: audio edits and limits, section writer, WAV and MIDI import
  ([rules](docs/FIXES_2026_12_PHASE15.md)).

## Format essentials

- The asset table is at `0xED0E0` and assets start at `0xED1B0`. Data is
  big-endian; `.v64`/`.n64` files are converted when loaded.
- Rare gzip: little-endian u32 size, byte `0x09`, then raw DEFLATE. Compressed
  textures have a 0x20-byte header first. The game unpacks **in place**, so
  check new streams with `compression.audit_inplace_rare`.
- Vertex: 10 bytes (`>hhhBBBB`). Triangle: 16 bytes (`>BBBBhhhhhh`, signed s10.5 UVs).
- Draw batches: at most 24 vertices and 16 triangles.
- OBJ and glTF files use 1 unit = 100 game units.

## Every new writer needs

- Offsets and limits checked against the decompilation; unknown bytes kept.
- Refusal, with a reason, of values the game cannot handle.
- Undo and redo as one step, and a project save/load round trip.
- An unedited export identical to the original ROM, and untouched assets
  byte-identical after an edit.
- Data that only fits together (a mesh and its clips, for example) changed together.

## Commands

```powershell
python -m src.main
python -m src.main --smoke-test
python -m pytest -q
```

- Tests need the original ROM in the project folder; those that use it are
  skipped without one. Set `QT_QPA_PLATFORM=offscreen` to run without windows.
- The full suite takes about nine minutes in one process. Running test files in
  parallel processes is much faster; give each its own `--basetemp`.
- GitHub runs the tests that need no ROM on every push
  (`.github/workflows/tests.yml`). The ROM must never go there, so run the full
  suite locally.
- Set `PYTHONUTF8=1` for scripts that read or rewrite source files on Windows.
- Before finishing a phase: full suite and smoke test pass, STATUS.md updated.
