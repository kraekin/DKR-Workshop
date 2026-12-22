"""Rebuild textures (size, format, alpha, clamping, frames, timing) and build sprites.

Sources: textures_sprites.c load_texture (455-588), material_init (1450-1605),
tex_load_sprite (940-1058) and sprite_init_frame (1306); structs.h TextureHeader
(102) and SpriteAsset (156); textures_sprites.h render flags.

Game rules enforced here:

* ``material_init`` emits a load command only for RGBA32, RGBA16, IA16, IA8,
  IA4, I8, I4 and CI4. CI8 has no case at all, and CI palettes share one
  640-byte pool for the whole game, so new artwork never uses CI. A texture
  that already is CI4 keeps its format and palette.
* ``gDPLoadTextureBlock`` loads whole 8-byte texture-memory lines, so every row
  is a whole number of 8 bytes (true of every stock texture), and one frame must
  fit the 4 KiB texture memory. Two stock 64x64 RGBA16 textures exceed it; an
  existing texture may stay as large as it already is.
* ``numOfTextures >> 8`` is the frame count (1..255). Every frame is reached as
  ``frame0 + index * textureSize``, so all frames share one size and header.
* Track and object models store UVs in texels, so a texture they use keeps its
  size, and keeps its opaque/translucent class (tracks sort batches by it).
* Sprites: one asset is at most 512 bytes, tile offsets are bytes (at most 255
  tiles), each tile is one static 2D texture placed by signed-byte X/Y.

Everything here is Qt/GL-free.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
import struct

import numpy as np
from PIL import Image

from src.core.image_assets import encode_pixels, frame_spans, texture_from_raw
from src.core.textures import BITS, Pixels, SpriteAsset, TextureError, TextureFormat, TextureHeader, image_size

EDIT_FORMATS = (TextureFormat.RGBA16, TextureFormat.RGBA32, TextureFormat.IA16, TextureFormat.IA8,
                TextureFormat.IA4, TextureFormat.I8, TextureFormat.I4)
FORMAT_NOTES = {
    TextureFormat.RGBA16: "colour, 1-bit alpha",
    TextureFormat.RGBA32: "full colour and alpha, twice the size",
    TextureFormat.IA16: "greyscale, full alpha (always blended)",
    TextureFormat.IA8: "greyscale, 16 alpha levels (always blended)",
    TextureFormat.IA4: "greyscale, 1-bit alpha (always blended)",
    TextureFormat.I8: "greyscale, no alpha",
    TextureFormat.I4: "greyscale, 16 levels, no alpha",
    TextureFormat.CI4: "16-colour palette (kept from the original)",
}
ALPHA_MODES = ("Opaque", "Cutout", "Blend")
TMEM_BYTES = 4096
MAX_FRAMES = 255
SURFACE_FRAMES = 64  # Tracks and models keep the place in an animation in 8 bits, a quarter frame each (tracks.c:1300-1308).
MAX_SPRITE_ASSET = 512
MAX_SPRITE_TILES = 255
MAX_NEW_TEXTURES = 1024
MAX_NEW_SPRITES = 256
TEXTURE_GFX_SIZE = 12 * 8  # display-list bytes load_texture allocates per frame

# TextureHeader flag bits this editor manages (textures_sprites.h); others stay as stored.
ANTI_ALIAS, SEMI_TRANSPARENT, CUTOUT, CLAMP_X, CLAMP_Y, LINE_SWAP = 0x1, 0x4, 0x10, 0x40, 0x80, 0x400
COMPRESSED = 0x1D


@dataclass(frozen=True)
class TextureLayout:
    """Everything that shapes a texture except its pixels."""
    width: int
    height: int
    format: TextureFormat
    frames: int = 1
    advance: int = 0
    flags: int = 0
    render_mode: int = 1
    position: tuple[int, int] = (0, 0)
    palette_offset: int = 0
    compressed: bool = True

    @property
    def alpha(self) -> str:
        return alpha_mode(self.flags, self.render_mode, self.format)

    @property
    def clamp_u(self) -> bool:
        return bool(self.flags & CLAMP_X)

    @property
    def clamp_v(self) -> bool:
        return bool(self.flags & CLAMP_Y)

    @property
    def interlaced(self) -> bool:
        return bool(self.flags & LINE_SWAP)

    @property
    def frame_bytes(self) -> int:
        return image_size(self.width, self.height, self.format)

    @property
    def runtime_bytes(self) -> int:
        """Heap bytes load_texture allocates when the texture is in use."""
        return self.frames * (32 + self.frame_bytes) + self.frames * TEXTURE_GFX_SIZE + 32

    def header(self) -> TextureHeader:
        return TextureHeader.from_bytes(frame_header(self))


def alpha_mode(flags: int, render_mode: int, format: TextureFormat) -> str:
    """How material_init will draw it: blended, 1-bit cutout or opaque."""
    if flags & SEMI_TRANSPARENT or format in (TextureFormat.IA16, TextureFormat.IA8, TextureFormat.IA4):
        return "Blend"
    if flags & CUTOUT:
        return "Cutout"
    if format in (TextureFormat.RGBA16, TextureFormat.RGBA32, TextureFormat.CI4) and render_mode in (0, 2):
        return "Blend"
    return "Opaque"


def translucent(layout: TextureLayout) -> bool:
    """materials.TextureReference.translucent for a rebuilt header (tracks' render pass)."""
    return (bool(layout.flags & SEMI_TRANSPARENT)
            or (layout.format in (TextureFormat.RGBA16, TextureFormat.RGBA32, TextureFormat.CI4) and layout.render_mode in (0, 2))
            or layout.format in (TextureFormat.IA4, TextureFormat.IA8, TextureFormat.IA16))


def with_alpha(layout: TextureLayout, mode: str, *, sprite_style: bool = False) -> TextureLayout:
    """Change the alpha mode, keeping the stored flags when the mode is unchanged.

    3D textures follow the custom-artwork convention (opaque render mode, the
    cutout or semi-transparent flag); 2D textures and sprite tiles follow the
    stock 2D convention (render mode 0 plus the cutout flag).
    """
    if mode not in ALPHA_MODES:
        raise TextureError("Alpha mode must be Opaque, Cutout or Blend")
    if mode == layout.alpha:
        return layout
    flags = layout.flags & ~(SEMI_TRANSPARENT | CUTOUT)
    if mode == "Opaque":
        return replace(layout, flags=flags, render_mode=1)
    if mode == "Cutout":
        return replace(layout, flags=flags | CUTOUT, render_mode=0 if sprite_style else 1)
    return replace(layout, flags=flags | SEMI_TRANSPARENT, render_mode=0)


def layout_of(raw: bytes) -> TextureLayout:
    """The layout of an editable texture container (texture_from_raw form)."""
    spans = frame_spans(raw)
    h = spans[0].header
    return TextureLayout(h.width, h.height, h.format, len(spans), h.frame_advance, h.flags, h.render_mode,
                         struct.unpack_from(">bb", h.raw, 3), h.palette_offset, bool(raw[COMPRESSED]))


def frame_header(layout: TextureLayout) -> bytes:
    """One canonical 32-byte frame header (frame size includes the header)."""
    if not 1 <= layout.frames <= MAX_FRAMES:
        raise TextureError(f"Textures have 1 to {MAX_FRAMES} frames")
    if not 0 <= layout.advance <= 0xFFFF:
        raise TextureError("Frame advance must be 0..65535")
    if not 0 <= layout.render_mode <= 3:
        raise TextureError("Render mode must be 0..3")
    out = bytearray(32)
    out[0], out[1] = layout.width, layout.height
    out[2] = layout.render_mode << 4 | int(layout.format)
    struct.pack_into(">bb", out, 3, *layout.position)
    out[5] = 1  # numberOfInstances: always 1 in the ROM
    struct.pack_into(">Hh", out, 6, layout.flags & 0xFFFF, layout.palette_offset)
    struct.pack_into(">HHh", out, 0x12, layout.frames << 8, layout.advance, 32 + layout.frame_bytes)
    return bytes(out)


def prepare_pixels(pixels: Pixels, mode: str) -> Pixels:
    """Apply the alpha mode before quantizing: opaque, 1-bit cutout or blended."""
    p = np.array(pixels, dtype=np.uint8, copy=True)
    if mode == "Opaque":
        p[:, :, 3] = 255
    elif mode == "Cutout":
        p[:, :, 3] = np.where(p[:, :, 3] >= 128, 255, 0)
    return p


def fit_image(pixels: Pixels, width: int, height: int, *, smooth: bool = True) -> Pixels:
    """Scale an RGBA image to a texture size (smooth for photos, nearest for pixel art)."""
    p = np.asarray(pixels, dtype=np.uint8)
    if p.ndim != 3 or p.shape[2] != 4:
        raise TextureError("Images must be RGBA")
    if p.shape[:2] == (height, width):
        return np.ascontiguousarray(p)
    method = Image.Resampling.LANCZOS if smooth else Image.Resampling.NEAREST
    if smooth:
        # Resample premultiplied colour so transparent pixels do not bleed dark edges.
        rgb = p[:, :, :3].astype(np.float32) * (p[:, :, 3:4].astype(np.float32) / 255)
        alpha = Image.fromarray(p[:, :, 3]).resize((width, height), method)
        colour = np.stack([np.asarray(Image.fromarray(rgb[:, :, c]).resize((width, height), method), np.float32)
                           for c in range(3)], axis=2)
        a = np.asarray(alpha, np.float32)
        safe = np.where(a > 0, a, 1)[:, :, None]
        out = np.concatenate((np.clip(colour * 255 / safe, 0, 255), a[:, :, None]), axis=2)
        return np.ascontiguousarray(np.rint(out).astype(np.uint8))
    return np.ascontiguousarray(np.asarray(Image.fromarray(p).resize((width, height), method), np.uint8))


def build_texture(layout: TextureLayout, frames: Sequence[Pixels], *, palettes: bytes = b"") -> bytes:
    """A canonical editable texture container from RGBA frames (already at the layout size)."""
    if len(frames) != layout.frames:
        raise TextureError(f"Expected {layout.frames} frame(s); received {len(frames)}")
    palette = None
    if layout.format == TextureFormat.CI4:
        palette = palettes[layout.palette_offset:layout.palette_offset + 32]
        if layout.palette_offset < 0 or len(palette) != 32:
            raise TextureError("CI4 textures keep their existing palette, which is outside section 14")
    elif layout.format not in EDIT_FORMATS:
        raise TextureError(f"{layout.format.name} textures cannot be built")
    header = frame_header(layout)
    body = bytearray()
    for pixels in frames:
        if np.asarray(pixels).shape != (layout.height, layout.width, 4):
            raise TextureError(f"Every frame must be {layout.width}×{layout.height} RGBA")
        body += header + encode_pixels(prepare_pixels(pixels, layout.alpha), layout.format,
                                       palette=palette, interlaced=layout.interlaced)
    if layout.compressed:
        outer = bytearray(header)
        outer[COMPRESSED] = 1
        return bytes(outer) + bytes(body)
    return bytes(body)


def decoded_frames(raw: bytes, palettes: bytes = b"") -> tuple[Pixels, ...]:
    return tuple(frame.pixels for frame in texture_from_raw(raw, palettes=palettes).frames)


def layout_problems(layout: TextureLayout, *, original: TextureLayout | None = None,
                    model_users: Sequence[str] = (), size_users: Sequence[str] | None = None) -> list[str]:
    """Why the game could not load or draw this layout (empty: it can)."""
    problems: list[str] = []
    if not (1 <= layout.width <= 255 and 1 <= layout.height <= 255):
        return ["Width and height must be 1 to 255 pixels"]
    bits = BITS[layout.format]
    if layout.format == TextureFormat.CI4:
        if original is None or original.format != TextureFormat.CI4 or layout.palette_offset != original.palette_offset:
            problems.append("Palette (CI) formats are only kept on textures that already use them")
    elif layout.format not in EDIT_FORMATS:
        problems.append(f"The game cannot load {layout.format.name} textures; choose another format")
    if layout.width * bits % 64:
        step = 64 // bits
        problems.append(f"{layout.format.name} rows must be a multiple of {step} pixels wide (8-byte texture lines)")
    limit = max(TMEM_BYTES, original.frame_bytes if original is not None else 0)
    if layout.frame_bytes > limit:
        problems.append(f"One frame is {layout.frame_bytes:,} B; the N64 texture memory holds {TMEM_BYTES:,} B. "
                        "Use a smaller size or a smaller format")
    if not 1 <= layout.frames <= MAX_FRAMES:
        problems.append(f"Textures have 1 to {MAX_FRAMES} frames")
    if not 0 <= layout.advance <= 0xFFFF:
        problems.append("Frame advance must be 0 to 65535")
    if any(not -128 <= v <= 127 for v in layout.position):
        problems.append("Sprite tile position must be -128 to 127")
    if model_users and original is not None:
        names = named_users(model_users)
        # Track slots given this texture after it was resized already hold the new size: size_users leaves them out.
        size_users = model_users if size_users is None else size_users
        if size_users and (layout.width, layout.height) != (original.width, original.height):
            problems.append(f"Models store UVs in texels, so a texture they use keeps its {original.width}×{original.height} "
                            f"size (used by {named_users(size_users)})")
        if translucent(layout) != translucent(original):
            problems.append(f"Tracks draw opaque and translucent textures in separate passes, so this texture stays "
                            f"{'translucent' if translucent(original) else 'opaque'} (used by {names})")
    return problems


def named_users(users: Sequence[str]) -> str:
    return ", ".join(users[:4]) + (f" and {len(users) - 4} more" if len(users) > 4 else "")


def validate_rebuilt(raw: bytes, *, original: bytes | None, palettes: bytes = b"",
                     model_users: Sequence[str] = (), size_users: Sequence[str] | None = None) -> TextureLayout:
    """Check a rebuilt texture is canonical and loadable; returns its layout."""
    layout = layout_of(raw)
    expected = frame_header(layout)
    spans = frame_spans(raw)
    for span in spans:
        if raw[span.offset:span.offset + 32] != expected:
            raise TextureError("Every frame of a rebuilt texture shares one canonical header")
    if layout.compressed:
        outer = bytearray(expected)
        outer[COMPRESSED] = 1
        if raw[:32] != bytes(outer):
            raise TextureError("A compressed texture's outer header must copy its first frame")
    if len(raw) != spans[-1].end:
        raise TextureError("Rebuilt texture has bytes after its last frame")
    before = layout_of(original) if original else None
    problems = layout_problems(layout, original=before, model_users=model_users, size_users=size_users)
    if problems:
        raise TextureError(problems[0])
    texture_from_raw(raw, palettes=palettes)
    return layout


def pad16(raw: bytes) -> bytes:
    return raw + bytes(-len(raw) % 16)


# Sprites --------------------------------------------------------------------------------------

SPRITE_TILE_FLAGS = LINE_SWAP | CLAMP_X | CLAMP_Y | CUTOUT  # 0x4D0, the stock sprite-tile flags


def tile_step(format: TextureFormat) -> int:
    """Pixel width granularity for 8-byte texture lines."""
    return 64 // BITS[format]


def tile_grid(width: int, height: int, format: TextureFormat) -> tuple[int, int]:
    """Tile size covering an image in few tiles, each fitting texture memory."""
    step = tile_step(format)
    tile_w = min(64, -(-width // step) * step)
    tile_w = max(step, tile_w)
    rows = max(1, TMEM_BYTES * 8 // (tile_w * BITS[format]))
    return tile_w, min(height, rows, 255)


@dataclass(frozen=True)
class SpriteBuild:
    tiles: tuple[bytes, ...]  # canonical 2D texture containers, in tile order
    offsets: tuple[int, ...]  # frameTexOffsets (frames + 1)
    anchor: tuple[int, int]  # stored anchor (tile-position space)


def build_sprite_tiles(frames: Sequence[Pixels], anchor: tuple[int, int], *,
                       format: TextureFormat = TextureFormat.RGBA16, alpha: str = "Cutout",
                       anti_alias: bool = False) -> SpriteBuild:
    """Cut frames into 2D tiles (empty tiles skipped) placed in sprite space.

    ``anchor`` is in image pixels (the point that sits on the object). Tile
    positions are signed bytes; images up to 128 pixels place tiles at 0..127
    like the stock sprites, larger ones (up to about 256 pixels) shift the
    origin so positions fit. Each tile is trimmed to the pixels it shows.
    """
    if not frames:
        raise TextureError("A sprite needs at least one frame")
    if format not in EDIT_FORMATS:
        raise TextureError("Sprite tiles use a direct-colour format")
    height = max(int(np.asarray(f).shape[0]) for f in frames)
    width = max(int(np.asarray(f).shape[1]) for f in frames)
    tile_w, tile_h = tile_grid(width, height, format)
    step = tile_step(format)
    flags = SPRITE_TILE_FLAGS | (ANTI_ALIAS if anti_alias else 0)
    base = with_alpha(TextureLayout(tile_w, tile_h, format, flags=flags & ~CUTOUT, render_mode=0), alpha, sprite_style=True)
    # Cut every frame into grid cells, each trimmed to the pixels it shows (width kept to whole texture lines).
    framed: list[list[tuple[int, int, Pixels]]] = []
    for frame in frames:
        p = np.zeros((height, width, 4), np.uint8)
        f = np.asarray(frame, np.uint8)
        p[:f.shape[0], :f.shape[1]] = f
        prepared = prepare_pixels(p, alpha)
        cells: list[tuple[int, int, Pixels]] = []
        for y in range(0, height, tile_h):
            for x in range(0, width, tile_w):
                block = prepared[y:y + tile_h, x:x + tile_w]
                shown = block[:, :, 3]
                if not np.any(shown):
                    continue
                rows, cols = np.flatnonzero(shown.any(axis=1)), np.flatnonzero(shown.any(axis=0))
                y0, y1, x0, x1 = int(rows[0]), int(rows[-1]) + 1, int(cols[0]), int(cols[-1]) + 1
                w = -(-(x1 - x0) // step) * step
                cell = np.zeros((y1 - y0, w, 4), np.uint8)
                cell[:, :x1 - x0] = block[y0:y1, x0:x1]
                cells.append((x + x0, y + y0, cell))
        framed.append(cells)
    placed = [(x, y) for cells in framed for x, y, _ in cells]
    right = max((x for x, _ in placed), default=0)
    bottom = max((y for _, y in placed), default=0)
    origin = (max(0, right - 127), max(0, bottom - 127))
    if any(x - origin[0] < -128 or y - origin[1] < -128 for x, y in placed):
        raise TextureError("Sprite frames can be at most about 256 pixels wide and tall; tile positions are signed bytes")
    tiles: list[bytes] = []
    offsets = [0]
    for cells in framed:
        built = [build_texture(replace(base, width=cell.shape[1], height=cell.shape[0], position=(x - origin[0], y - origin[1])), (cell,))
                 for x, y, cell in cells]
        if not built:  # A blank frame still draws one small transparent tile.
            built.append(build_texture(replace(base, width=step, height=1, position=(0, 0)), (np.zeros((1, step, 4), np.uint8),)))
        tiles.extend(built)
        offsets.append(len(tiles))
    if len(tiles) > MAX_SPRITE_TILES:
        raise TextureError(f"The sprite needs {len(tiles)} tiles; the game allows {MAX_SPRITE_TILES}. "
                           "Use fewer or smaller frames")
    stored = (anchor[0] - origin[0], anchor[1] - origin[1])
    return SpriteBuild(tuple(tiles), tuple(offsets), stored)


def sprite_entry(base: int, offsets: Sequence[int], anchor: tuple[int, int]) -> bytes:
    """A SpriteAsset: base texture, frame count, anchor, unused word, tile offsets; padded to 16."""
    frames = len(offsets) - 1
    if not 1 <= frames or offsets[0] != 0 or any(a > b for a, b in zip(offsets, offsets[1:])):
        raise TextureError("Sprite frames need tile offsets that start at 0 and never decrease")
    if offsets[-1] > MAX_SPRITE_TILES:
        raise TextureError(f"Sprites have at most {MAX_SPRITE_TILES} tiles")
    if not 0 <= base <= 0x7FFF or any(not -32768 <= v <= 32767 for v in anchor):
        raise TextureError("Sprite base texture or anchor is out of range")
    raw = struct.pack(">4hi", base, frames, *anchor, 0) + bytes(offsets)
    if len(raw) > MAX_SPRITE_ASSET:
        raise TextureError(f"Sprites have at most {MAX_SPRITE_ASSET - 13} frames")
    return pad16(raw)


def validate_sprite_entry(raw: bytes, texture_count: int) -> SpriteAsset:
    """A sprite entry the game can load, whose tiles exist."""
    if len(raw) > MAX_SPRITE_ASSET:
        raise TextureError(f"Sprite entries are at most {MAX_SPRITE_ASSET} bytes")
    sprite = SpriteAsset.from_bytes(raw)
    if sprite.frame_offsets[-1] > MAX_SPRITE_TILES:
        raise TextureError(f"Sprites have at most {MAX_SPRITE_TILES} tiles")
    if sprite.base_texture_id + sprite.frame_offsets[-1] > texture_count:
        raise TextureError("Sprite tiles extend past the last 2D texture")
    return sprite


def sprite_frames_from_sheet(sheet: Pixels, columns: int, rows: int, count: int | None = None) -> tuple[Pixels, ...]:
    """Cut an animation sheet (left to right, top to bottom) into equal frames."""
    p = np.asarray(sheet, np.uint8)
    if columns < 1 or rows < 1 or p.shape[1] % columns or p.shape[0] % rows:
        raise TextureError(f"A {p.shape[1]}×{p.shape[0]} sheet does not split into {columns}×{rows} equal frames")
    w, h = p.shape[1] // columns, p.shape[0] // rows
    frames = tuple(np.ascontiguousarray(p[r * h:(r + 1) * h, c * w:(c + 1) * w]) for r in range(rows) for c in range(columns))
    return frames[:count] if count else frames


def quantized(raw: bytes, palettes: bytes = b"") -> tuple[Pixels, ...]:
    """What the game will show for a built texture (decode of its stored bytes)."""
    return decoded_frames(raw, palettes)

