"""The medium bugs of the second code review (2026-12-22), window side. Every test failed before its fix,
except a few parameter values that were already right."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from src.core import audio_edit, texture_editing
from src.core.audio_encode import Prepared
from src.core.editing import EditSession
from src.core.rom import AssetType, RomImage
from src.core.textures import SpriteAsset, TextureFormat
from src.ui.audio_browser import INSTRUMENTS, SONGS, AudioBrowser
from src.ui.data_editor import GameDataWindow
from src.ui.global_objects import GlobalObjectsDialog
from src.ui.main_window import MainWindow
from src.ui.model_editor import ModelEditorDialog
from src.ui.texture_editor import SpriteEditorDialog, TextureEditorDialog

TEXT = AssetType.GAME_TEXT


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    QApplication.instance() or QApplication([])
    return EditSession(rom)


def _undo_through(window, session: EditSession) -> None:
    window.history_requested.connect(lambda redo: session.redo() if redo else session.undo())
    window._history(False)


# 8. Undo of the newest entry ----------------------------------------------------------------------

def test_undoing_a_new_model_keeps_the_model_editor_working(session: EditSession) -> None:
    session.add_object_model(5)
    window = ModelEditorDialog(session, session.object_model_count - 1)
    _undo_through(window, session)
    assert window.current == session.object_model_count - 1 and not window._loading
    window.close()


def test_undoing_a_new_type_keeps_the_object_window_working(session: EditSession) -> None:
    session.add_object_type(5, 'Copy')
    window = GlobalObjectsDialog(session, session.object_header_count - 1)
    _undo_through(window, session)
    assert window.current == session.object_header_count - 1 and not window._loading
    window.close()


# 9. Game text -------------------------------------------------------------------------------------

@pytest.fixture()
def data(session: EditSession):
    window = GameDataWindow(session)
    window.show()
    window.select_entry(TEXT, 3)
    yield window
    if hasattr(window, 'drop_drafts'):
        window.drop_drafts()
    window.close()
    window.deleteLater()


def _type_text(window: GameDataWindow) -> str:
    page = window.text_page
    text = page.script.toPlainText()
    word = next(w for w in text.split() if w.isalpha() and len(w) > 3)
    page.script.setPlainText(text.replace(word, word[:-1], 1))
    assert page.apply_button.isEnabled()
    return page.script.toPlainText()


def test_typed_game_text_survives_other_edits(data: GameDataWindow, session: EditSession) -> None:
    typed = _type_text(data)
    session.set_section_entry(AssetType.MISC, 1, bytes(session.current_asset(AssetType.MISC, 1)[:-1]) + b'\x01')
    data.refresh()
    assert data.text_page.script.toPlainText() == typed and data.text_page.apply_button.isEnabled()


def test_typed_game_text_survives_a_look_at_another_entry(data: GameDataWindow, session: EditSession) -> None:
    typed, stock = _type_text(data), session.current_asset(TEXT, 3)
    data.select_entry(TEXT, 4)
    assert not data.text_page.apply_button.isEnabled()
    data.select_entry(AssetType.MISC, 1)
    data.select_entry(TEXT, 3)
    assert data.text_page.script.toPlainText() == typed and data.text_page.apply_button.isEnabled()
    data.text_page.apply_button.click()
    assert session.current_asset(TEXT, 3) != stock and not data.text_page.apply_button.isEnabled()
    data.select_entry(TEXT, 4)
    data.select_entry(TEXT, 3)
    assert not data.text_page.apply_button.isEnabled()


@pytest.mark.parametrize('answer', ['Apply', 'Discard', 'Cancel'])
def test_closing_asks_about_typed_game_text(data: GameDataWindow, session: EditSession, monkeypatch: pytest.MonkeyPatch,
                                            answer: str) -> None:
    stock = session.current_asset(TEXT, 3)
    typed = _type_text(data)
    data.select_entry(TEXT, 4)
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *args, **_: asked.append(args) or getattr(QMessageBox.StandardButton, answer))
    data.close()
    assert len(asked) == 1
    assert data.isVisible() == (answer == 'Cancel')
    assert (session.current_asset(TEXT, 3) != stock) == (answer == 'Apply')
    if answer == 'Cancel':
        data.select_entry(TEXT, 3)
        assert data.text_page.script.toPlainText() == typed


def test_text_that_cannot_be_applied_keeps_the_window_open(data: GameDataWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    data.text_page.script.setPlainText('一')
    data.select_entry(TEXT, 4)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args, **_: QMessageBox.StandardButton.Apply)
    data.close()
    assert data.isVisible() and data.index == 3 and data.text_page.script.toPlainText() == '一'
    assert 'Not changed' in data.status.text()


# 9, 10, 26. The main window -----------------------------------------------------------------------

@pytest.fixture()
def main(rom: RomImage, session: EditSession):
    window = MainWindow()
    window.load_rom(rom.source_path)
    yield window
    if window.game_data is not None and hasattr(window.game_data, 'drop_drafts'):
        window.game_data.drop_drafts()
    if window.audio_browser is not None:
        window.audio_browser.shutdown()
    window.edit_session = None
    window.close()
    window.deleteLater()


def test_saving_asks_about_typed_game_text(main: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    main._show_game_data()
    main.game_data.select_entry(TEXT, 3)
    _type_text(main.game_data)
    main.edit_session.project_path = tmp_path / 'text.dkrproj'
    monkeypatch.setattr(QMessageBox, 'question', lambda *args, **_: QMessageBox.StandardButton.Cancel)
    assert not main._save_project() and not (tmp_path / 'text.dkrproj').exists()
    monkeypatch.setattr(QMessageBox, 'question', lambda *args, **_: QMessageBox.StandardButton.Apply)
    assert main._save_project()
    loaded = EditSession.load_project(tmp_path / 'text.dkrproj')
    assert loaded.current_asset(TEXT, 3) != loaded.original_asset(TEXT, 3)


@pytest.mark.parametrize('typed', [False, True])
def test_saving_stores_an_audio_value_changed_a_moment_ago(main: MainWindow, tmp_path: Path, typed: bool) -> None:
    main._open_audio_browser()
    browser = main.audio_browser
    browser.select(SONGS, 10)
    volume = browser.song_fields.widgets['volume']
    if typed:
        browser.activateWindow()
        assert QTest.qWaitForWindowActive(browser)
        volume.setFocus()
        volume.selectAll()
        assert volume.hasFocus()
        QTest.keyClicks(volume, '12')  # Typed, not yet confirmed with Enter or by leaving the field.
    else:
        volume.setValue(12)
    main.edit_session.project_path = tmp_path / 'audio.dkrproj'
    assert main._save_project()
    assert EditSession.load_project(tmp_path / 'audio.dkrproj').audio.song_settings[10].volume == 12


# 11, 12. Texture and sprite windows ---------------------------------------------------------------

def test_a_side_that_can_repeat_again_repeats_again(session: EditSession) -> None:
    index = next(i for i in range(session.rom.count(AssetType.TEXTURES_2D))
                 if not (layout := texture_editing.layout_of(session.current_asset(AssetType.TEXTURES_2D, i))).clamp_u
                 and layout.width == 32)
    window = TextureEditorDialog(session, AssetType.TEXTURES_2D, index)
    for width in (48, 32):
        window.width_box.setValue(width)
    assert not window.clamp_u.isChecked() and not window.current_layout().clamp_u
    window.clamp_u.setChecked(True)
    for width in (48, 32):
        window.width_box.setValue(width)
    assert window.clamp_u.isChecked()
    window.close()


def test_the_sprite_window_starts_with_the_sprites_own_settings(session: EditSession) -> None:
    seen = set()
    for index in range(session.rom.count(AssetType.SPRITES)):
        sprite = SpriteAsset.from_bytes(session.current_asset(AssetType.SPRITES, index))
        layout = texture_editing.layout_of(session.current_asset(AssetType.TEXTURES_2D, sprite.base_texture_id))
        smooth = bool(layout.flags & texture_editing.ANTI_ALIAS)
        kind = layout.format, layout.alpha, smooth
        if layout.format not in texture_editing.EDIT_FORMATS or kind in seen:
            continue
        seen.add(kind)
        window = SpriteEditorDialog(session, index)
        assert TextureFormat(window.format_box.currentData()) == layout.format, index
        assert window.alpha_box.currentText() == ('Cutout' if layout.alpha == 'Cutout' else 'Blend'), index
        assert window.smooth_edges.isChecked() == smooth, index
        window.close()
    assert len(seen) > 1


# 25. Visibility -----------------------------------------------------------------------------------

def test_a_clicked_camera_row_stays(session: EditSession) -> None:
    from src.ui.visibility_dialog import VisibilityDialog
    window = VisibilityDialog(session, 5, {}, None)
    window.show()
    bounds = window.model.segments[3].bounds
    window.viewport.camera.position = np.add(bounds.minimum, bounds.maximum) / 2.0
    window._follow()
    start = window._camera()
    assert start > 0 and window.follow.isChecked()
    item = window.cameras.topLevelItem(start + 1 if start + 1 < window.cameras.topLevelItemCount() else start - 1)
    window.cameras.scrollToItem(item)
    QTest.mouseClick(window.cameras.viewport(), Qt.MouseButton.LeftButton, pos=window.cameras.visualItemRect(item).center())
    window._follow()
    assert window._camera() == window.cameras.indexOfTopLevelItem(item) and not window.follow.isChecked()
    window.follow.setChecked(True)
    window._follow()
    assert window._camera() == start and window.follow.isChecked()
    window.close()


# 26. Audio imports --------------------------------------------------------------------------------

def _wait(browser: AudioBrowser) -> None:
    for _ in range(600):
        if not browser.tasks:
            return
        QTest.qWait(20)
    raise AssertionError('Audio work did not end')


def _import_into_new_zone(browser: AudioBrowser, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int]:
    """Adds a zone, then starts replacing its sample, up to the background work."""
    session = browser.session
    index = next(i for i, x in enumerate(session.audio.music_bank.instruments) if x is not None and len(x.sounds) == 1)
    sound = session.audio.music_bank.instruments[index].sounds[0]
    audio = session.audio
    zones = replace(audio.music_bank.instruments[index], sounds=(sound, sound))
    session.set_audio(audio_edit.set_instrument(audio, index, zones), 'Add a zone')
    browser.refresh()
    browser.select(INSTRUMENTS, index)
    browser.zones.setCurrentItem(browser.zones.topLevelItem(1))
    samples = (np.sin(np.arange(11025) / 5) * 9000).astype(np.int16)
    prepared = Prepared(samples, None, 11025.0)
    monkeypatch.setattr(browser, 'play', lambda: None)
    monkeypatch.setattr(browser, '_import_wav', lambda title, loop, use: browser.encode(
        prepared, lambda wave: use(wave, prepared, 60.0, 'tone')))
    browser.replace_sample()
    return index, 1


@pytest.mark.parametrize('from_browser', [False, True])
def test_undo_waits_for_an_import(main: MainWindow, monkeypatch: pytest.MonkeyPatch, from_browser: bool) -> None:
    main._open_audio_browser()
    browser, session = main.audio_browser, main.edit_session
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args, **_: None)
    index, zone = _import_into_new_zone(browser, monkeypatch)
    before = session.audio.music_bank.instruments[index].sounds[zone].wave
    if from_browser:
        browser._history(False)
    else:
        main._undo()
    _wait(browser)
    sounds = session.audio.music_bank.instruments[index].sounds
    assert len(sounds) == 2 and sounds[zone].wave != before
    main._undo()
    assert session.audio.music_bank.instruments[index].sounds[zone].wave == before


@pytest.mark.parametrize('late', [False, True])
def test_closing_drops_an_import(session: EditSession, monkeypatch: pytest.MonkeyPatch, late: bool) -> None:
    browser = AudioBrowser(session, lambda: [])
    browser.show()
    _import_into_new_zone(browser, monkeypatch)
    before = session.audio
    if late:  # Finished, but its result not handled yet.
        for task in list(browser.tasks):
            task.wait()
    browser.close()
    _wait(browser)
    assert session.audio is before and not browser.isVisible()
    browser.show()
    assert browser.pages.isEnabled() and not browser.progress.isVisible()
    browser.shutdown()
    browser.close()
