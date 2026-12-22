# Phase 15 of 15: importing and editing audio (2026-12-21)

The **Audio Browser** (Edit → Audio Browser…) now changes the game's audio as
well as playing it. Every change is one undo step, can be heard before a ROM is
saved, and is stored in the project. Data layout: `FIXES_2026_12_PHASE14.md`.

## What can be changed

- **Songs:** import a MIDI file as a new song or over an existing one, set
  volume, starting tempo and reverb, and use a song in a level.
- **Instruments:** replace, add or remove samples from WAV files; change key
  ranges, tuning, volume, pan, fades and bend range; fill unused slots.
- **Sound effects and stored sounds:** replace or add from WAV; change volume,
  pitch, range, priority, fades and the sound started along with one.
- **Engines:** all values of the 30 vehicle and character rows.
- **Reverb:** the five delays that all songs share.

## Writing (`src/core/audio_build.py`, `audio_edit.py`, `session_audio.py`)

- Only changed parts of section 39 are rebuilt. The result is read back and
  must equal the edited audio, or the edit is refused. Without edits both
  sections stay byte-identical.
- Limits: 255 songs, 128 instruments, 1,023 sounds and 1,023 sound effects.
  An instrument's samples must be in key order without overlap, because the
  game finds them by binary search.
- The game counts sound effects from the table's size, so its padding stays
  below one 10-byte row.
- Projects with audio edits are version 21 and store only what changed.

## Memory

Samples stay in the ROM and are read as they play. Three things are kept in
main memory all the time (`audio.c: audio_init`): the bank descriptions, the
tables, and two buffers as long as the longest song. That is 141,988 B in the
original game. Snapshots captured earlier for this project had at least 363,136
B free. The export report warns above 48 KiB of growth and refuses more than
128 KiB. Rebuilt banks are smaller than the original ones, so small edits
usually lower the total.

The synthesizer's separate 170 KB heap (`AUDIO_HEAP_SIZE`) holds voices and
delay lines, not banks or songs, so its use does not change. That is why the
reverb must keep its length.

## WAV (`src/core/audio_encode.py`)

- Reads 8, 16, 24 and 32-bit and float WAV, mixes to mono, and resamples to
  22,050 Hz or lower. Loop points and the recorded note come from the file if
  it has them. Longest recording: 60 seconds.
- Compressed to the game's 4-bit format with codebooks made for each sample.
  Encoding takes about as long as the recording lasts.
- The console plays a sample at most one octave above its stored speed. The
  import windows say how high a sample reaches and count notes that are too
  high.

## MIDI (`src/core/audio_midi.py`)

- Reads type 0 and 1 files with any division in beats. Suggests a game instrument
  for each General MIDI program and the game's kit (116) for drums; every part
  can be changed, transposed, made louder or left out.
- Loops: `loopStart`/`loopEnd` markers, the whole song, a range of bars, or once.
- Files exported by the Audio Browser are recognised and keep their instruments.
- Use in a level also switches on all 16 of the level's music channels. In
  Central Area, placed objects fade song 20's channels as racers drive around,
  so a new song there should use a new ID.

## Playing songs as in the game

Levels limit how many notes sound at once (18 almost everywhere; the player
itself allows 24), and Boulder Canyon and Central Area switch channels off.
Play, Export WAV and Export everything now use the settings of the first level
with the song unless another choice is made. Before, songs opened with all
channels and 24 notes, which the game never does in a race. Listen in the MIDI
import uses 18.

## Bugs found while testing

- A ROM whose only edits were audio came out unchanged.
- An added sound effect was refused because of the table's padding.
- Lists were rebuilt while Qt was still changing the selected row, which could
  crash. Rows are now updated in place.
- Imported notes held across the loop point were cut off there.
- Cancelling Export everything (Phase 14) could leave the button stuck on Cancel.
- MIDI export (Phase 14) wrote the wrong loop points for five songs whose
  channels loop at different lengths.

## Checks

- Every song with notes, exported to MIDI and imported again, gives the same
  notes, ends and loop.
- One edit of every kind is exported and read back equal, with the game program
  and all other sections unchanged.
- Imported WAV tones play at the right pitch at three sample rates.
- Damaged WAV, MIDI and project files are refused without a crash.
- Tests: `tests/test_phase15_audio.py`.
- Test ROM: `artifacts/phase15-test/DKR_phase15_audio.z64` (CHECKLIST.md).
- Not checked: the packaged Windows EXE. Engine sounds cannot be played in the
  editor.
