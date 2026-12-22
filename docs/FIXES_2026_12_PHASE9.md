# Phase 9: T.T. ghosts

Edit → **T.T. Ghosts…** shows the 20 runs T.T. drives in Time Trial, draws the
selected one in the track view and edits it. Sections 48 (table) and 49 (data).

## Data (`src/core/tt_ghosts.py`)

- Table rows are 8 bytes: level, vehicle, two padding bytes, offset. The row
  after the last ghost starts with 0xFF and holds the end offset (objects.c:6856).
- A ghost is an 8-byte header (level, vehicle, character, unknown, finish time in
  1/60 s, node count) and 12 bytes per node: X, Y, Z, roll, pitch, yaw. A node is
  recorded every half second (racer.c:8405) and the runs go on 19 to 94 nodes
  after the finish.
- Registered as a `blocks` section like menu and game text, so undo, projects
  (version 16 `section_edits`) and the export report needed no new code. The table
  is rebuilt from the headers; unedited ghosts and the bytes after their last node
  stay as they are.
- The character byte does nothing: the ghost is always T.T.

T.T. appears when the player's best course time is at least as fast as the unlock
time (MISC 24, by position in the MISC 28 track list), in the track's default
vehicle. The report and the window warn when a ghost can't appear, ends before its
finish time, is not faster than its own unlock time, or belongs to a rebuilt track
but still drives the original route.

Limits: 4 nodes at least, 9:06 at most (the finish time is a signed 16-bit number).
The game gives a staff ghost as much memory as it needs, so the player's limit of
360 nodes does not apply.

## Editing

- Playback follows `timetrial_ghost_read`: Catmull-Rom positions, straight-line
  angles, gone from the second-last node on.
- **T.T.'s time** drives the same line faster or slower, or only changes the time
  to beat when "Drive faster or slower to match" is off.
- Nodes are dragged in the track view or typed in the table. Neighbours follow,
  less with distance, and T.T. turns with the path.
- Runs are exported and imported as JSON or CSV.
- A Controller Pak file (`.mpk`, `.pak`, `.n64`) from an emulator can be imported
  too: race the track yourself, save the ghost, and use it as T.T.'s run. This is the
  practical way to give a new track a ghost. The reader follows save_data.c and is
  tested with made-up pak files, not yet with one written by the game.
- `renderer/ghost_overlay.py` draws the run; `ui/ghost_window.py` is the window.
  The car preview has no wheels, because the game adds those separately.

## Also fixed

- Edited tracks, models and clips whose compressed data ended exactly on a 16-byte
  boundary could not be exported (`rom_writer.compress_asset`).
- The Audio Browser did not close with Esc or its close box.

Test ROM: `artifacts/phase9-test/DKR_phase9_ghosts.z64` (CHECKLIST.md).
