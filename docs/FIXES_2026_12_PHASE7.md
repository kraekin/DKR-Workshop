# Phase 7 of 15: particles, emitters, ID lists (2026-12-20)

Phase 7 makes the particle tables and the four asset-ID lists editable in the
Game Data window, with a small particle preview and pictures of the artwork
each slot uses.

## Particles (section 41) and emitters (section 43), `src/core/particles.py`

Layouts follow particles.h:112 (ParticleDescriptor, 0x18 bytes) and
particles.h:144 (ParticleBehaviour, 0xA0 bytes). Each entry opens as one field
per row.

- **Particles:** kind, movement, animation flags, gravity (index into
  particles.c:97), shading and draw-order flags, texture or sprite, frame
  speed, lifetime and jitter, start/end opacity and fade delay, size, colour.
- **Emitters:** emitter flags, velocity source, source offset and rotation,
  emission direction and its spin, base velocity, speed, spawn interval,
  burst, rotation and spin, size and size change, movement value, every
  random-range field with its enable bit, colour range and colour cycle.

Checks that come from the game code:
- **Spawn interval at least 1.** 0 hangs the game in the emission loop
  (particles.c:1027).
- **Random ranges and lifetime jitter not negative** (`rand_range` returns
  garbage otherwise).
- **Kind:** lines and points cannot change kind (their emitters are built for
  them, particles.c:1200, 1331); only 1/2/3/4/128 are offered.
- **Texture / sprite:** sprites must exist in the sprite table; textures in the
  2D table, or the 3D table with bit 15. "No texture" (65535) only for lines
  and points (other kinds would read past the table).
- **Locked bits:** runtime-state flag bits (particle 0x0008, 0x2000; emitter
  0x100, 0x200, 0x2000, 0x8000), bits with no reader, the emitter's line/point
  type bits, and the never-read source spin roll (0x20).
- **Colour cycle:** -1 or a MISC colour cycle (57-63). MISC 58 is shared with
  the HUD.

**New entries.** The game counts both tables by their -1 terminator and has no
fixed size (particles.c:258-288), so entries can be added ("Add a copy as a new
entry"). Object headers store both IDs in a byte, so each table stops at 255.
Object header particle fields are now checked against the live counts
(`global_objects.py`), including new entries.

**Preview.** `ParticlePreview` is a CPU model of one emitter and one particle
kind: interval and burst, lines/points every tick, source offset, direction
and speed, base velocity, gravity, the accelerating movement type, size
change, fade, and colour cycles. It is a side view of a still emitter. Parent
motion, the camera and the renderer are not modelled, and the window says so.
The partner list puts the pairs object headers actually use first.

## ID lists, `src/core/id_lists.py`

| Section | Slots | Notes |
|---|---|---|
| 17 HUD element IDs | 70 named (game_ui.h:189) | Type bits fixed per slot. Slots 1, 8, 17 and 23 are always loaded as sprites; slots 20 and 34 are objects stored in 8 bits |
| 18 Menu element IDs | 106 named (menu.h:742) | Includes the 11 unused Japanese title tiles |
| 19 Weather particles | 6 (snow, rain, unused rain, rain splash, 2 unused) | 32-bit IDs; textures may use the 3D table; the splash is a sprite |
| 47 Dummy particle IDs | 12 sprites | Only keeps sprites loaded for particles (particles.c:426) |

Every list keeps its length, terminator and padding, and refuses 0xFFFF (it
would end the list early). A replacement asset must exist in the slot's table
and have at least as many frames as the original, because animated slots step
through frames. The window shows a picture of each slot's artwork.

## Data schemas

- `Field.mask`: several fields may share one word as disjoint bit masks
  (flags, type bits). Writes keep the other bits.
- `Schema.thumbnail`: a row's artwork, shown as a picture column (or next to
  the texture field).
- Single-record layouts with many fields show one field per row.

## Fixed during the phase

- Projects now load new section entries before the asset edits, so an object
  header that uses a new particle or emitter loads.
- The section descriptions for 17-19, 41, 43 and 47 were wrong or vague
  ("Particle IDs used by weather effects").

## Tests

`tests/test_phase7_particles.py` (12): bit-mask fields, stock lists and
particles pass their own checks, the HUD/weather/dummy rules, particle edit
rules, new entries exported with the right table and used by an object header
across a project save and load, the 255 limit, preview emission timing and
colour cycles, and the window (field-per-row editing, thumbnails, Add a copy,
preview).

Test ROM: `artifacts/phase7-test/DKR_phase7_particles.z64` plus CHECKLIST.md.
