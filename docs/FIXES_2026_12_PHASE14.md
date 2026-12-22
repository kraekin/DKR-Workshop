# Phase 14 of 15: listening to and exporting audio (2026-12-21)

Phase 14 adds the **Audio Browser** (Edit → Audio Browser…): the game's songs,
instruments and sound effects can be played in the editor and exported as WAV
or MIDI. It only reads audio; no ROM byte changes. Importing audio is Phase 15.
The rules below come from the code that reads the data (`audio.c`,
`audiosfx.c`, `audiomgr.c`, `audio_vehicle.h`, and libultra's `csplayer.c`,
`seqplayer.c`, `cseq.c`, `env.c`, `reverb.c`).

## Data (`src/core/audio_bank.py`)

Section 38 has 13 offsets into section 39:

| Range | Contents |
| --- | --- |
| 0 to `[0]`, `[0]` to `[1]` | Music bank (128 instruments, 297 sounds) and its samples |
| `[1]` to `[2]`, `[2]` to `[3]` | Sound-effect bank (one instrument, 784 sounds) and its samples |
| `[3]` to `[4]` | u32 count, then the sounds' names |
| `[4]` to `[5]` | 66 songs (`S1` file: offset and length each) |
| `[5]` to `[6]` | Song volume, tempo (0: the song's own), reverb: 3 bytes each |
| `[6]` to `[7]` | Sound effect table: 640 × 10 bytes (sound, volume, minimum volume, pitch %, range, priority) |
| `[7]` to `[8]` | Engine sounds: 30 × 0x4C bytes (vehicle × 10 + character) |
| `[8]` to `[9]` | Music reverb: section count, length, then 8 values per section |
| `[9]` to `[10]`, `[10]` to the end | Sound effect names, song names |

- Samples are 4-bit ADPCM (9 bytes per 16 samples, order-2 codebooks) or raw
  16-bit, at 22,050 Hz.
- The sound-effect bank reuses its key maps: the start delay (velocity max ×
  33,333 µs), a second sound to start along with it (velocity min + key-min bits
  6-7), reverb amount (key-max bits 0-3), a pitch-slide flag (key-max bit 5) and a
  fixed pitch (key base).
- 28 music instruments are placeholders that no key can reach.

## Songs (`src/core/audio_sequence.py`)

- Compact MIDI: 16 tracks, notes with their own length, `0xFE` back-references,
  tempo events without a length byte, and loops inside each track.
- MIDI export writes one pass, type 1, 384 ticks per beat. Choosing an
  instrument also resets a channel's volume and pan in the game, so the file
  contains those and the pitch-bend range. Endless loops become `loopStart` and
  `loopEnd` markers. Program numbers are the game's own instruments, not General
  MIDI.

## Preview (`src/core/audio_synth.py`)

- Follows the game's player: key maps, envelopes, volume formula, equal-power
  pan, bends, voice limit (one more voice than the limit plays, as in
  `__mapVoice`), per-song reverb on/off, and the music and sound-effect reverbs.
- Looping songs play their loop 1-10 times, then fade out over 5 seconds.
- Differences from the game: music and effects never compete for voices, the
  resampler uses a cubic curve instead of the signal processor's table, and an
  effect that plays until stopped is held for 4 seconds.

## Window (`src/ui/audio_browser.py`, `audio_player.py`)

- Four lists (songs, instruments, sound effects, stored sounds) with a filter,
  sorting and where each one is used. Space or a double-click plays.
- Songs: mute channels while listening, or use a level's channel mask and
  voice limit, including unsaved edits. Settings → **Play this level's music**
  opens the level's song that way.
- Instruments: a clickable keyboard and the list of samples.
- Export: WAV as heard, MIDI, raw samples with key and loop points (`smpl`
  chunk), or everything at once into a new folder. That takes about two minutes
  for about 1,700 files (380 MB) and can be cancelled.
- Rendering and exporting run off the GUI thread. The audio parts of Qt load on
  first use, so a PC without them still opens the editor.

## Checks

- The ROM stores the 16 decoded samples each ADPCM loop resumes from. 145 of
  148 match the decoder exactly; the other three differ slightly in the ROM's
  own data.
- All 66 songs export to MIDI that a separate strict reader accepts, with every
  note started and ended.
- The reverb matches a separate ring-buffer model of `reverb.c`.
- Every sound effect and every playable instrument renders.
- Tests: `tests/test_phase14_audio.py` (most need no ROM).
- Not checked: how closely it matches the game by ear, and playback in the
  packaged Windows EXE, which is only built for a release. Playback worked
  without Qt's media plugins, which the EXE doesn't include.
