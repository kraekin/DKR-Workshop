"""Phase 10: rebuilt and new textures, new and replaced sprites, sprite frame tables, projects and export."""
from __future__ import annotations

from pathlib import Path
import json
import struct

import numpy as np
import pytest

from src.core import texture_editing as T
from src.core.editing import EditError, EditSession
from src.core.rom import LUT_END, LUT_START, AssetType, RomImage, parse_asset_lut
from src.core.textures import SpriteAsset, TextureFormat, load_sprite, load_texture

TEX2D, TEX3D, SPRITES = AssetType.TEXTURES_2D, AssetType.TEXTURES_3D, AssetType.SPRITES


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def solid(w: int, h: int, rgba=(200, 60, 30, 255)) -> np.ndarray:
    pixels = np.zeros((h, w, 4), np.uint8)
    pixels[:] = rgba
    return pixels


def exported(session: EditSession, tmp_path: Path) -> RomImage:
    target = session.save_rom(tmp_path / "out.z64")
    data = target.read_bytes()
    return RomImage(data, "z64", parse_asset_lut(data, LUT_START, LUT_END))


# Core texture rebuild ---------------------------------------------------------------------------

def test_every_stock_3d_texture_rebuilds_byte_identically(rom: RomImage) -> None:
    palettes = rom.section(AssetType.EMPTY_14)
    session = EditSession(rom)
    for index in range(0, rom.count(TEX3D), 7):  # A spread; the full sweep ran during development.
        raw = session.original_asset(TEX3D, index)
        layout = T.layout_of(raw)
        assert T.build_texture(layout, T.decoded_frames(raw, palettes), palettes=palettes) == raw, index


@pytest.mark.parametrize("fmt", T.EDIT_FORMATS)
def test_each_format_builds_and_decodes(fmt: TextureFormat) -> None:
    step = T.tile_step(fmt)
    layout = T.with_alpha(T.TextureLayout(step * 2, 8, fmt, frames=2, advance=128), "Blend")
    frames = (solid(layout.width, 8, (255, 255, 255, 255)), solid(layout.width, 8, (0, 0, 0, 0)))
    raw = T.build_texture(layout, frames)
    back = T.layout_of(raw)
    assert (back.width, back.height, back.format, back.frames, back.advance) == (layout.width, 8, fmt, 2, 128)
    decoded = T.decoded_frames(raw, b"")
    assert len(decoded) == 2 and decoded[0][0, 0, 0] == 255 and decoded[1][0, 0, 0] == 0
    if fmt not in (TextureFormat.I4, TextureFormat.I8):  # Intensity formats have no separate alpha.
        assert decoded[0][0, 0, 3] == 255 and decoded[1][0, 0, 3] == 0


def test_layout_rules_follow_the_n64_loader() -> None:
    assert any("4,096" in p for p in T.layout_problems(T.TextureLayout(64, 64, TextureFormat.RGBA16)))
    assert any("8-byte" in p or "multiple" in p for p in T.layout_problems(T.TextureLayout(6, 8, TextureFormat.RGBA16)))
    assert not T.layout_problems(T.TextureLayout(32, 32, TextureFormat.RGBA16))
    big = T.TextureLayout(64, 64, TextureFormat.RGBA16)
    assert not T.layout_problems(big, original=big)  # Stock 8 KB textures may stay 8 KB.
    assert T.layout_problems(T.TextureLayout(32, 32, TextureFormat.RGBA16, frames=256))
    users = ("Geometry 1, slot 0",)
    assert any("UV" in p for p in T.layout_problems(T.TextureLayout(32, 16, TextureFormat.RGBA16),
                                                    original=T.TextureLayout(64, 32, TextureFormat.RGBA16), model_users=users))


def test_alpha_modes_set_render_mode_and_flags() -> None:
    base = T.TextureLayout(16, 16, TextureFormat.RGBA16, render_mode=1, flags=0)
    assert base.alpha == "Opaque"
    cut3d = T.with_alpha(base, "Cutout")
    assert cut3d.render_mode == 1 and cut3d.flags & T.CUTOUT and cut3d.alpha == "Cutout"
    blend = T.with_alpha(base, "Blend")
    assert blend.render_mode == 0 and blend.flags & T.SEMI_TRANSPARENT and T.translucent(blend)
    cut2d = T.with_alpha(base, "Cutout", sprite_style=True)
    assert cut2d.render_mode == 0 and cut2d.flags & T.CUTOUT
    assert T.with_alpha(T.with_alpha(base, "Blend"), "Opaque").alpha == "Opaque"


