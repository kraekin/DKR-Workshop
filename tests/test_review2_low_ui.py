"""The low bugs of the second code review (2026-12-22), window side. Every test failed before its fix,
except the controls marked as such."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image
import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from src.core.editing import EditSession
from src.core.rom import AssetType, RomImage
from src.ui.asset_picker import AssetPicker
from src.ui.audio_browser import EFFECTS, SONGS, SOUNDS, AudioBrowser, LevelMusic
from src.ui.data_editor import GameDataWindow
from src.ui.global_objects import GlobalObjectsDialog
from src.ui.model_editor import ModelEditorDialog
from src.ui.texture_editor import SpriteEditorDialog, TextureEditorDialog

TEX2D, TEX3D = AssetType.TEXTURES_2D, AssetType.TEXTURES_3D


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    QApplication.instance() or QApplication([])
    return EditSession(rom)


# 30. Damaged PNGs ---------------------------------------------------------------------------------

@pytest.mark.parametrize('sprite', [False, True], ids=['texture', 'sprite'])
def test_every_damaged_png_is_named(session: EditSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sprite: bool) -> None:
    Image.new('RGBA', (16, 16), (255, 0, 0, 255)).save(tmp_path / 'good.png')
    for name in ('broken1.png', 'broken2.png'):
        (tmp_path / name).write_bytes(b'not a picture')
    window = SpriteEditorDialog(session, None) if sprite else TextureEditorDialog(session, TEX2D, None)
    monkeypatch.setattr(QFileDialog, 'getOpenFileNames', lambda *_, **__: ([str(p) for p in tmp_path.glob('*.png')], ''))
    window._add_pngs()
    text = window.info.text() + window.problems.text() if not sprite else window.info.text()
    assert len(window.sources) == 1 and 'broken1.png' in text and 'broken2.png' in text
    window.alpha_box.setCurrentIndex((window.alpha_box.currentIndex() + 1) % window.alpha_box.count())
    text = window.info.text() + window.problems.text() if not sprite else window.info.text()
    assert 'broken1.png' not in text  # Said once, not for the rest of the session.
    window.close()


def test_a_huge_png_does_not_stop_the_editor(session: EditSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_review2_low import _huge_png
    path = _huge_png(tmp_path / 'huge.png')
    window = TextureEditorDialog(session, TEX2D, None)
    monkeypatch.setattr(QFileDialog, 'getOpenFileNames', lambda *_, **__: ([str(path)], ''))
    window._add_pngs()
    assert not window.sources and 'huge.png' in window.problems.text()
    window.close()


# 31. Game Data pictures ---------------------------------------------------------------------------

def _paint(session: EditSession, section: AssetType, index: int) -> None:
    from src.core.textures import load_texture
    pixels = np.array(load_texture(session.asset_source, index, asset_type=section).frames[0].pixels)
    pixels[...] = (255, 0, 255, 255)
    assert session.import_image(section, index, 0, pixels)


def test_game_data_pictures_follow_an_image_edit(session: EditSession) -> None:
    window = GameDataWindow(session)

    def picture() -> bytes:
        image = window._thumbnail('texture', 129).pixmap(QSize(64, 32)).toImage()
        return bytes(image.constBits())
    before = picture()
    assert picture() == before
    _paint(session, TEX2D, 129)
    window.refresh()
    changed = picture()
    assert changed != before
    session.undo()
    window.refresh()
    assert picture() == before
    window.close()


def test_the_text_preview_follows_a_font_edit(session: EditSession) -> None:
    window = GameDataWindow(session)
    window.select_entry(AssetType.GAME_TEXT, 3)
    glyphs = window.text_page.glyphs
    glyphs.refresh()
    before = bytes(glyphs.glyph(0, ord('A')).constBits())
    font = glyphs.fonts[0]
    _paint(session, TEX2D, font.textures[font.glyphs[ord('A') - 0x20][0]])
    window.refresh()
    glyphs.refresh()
    assert bytes(glyphs.glyph(0, ord('A')).constBits()) != before
    window.close()


# 32. Ctrl+Z ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('kind', [GameDataWindow, ModelEditorDialog, GlobalObjectsDialog])  # The first is a control.
def test_ctrl_z_asks_for_an_undo(session: EditSession, kind) -> None:
    window = kind(session)
    window.show()
    window.activateWindow()
    assert QTest.qWaitForWindowActive(window)
    asked = []
    window.history_requested.connect(asked.append)
    window.setFocus()
    QTest.keyClick(window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(window, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert asked == [False, True]
    window.close()


# 33. Lists ----------------------------------------------------------------------------------------

def test_open_its_sound_shows_the_sound_with_a_filter_typed(session: EditSession) -> None:
    browser = AudioBrowser(session, lambda: [])
    index = next(i for i, effect in enumerate(session.audio.effects) if effect.sound)
    browser.select(EFFECTS, index)
    browser.search.setText(str(index))
    browser._open_effect_sound()
    tab, number = browser.current()
    assert (tab, number) == (SOUNDS, session.audio.effects[index].sound)
    assert not browser.trees[SOUNDS].currentItem().isHidden()
    browser.shutdown()
    browser.close()


def test_the_levels_line_follows_a_level_edit(session: EditSession) -> None:
    levels = [LevelMusic('One (1)', 5, 0xFFFF, 16, 1)]
    browser = AudioBrowser(session, lambda: levels)
    browser.select(SONGS, 5)
    assert 'One (1)' in browser.facts.text()
    levels[:] = [replace(levels[0], song=6)]
    browser.refresh()  # The main window calls this after every edit.
    assert 'One (1)' not in browser.facts.text()
    levels[:] = [replace(levels[0], song=5)]
    browser.refresh()
    assert 'One (1)' in browser.facts.text()
    browser.shutdown()
    browser.close()


def test_enter_in_the_asset_picker_takes_what_was_typed(session: EditSession) -> None:
    from src.core.references import TEXTURE_2D
    picker = AssetPicker(session, (TEXTURE_2D,), (TEXTURE_2D, 3))
    picker.show()
    picker.search.setFocus()
    QTest.keyClicks(picker.search, '70')  # Also finds 170, 270 and so on.
    QTest.keyClick(picker.search, Qt.Key.Key_Return)
    assert picker.result_value == (TEXTURE_2D, 70)


def test_a_section_page_offers_no_copy(session: EditSession) -> None:
    window = GameDataWindow(session)
    window.select_entry(AssetType.PARTICLES, 3)
    assert window.add_copy.isEnabled()  # Control.
    window.select_entry(AssetType.PARTICLES)
    assert window.index is None and not window.add_copy.isEnabled()
    window.select_entry(AssetType.PARTICLES, 3)
    window._show_nothing()
    assert not window.add_copy.isEnabled()
    window.close()


# 37. Long animations ------------------------------------------------------------------------------

def _frames_shown(frames: int, advance: int) -> set[int]:
    """The frames a track shows (tracks.c:1297-1308, :1950, textures_sprites.c:704): the place is kept in 8 bits."""
    seen, offset, misc = set(), 0, 0
    for _ in range(20000):
        place = offset << 6 | misc
        place += advance * 2
        while place >= frames << 8:
            place -= frames << 8
        offset, misc = place >> 6 & 0xFF, place & 0x3F
        shift = offset << 14
        seen.add(shift >> 16 if shift < frames << 16 else 0)
    return seen


def test_the_editor_says_when_later_frames_never_show(session: EditSession) -> None:
    assert _frames_shown(64, 40) == set(range(64)) and max(_frames_shown(65, 40)) == 63
    for section, frames, warned in ((TEX3D, 65, True), (TEX3D, 64, False), (TEX2D, 65, False)):
        window = TextureEditorDialog(session, section, 0)
        window.sources = [window.sources[0]] * frames
        window._rebuild()
        assert window.built is not None and ('first 64' in window.problems.text()) == warned
        window.close()
