# DKR Workshop v0.31.0 — Your own music, sounds, animations and objects

This release adds an audio editor, animation clips, new object types, and much
deeper texture and track editing. Each area was tried in the game with test ROMs.

## Audio (Edit → Audio Browser…)

- **Listen and export:** play every song, instrument and sound effect, and export them as WAV or MIDI. Songs play as their level plays them.
- **Your own songs:** import a MIDI file, choose a game instrument for each part, set where it repeats, and use it in any level.
- **Your own sounds:** replace or add instruments and sound effects from WAV files, with loop points.
- **Settings:** song volume and tempo, instrument tuning, key ranges and fades, sound effect volume, pitch and range, engine sounds, and reverb.
- The export report checks how much game memory the audio uses.

## Animation clips and models

- Add, replace, duplicate, reorder and remove an object model's animation clips.
- Export a model with its clips to Blender as glTF, and import edited clips from glTF or OBJ sequences.
- Give many animated models a new mesh through glTF.
- Add new object models by copying an existing one.

## New object types

- Create a named copy of any object with its own artwork and properties, then place it from Add Objects.
- A new type behaves like the object it was copied from, because behaviour is part of the game's program.

## Tracks

- **Effects:** water, animated textures, pulsing lights, colour cycles and void fill, set on materials or through name tags when importing.
- **Visibility:** choose which parts of a track are drawn from where, by hand or worked out automatically. Imported tracks get this by default, so less is drawn at once.

## Textures and sprites

- Change a texture's size, format, transparency, clamping, frames and timing. Textures used on models keep their size.
- Add new 2D textures and sprites, replace sprite artwork at any size, and edit sprite frame tables.

## Fixes

- Restoring or removing rebuilt models now works correctly.
- Every saved project is checked by opening it again before it replaces the old file.
- Opening a project refreshes the object model list.

## Projects

Projects from older versions still open. Projects that use the new features
can't be opened in v0.30.0 or earlier.

Technical details are in `docs/FIXES_2026_12_PHASE10.md` to
`docs/FIXES_2026_12_PHASE15.md`.
