# Phase 10 of 15: textures and sprites (2026-12-20)

Phase 10 makes 2D and 3D textures fully rebuildable and adds new 2D textures
and new sprites. A texture can change size, format, transparency, clamping,
frames and timing. Sprites can get new artwork at any size and frame count,
and their frame tables can be edited directly. Every check comes from the
code that loads and draws the asset (`textures_sprites.c`).

## What the game allows (`src/core/texture_editing.py`)

- **Formats.** `material_init` loads RGBA32, RGBA16, IA16, IA8, IA4, I8, I4
  and CI4; there is no CI8 case. New artwork never uses CI. CI4 is kept only
  on a texture that already uses it, with the same palette offset (the
  palettes share one 640-entry pool).
- **Texture memory.** Each frame is loaded whole with `gDPLoadTextureBlock`,
  so a frame must fit the 4 KB TMEM. The two stock 8 KB textures (3D 170 and
  1303) may keep their size. Rows must be whole 8-byte texture lines.
- **Clamping.** Sides that are not a power of two from 1 to 64 are always
  clamped, whatever the flags say. The editor checks and greys out those
  boxes.
- **Frames.** At most 255 (`numOfTextures >> 8`). The frame advance is in
  1/256 frame per tick.
- **Transparency.** Three modes:
  - Opaque.
  - Cutout: 1-bit alpha via the cutout flag.
  - Blend: the semi-transparent flag, render mode 0.

  2D textures and sprite tiles follow the stock 2D convention (render mode 0
  plus cutout). 3D textures follow the custom-artwork convention. The stored
  flags and render mode are kept whenever the mode does not change.
- **Container.** `build_texture` writes frame headers exactly as the stock
  textures have them. Rebuilding any stock 3D texture from its layout and
  decoded frames reproduces it byte for byte (tested).

## Textures used by models

Track and object models store UVs in texels (tracks.c:1395, objects.c:4186),
so a 3D texture that a model uses keeps its width and height. It also keeps
its opaque or translucent class, because batches are drawn in passes by that
class. Format, frames, timing, clamping and the cutout/AA flags may change.
The uses come from the image-use index ("Geometry …" and "Object model …").

## New 2D textures and sprites (session)

- `add_texture`, `add_sprite`, `replace_sprite`, `set_sprite_entry`,
  `rebuild_texture` and `remove_last_image` record one undo step each.
- **New entries.** They are appended to the 2D texture and sprite tables. The
  game counts both tables with a −1 scan, so their sizes are not fixed.
- **New 3D textures.** None, on purpose: the custom track-artwork pool is
  appended to the 3D table. New 3D track art keeps using the custom artwork
  route.
- **Sprite tiles.** `build_sprite_tiles` cuts each frame into 2D tiles that
  fit TMEM. Each tile is trimmed to the pixels it shows and placed by its
  signed-byte position, so frames can be up to about 256 pixels across.
  Empty tiles are skipped, and a blank frame draws one tiny transparent tile.
- **Replacing a ROM sprite.** It reuses the sprite's own tiles in place when
  the new artwork needs no more tiles than it has. Otherwise new tiles are
  appended and the sprite points at them.
- **Frame-table checks** (`validate_sprite_entry`): every tile index must be
  in range. Also at most 255 tiles and at most 512 bytes per entry
  (`MAX_SPRITE_ASSET_SIZE`).
- **Same-size edits.** PNG imports, timing and anchor changes, and batch
  imports on newly added entries rewrite those entries where they are
  (`apply_image_updates`).
- **Removing and reverting.** "Remove newest" refuses a 2D texture that is a
  tile of a sprite. Revert refuses new entries (they have no original), and on
  a sprite it reverts both its original tiles and the tiles it uses now.

## Projects and export

- **Project version 17.** It adds `image_appends` (new 2D textures, then new
  sprites) and `image_rebuilds` (textures or sprite entries whose stored
  size changed), each with the original's SHA-1. A project is written as
  version 17 only when it has such edits, so other projects still open in
  v0.30.0. Older versions refuse these fields.
- **Export.** It rebuilds the 2D texture and sprite tables with the new
  entries (16-byte aligned) and lists "New 2D texture" and "New sprite" rows
  in the export report. The texture inflate audit from Phase 1 covers rebuilt
  textures too.
- **Caches.** Picture caches (the picker, the particle preview) refresh when
  textures or sprites change (`EditSession.image_revision`). The sprite
  frame-count cache used by object checks refreshes too.

## Texture & Sprite Browser (`src/ui/image_browser.py`, `src/ui/texture_editor.py`)

- **Edit texture…**
  - Frames list: add PNGs or an animation sheet, replace, remove and reorder
    frames.
  - Settings: size (with "Fit first frame"), format with notes, transparency,
    clamp edges, anti-aliased edges, smooth or pixel-art scaling, and frame
    advance with its speed in frames per second.
  - An animated preview of the quantized N64 result, the TMEM and memory use,
    and the reason when a setting is refused.
- **New 2D texture…** is the same editor, starting empty.
- **Replace artwork…** and **New sprite…**
  - Frames from PNGs or a sheet.
  - Anchor with Centre and Bottom centre shortcuts, shown as a cross on the
    preview.
  - Tile format, transparency and AA.
  - Whether the sprite reuses its tiles or adds new ones.
- **Edit frame table…**: the first 2D texture (with the picture picker),
  tiles per frame, add or remove frames, and the anchor.
- **Remove newest** removes the most recently added texture or sprite.

## Tests

`tests/test_phase10_textures.py` (22 tests):
- stock round trip;
- every format;
- the TMEM, line and UV rules;
- alpha modes and scaling;
- 2D rebuild, model texture limits, adding textures (including PNG import
  and timing on a new entry);
- sprite tiling and trimming, adding and replacing sprites (both paths);
- frame-table edits;
- export and reload, project v17 round trip and old-version refusal;
- undo and redo;
- the three dialogs and the picture cache.

## Possible follow-ups

- **Automatic UV rescaling,** so that textures used by models could change
  size.
- **New 3D textures,** which would need room made between the stock table and
  the custom track-artwork pool.
