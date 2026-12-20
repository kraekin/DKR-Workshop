# Between Phases 8 and 9: picture pickers, named lists, particle artwork (2026-12-20)

After the Phase 8 check, the user reported two problems:
- The particle preview drew plain circles instead of the particle's artwork.
- Textures and sprites were chosen by typing their numbers.

Rule from now on: anything chosen from a set (artwork, texts, objects,
particles, emitters, MISC entries, colour cycles) is chosen by picture or
by name. Numbers are typed only when the value really is a number.

## The picture picker (`src/ui/asset_picker.py`)

- One dialog for sprites, 2D textures and 3D textures:
  - A grid of thumbnails on a checkerboard. Icons load in the background (48 per tick), so even the 1,416 3D textures open at once.
  - Find by ID.
  - A large animated preview with size and frame count.
  - A table switch when the field accepts more than one table.
- Fields that need a minimum frame count (HUD and menu artwork, weather) hide artwork that is too short. They also refuse it when it is written.
- "No texture" appears only where the game accepts it: line and point particles, and the flat sky.
- `AssetArt` caches decoded frames for the session. Reading the size of every 2D texture takes 0.2 s, and every 3D texture 1.6 s.

## Named lists (`src/core/references.py`)

Shared lists name every choice, for example "26: Emitter · used by SmartieTree, RubberTree, FirTree":
- game text (85 entries plus none)
- objects
- levels
- MISC entries
- colour cycles
- emitters and particles, each named by the objects that use it
- object models

Texture values use the game's encoding: bit 15 picks the 3D table.

## Where they are used

| Editor | Field | Chosen by |
|---|---|---|
| Game Data · Particles (41) | Texture / sprite | Picture: sprites for sprite particles, otherwise 2D or 3D textures |
| Game Data · Emitters (43) | Colour loop | Named colour cycles |
| Game Data · HUD / menu IDs (17, 18) | ID | Picture for texture and sprite slots (with the slot's frame minimum); named object or model list for object and model slots |
| Game Data · Weather (19) | ID | Picture; writes the table field too |
| Game Data · Dummy IDs (47), MISC glow / cone | ID | Picture (these already showed thumbnails) |
| Game Data · Fonts (44) | Glyph texture slot | That font's textures by number, plus "No glyph" |
| Level settings | Flat sky texture, wave texture | Picture (flat sky also offers None) |
| Object inspector | Message / text IDs, spawned object, destination level | Named lists |
| Global Object Properties | Shadow and water-effect textures | Picture |
| Global Object Properties | Particle emitter/particle, MISC assets | Named lists |

Every choice writes the same bytes as typing the number did. All existing checks still apply: ranges, frame counts, live counts.

## Particle preview with artwork

- **Artwork.** Each particle draws its real sprite or texture.
- **Animation.**
  - Frames advance by the descriptor's frame speed.
  - The forward, backward, ping-pong, loop and random-first-frame flags are honoured (particles.c:2167-2224).
- **Colour and opacity.**
  - The descriptor colour tints the artwork by its strength (alpha).
  - Colour cycles tint at full strength.
  - Opacity fades as in the game.
- **Size and spin.**
  - Sprites are drawn at their pixel size × scale, and rectangles at 12 units × scale.
  - Spin turns the artwork.
- **Movement.** Forward-moving particles (the leaves) now fly along their spinning heading and drift down, as in particles.c:2339. Before, they fell straight down.
- **Lines and trails.** These are left behind a moving parent, so the preview sweeps the emitter and draws the ribbon.

### Resizable preview (follow-up)

- The particle preview and the MISC curve graph sit above the fields in a vertical splitter.
  - Drag the handle between them to resize.
  - The preview starts at half the page, the graph at 40 %.
  - A height you set is kept while the window is open, even after visiting sections without a preview.
- The view frames at least 60 game units around the emitter, and the zoom is capped at 6×. A single particle no longer fills the view.
- Each direction is fitted separately, so falling particles stay inside.
- Artwork is drawn smoothed, as the N64 filters textures.

## Tests

`tests/test_pickers.py` covers:
- the named lists
- particle, HUD, weather, colour-loop and font choices in the Game Data window
- the picker grid: filtering, frame minimum, table switch, None
- the level settings and Global Object Properties pickers and lists
- preview animation, forward movement and trails
- the window preview using the right artwork
- the resizable preview keeping its height

## Editor checks for the user

1. Game Data → Particles → entry 8: the preview shows the fire sprite animating. Entry 13 shows green leaves fluttering down. Entry 11 shows a red trail.
2. Double-click a particle's "Texture / sprite": the picker opens on the current artwork. Choose another one and the preview updates. Ctrl+Z undoes it.
3. HUD element IDs → row 0 (race position): the picker lists only artwork with at least 8 frames. Row 20 is an object slot and shows a named object list.
4. Weather particles: choose a 3D texture. The table column follows.
5. Emitters → Colour loop: a named list.
6. Level settings: double-click Wave texture or Flat sky texture to open the picker.
7. Select a door or trigger object: Message/Text ID shows text names.
8. Global Object Properties → any object: the shadow and water textures open the picker, and the particle and MISC fields show names.