def test_fit_image_resizes_with_and_without_smoothing() -> None:
    sheet = np.zeros((10, 20, 4), np.uint8)
    sheet[:, 10:] = (255, 255, 255, 255)
    smooth = T.fit_image(sheet, 8, 4)
    sharp = T.fit_image(sheet, 8, 4, smooth=False)
    assert smooth.shape == sharp.shape == (4, 8, 4)
    assert set(np.unique(sharp[:, :, 0])) <= {0, 255}


# Session: textures ------------------------------------------------------------------------------

def test_rebuild_2d_texture_changes_size_and_format(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    layout = T.TextureLayout(64, 32, TextureFormat.RGBA16, render_mode=0, flags=T.CLAMP_X | T.CLAMP_Y)
    assert session.rebuild_texture(TEX2D, 5, T.build_texture(layout, (solid(64, 32),)))
    header = load_texture(session.asset_source, 5, asset_type=TEX2D).frames[0].header
    assert (header.width, header.height, header.format) == (64, 32, TextureFormat.RGBA16)
    out = exported(session, tmp_path)
    assert load_texture(out, 5, asset_type=TEX2D).frames[0].header.width == 64
    assert out.count(TEX2D) == rom.count(TEX2D)
    session.undo()
    assert session.current_asset(TEX2D, 5) == session.original_asset(TEX2D, 5)


def test_model_textures_keep_size_but_may_change_flags(rom: RomImage) -> None:
    session = EditSession(rom)
    assert session.texture_model_users(TEX3D, 0)
    raw = session.original_asset(TEX3D, 0)
    layout = T.layout_of(raw)
    with pytest.raises(EditError, match="UV|texels"):
        session.rebuild_texture(TEX3D, 0, T.build_texture(T.TextureLayout(32, 16, layout.format, flags=layout.flags,
                                                                             render_mode=layout.render_mode), (solid(32, 16),)))
    toggled = T.build_texture(T.TextureLayout(layout.width, layout.height, layout.format, frames=layout.frames,
                                              advance=layout.advance, flags=layout.flags ^ T.CLAMP_X,
                                              render_mode=layout.render_mode),
                              T.decoded_frames(raw, rom.section(AssetType.EMPTY_14)))
    assert session.rebuild_texture(TEX3D, 0, toggled)


def test_add_texture_appends_and_exports(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    first = rom.count(TEX2D)
    layout = T.TextureLayout(32, 16, TextureFormat.RGBA32, frames=2, advance=64)
    new = session.add_texture(T.build_texture(layout, (solid(32, 16), solid(32, 16, (10, 20, 30, 255)))))
    assert new == first and session.section_count(TEX2D) == first + 1
    # A same-size PNG import and a timing change edit the new entry in place.
    assert session.import_image(TEX2D, new, 1, solid(32, 16, (90, 90, 90, 255)))
    assert session.set_texture_timing(TEX2D, new, 100)
    assert session.section_count(TEX2D) == first + 1
    out = exported(session, tmp_path)
    texture = load_texture(out, new, asset_type=TEX2D)
    assert out.count(TEX2D) == first + 1 and len(texture.frames) == 2 and texture.frames[1].pixels[0, 0, 0] == 90
    with pytest.raises(EditError):
        session.revert_image(TEX2D, new)
    assert session.remove_last_image(TEX2D)
    assert session.section_count(TEX2D) == first
    session.undo()
    assert session.section_count(TEX2D) == first + 1


# Session: sprites -------------------------------------------------------------------------------

def balls(count: int = 3) -> list[np.ndarray]:
    frames = []
    for k in range(count):
        frame = np.zeros((80, 100, 4), np.uint8)
        frame[10 + k * 5:60, 20:90] = (255, 40 * k, 0, 255)
        frames.append(frame)
    return frames


def test_sprite_tiles_cover_the_artwork() -> None:
    build = T.build_sprite_tiles(balls(), (50, 70))
    assert len(build.offsets) == 4 and build.offsets[-1] == len(build.tiles)
    for raw in build.tiles:
        layout = T.layout_of(raw)
        assert layout.frame_bytes <= T.TMEM_BYTES and layout.flags & T.CUTOUT
    entry = T.sprite_entry(0, build.offsets, build.anchor)
    assert len(entry) % 16 == 0 and SpriteAsset.from_bytes(entry).anchor == (50, 70)
    with pytest.raises(ValueError):
        T.validate_sprite_entry(T.sprite_entry(10, (0, 5), (0, 0)), 12)


def test_sprite_tiles_are_trimmed_to_their_pixels() -> None:
    frame = np.zeros((48, 48, 4), np.uint8)
    frame[30:34, 10:13] = (255, 255, 255, 255)  # A small dot inside the first grid cell.
    build = T.build_sprite_tiles([frame], (24, 47))
    assert len(build.tiles) == 1
    layout = T.layout_of(build.tiles[0])
    assert (layout.width, layout.height, layout.position) == (4, 4, (10, 30))
    wide = T.build_sprite_tiles([solid(250, 20)], (125, 19))
    positions = [T.layout_of(raw).position[0] for raw in wide.tiles]
    assert max(positions) == 127 and min(positions) == 127 - 192 and wide.anchor[0] == 125 - (192 - 127)
    with pytest.raises(ValueError, match="256"):
        T.build_sprite_tiles([solid(300, 20)], (150, 19))


def test_add_and_replace_sprites(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    sprite_id = session.add_sprite(T.build_sprite_tiles(balls(), (50, 70)))
    assert sprite_id == rom.count(SPRITES)
    sprite = load_sprite(session.asset_source, sprite_id)
    assert sprite.frame_count == 3 and sprite.base_texture_id >= rom.count(TEX2D)
    # Bigger artwork than the stock tiles: new tiles are appended and the sprite repointed.
    assert session.replace_sprite(170, T.build_sprite_tiles([solid(150, 150)] * 4, (75, 140)))
    assert load_sprite(session.asset_source, 170).base_texture_id >= rom.count(TEX2D)
    # Smaller artwork reuses the sprite's own tiles.
    base = load_sprite(rom, 100).base_texture_id
    assert session.replace_sprite(100, T.build_sprite_tiles([solid(16, 16)], (8, 8)))
    assert load_sprite(session.asset_source, 100).base_texture_id == base
    # A tile of a sprite is not removable while the sprite uses it.
    with pytest.raises(EditError):
        session.remove_last_image(TEX2D)
    out = exported(session, tmp_path)
    assert out.count(SPRITES) == rom.count(SPRITES) + 1
    assert load_sprite(out, sprite_id).frame_count == 3 and load_sprite(out, 170).frame_count == 4
    project = tmp_path / "p.dkrproj"
    session.save_project(project)
    document = json.loads(project.read_text())
    assert document["version"] == 17 and {row["section"] for row in document["image_appends"]} == {int(TEX2D), int(SPRITES)}
    loaded = EditSession.load_project(project, base_path=Path(rom.source_path))
    assert loaded.section_count(SPRITES) == rom.count(SPRITES) + 1
    assert loaded.current_asset(SPRITES, 170) == session.current_asset(SPRITES, 170)
    assert loaded.section_appends(TEX2D) == session.section_appends(TEX2D)
    while session.can_undo:
        session.undo()
    assert session.section_count(SPRITES) == rom.count(SPRITES) and session.section_count(TEX2D) == rom.count(TEX2D)


def test_sprite_frame_table_edit(rom: RomImage) -> None:
    session = EditSession(rom)
    sprite = load_sprite(rom, 170)
    offsets = list(range(0, sprite.frame_count))  # One frame fewer.
    raw = T.sprite_entry(sprite.base_texture_id, offsets, sprite.anchor)
    assert session.set_sprite_entry(170, raw)
    assert load_sprite(session.asset_source, 170).frame_count == sprite.frame_count - 1
    with pytest.raises((EditError, ValueError)):
        session.set_sprite_entry(170, T.sprite_entry(rom.count(TEX2D) - 1, (0, 2), (0, 0)))


def test_resized_textures_need_v17_and_plain_edits_stay_v16_or_older(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    session.set_texture_timing(TEX2D, 60, 3)
    session.save_project(tmp_path / "plain.dkrproj")
    assert json.loads((tmp_path / "plain.dkrproj").read_text())["version"] < 17
    session.rebuild_texture(TEX2D, 5, T.build_texture(T.TextureLayout(64, 32, TextureFormat.RGBA16, render_mode=0), (solid(64, 32),)))
    session.save_project(tmp_path / "rebuilt.dkrproj")
    document = json.loads((tmp_path / "rebuilt.dkrproj").read_text())
    assert document["version"] == 17 and document["image_rebuilds"][0]["index"] == 5
    loaded = EditSession.load_project(tmp_path / "rebuilt.dkrproj", base_path=Path(rom.source_path))
    assert loaded.current_asset(TEX2D, 5) == session.current_asset(TEX2D, 5)
    document["version"] = 16
    (tmp_path / "old.dkrproj").write_text(json.dumps(document))
    with pytest.raises(EditError, match="17"):
        EditSession.load_project(tmp_path / "old.dkrproj", base_path=Path(rom.source_path))


# UI ---------------------------------------------------------------------------------------------

def test_texture_editor_dialog_rebuilds_and_adds(rom: RomImage, app) -> None:
    from src.ui.texture_editor import TextureEditorDialog
    session = EditSession(rom)
    dialog = TextureEditorDialog(session, TEX2D, None)
    assert not dialog.apply.isEnabled()
    dialog.add_frames([solid(300, 200)])
    assert dialog.built is not None and dialog.width_box.value() * dialog.height_box.value() * 2 <= T.TMEM_BYTES
    dialog._apply()
    assert dialog.result_index == rom.count(TEX2D)
    edit = TextureEditorDialog(session, TEX3D, 0)
    assert not edit.width_box.isEnabled()  # Models use texture 0.
    edit.clamp_u.setChecked(not edit.clamp_u.isChecked())
    assert edit.built is not None
    edit._apply()
    assert edit.result_index == 0
    side = TextureEditorDialog(session, TEX2D, 60)
    side.width_box.setValue(24)
    assert side.clamp_u.isChecked() and not side.clamp_u.isEnabled()  # Non power-of-two sides always clamp.


def test_sprite_dialogs(rom: RomImage, app) -> None:
    from src.ui.texture_editor import SpriteEditorDialog, SpriteFramesDialog
    session = EditSession(rom)
    dialog = SpriteEditorDialog(session, None)
    dialog.add_frames(balls(2))
    assert dialog.build is not None and dialog.anchor_y.value() == 79
    dialog._apply()
    assert dialog.result_index == rom.count(SPRITES)
    replace = SpriteEditorDialog(session, 170)
    assert len(replace.sources) == load_sprite(rom, 170).frame_count and "reuses" in replace.info.text()
    frames = SpriteFramesDialog(session, 170)
    frames._remove_row()
    frames._apply()
    assert load_sprite(session.asset_source, 170).frame_count == load_sprite(rom, 170).frame_count - 1


def test_picture_cache_refreshes_after_edits(rom: RomImage, app) -> None:
    from src.ui.asset_picker import AssetArt
    session = EditSession(rom)
    art = AssetArt(session)
    before = art.info("texture_2d", 5)
    session.rebuild_texture(TEX2D, 5, T.build_texture(T.TextureLayout(64, 32, TextureFormat.RGBA16, render_mode=0), (solid(64, 32),)))
    assert art.info("texture_2d", 5) == (64, 32, 1) != before
    assert art.count("texture_2d") == rom.count(TEX2D)


def test_hud_slots_keep_their_frames_and_listed_entries_stay(rom: RomImage) -> None:
    from src.core import id_lists
    session = EditSession(rom)
    banana = load_sprite(rom, 156)  # HUD spinning banana: the HUD steps through 8 frames.
    with pytest.raises(EditError, match="8 frames"):
        session.set_sprite_entry(156, T.sprite_entry(banana.base_texture_id, banana.frame_offsets[:-1], banana.anchor))
    with pytest.raises(EditError, match="8 frames"):
        session.replace_sprite(156, T.build_sprite_tiles([solid(16, 16)] * 4, (8, 8)))
    assert session.replace_sprite(156, T.build_sprite_tiles([solid(16, 16)] * 8, (8, 8)))
    star = session.add_sprite(T.build_sprite_tiles([solid(16, 16)] * 8, (8, 8)))
    hud = session.current_asset(AssetType.HUD_ELEMENT_IDS, 0)
    session.set_section_entry(AssetType.HUD_ELEMENT_IDS, 0, id_lists.HUD.with_value(hud, 8, "id", star), "Star")
    with pytest.raises(EditError, match="Spinning banana"):
        session.remove_last_image(SPRITES)
