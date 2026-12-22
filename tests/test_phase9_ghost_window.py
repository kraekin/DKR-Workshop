"""Phase 9: the T.T. Ghosts window."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from src.core import tt_ghosts as tt
from src.core.editing import EditSession
from src.core.rom import RomImage
from src.renderer.viewport import Viewport
from src.ui.data_editor import GameDataWindow
from src.ui.ghost_window import GhostWindow

ANCIENT_LAKE = 5


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture()
def window(rom: RomImage):
    app = QApplication.instance() or QApplication([])
    session, viewport = EditSession(rom), Viewport()
    made = GhostWindow(session, viewport, ANCIENT_LAKE, lambda _vehicle: None)
    made.show()
    app.processEvents()
    yield made
    made.close()
    viewport.close()


def test_opens_on_the_shown_track(window: GhostWindow) -> None:
    overlay = window.viewport.ghost
    assert window.ghost.level == ANCIENT_LAKE and window.finish.text() == "1:01.28" and window.unlock.text() == "1:07.00"
    assert overlay.ghost is window.ghost and overlay.pose is not None and overlay.center is None
    assert window.table.rowCount() == len(window.ghost.nodes) and window.table.item(1, 1).text() == "-1726"
    assert not window.revert_button.isEnabled() and window.warning.isHidden()
    window.set_level(0)  # A level without a ghost.
    assert overlay.ghost is None and window.ghost.level == ANCIENT_LAKE
    window.set_level(3)
    assert window.ghost.level == 3 and overlay.ghost is window.ghost
    window.close()
    assert not window.isVisible() and overlay.ghost is None


def test_choosing_a_ghost_asks_for_its_level(window: GhostWindow) -> None:
    asked: list[int] = []
    window.level_requested.connect(asked.append)
    window.list.setCurrentItem(window.list.topLevelItem(0))
    assert asked == [3]


def test_dragging_a_node_is_one_undo_step(window: GhostWindow) -> None:
    before, index = window.ghosts, window.index
    changes: list[int] = []
    window.data_changed.connect(lambda: changes.append(1))
    window.viewport.ghost_node_picked.emit(20)
    x, y, z = before[index].nodes[20][:3]
    assert window.table.currentRow() == 20 and window.viewport.ghost.selected == 20
    for step in (10, 50):
        window.viewport.ghost_drag_preview.emit((x + step, y, z))
        assert window.viewport.ghost.ghost.nodes[20].x == x + step and window.session.undo_label != "Move node"
    window.viewport.ghost_drag_finished.emit(True)
    assert not window.session.can_undo and window.viewport.ghost.ghost == before[index]
    window.viewport.ghost_drag_preview.emit((x + 50, y, z))
    window.viewport.ghost_drag_finished.emit(False)
    assert changes == [1] and window.ghosts[index] == tt.moved(before[index], 20, (x + 50, y, z), 3)
    assert window.revert_button.isEnabled() and window.table.currentRow() == 20
    window.session.undo()
    window.refresh()
    assert window.ghosts == before and not window.session.can_undo


def test_fields_and_cells(window: GhostWindow) -> None:
    window.finish.editingFinished.emit()
    window.unlock.editingFinished.emit()
    assert not window.session.can_undo  # Untouched fields change nothing.
    window.finish.setText("0:55")
    window.finish.editingFinished.emit()
    assert window.ghost.time == 3300 and len(window.ghost.nodes) == 138
    window.match_speed.setChecked(False)
    window.finish.setText("0:50")
    window.finish.editingFinished.emit()
    assert window.ghost.time == 3000 and len(window.ghost.nodes) == 138
    for text in ("soon", "20:00", "0"):
        window.finish.setText(text)
        window.finish.editingFinished.emit()
        assert window.ghost.time == 3000 and window.finish.text() == "0:50.00" and window.message.text()
    window.unlock.setText("0:49")
    window.unlock.editingFinished.emit()
    assert tt.unlock_time(window.session, ANCIENT_LAKE) == 2940 and "already beaten" in window.warning.text()
    window.spread.setValue(0)
    window.table.item(4, 2).setText("77")
    assert window.ghost.nodes[4].y == 77
    window.table.item(4, 4).setText("-90°")
    assert window.ghost.nodes[4].yaw == -0x4000
    window.table.item(4, 1).setText("far")
    assert window.table.item(4, 1).text() == str(window.ghost.nodes[4].x) and "not a number" in window.message.text()


def test_moving_a_ghost_to_another_track(window: GhostWindow) -> None:
    asked: list[int] = []
    window.level_requested.connect(asked.append)
    window.track.setCurrentIndex(window.track.findData(3))
    window._target_changed()
    assert window.ghost.level == 3 and asked == [3] and "never used" in window.warning.text()


def test_import(window: GhostWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other, refused = window.ghosts[0], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: refused.append(args[-1]))
    for name, text in (("run.json", tt.to_json(other)), ("run.csv", tt.to_csv(other))):
        (tmp_path / name).write_text(text, encoding="utf-8")
        assert window.import_file(tmp_path / name)
        assert window.ghost == replace(window.ghost, level=ANCIENT_LAKE, time=other.time, nodes=other.nodes)
        window.session.undo()
        window.refresh()
    (tmp_path / "bad.json").write_bytes(b"\xff\xfe{")
    (tmp_path / "bad.mpk").write_bytes(b"no")
    assert not window.import_file(tmp_path / "bad.json") and not window.import_file(tmp_path / "bad.mpk")
    assert not window.import_file(tmp_path / "missing.json") and len(refused) == 3
    saved = (replace(other, character=2), replace(window.ghost, character=1, time=3000))
    monkeypatch.setattr(tt, "pak_ghosts", lambda data: saved)
    offered: list[list[str]] = []
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (offered.append(args[3]) or args[3][0], True))
    assert window.import_file(tmp_path / "bad.mpk")
    assert "Ancient Lake" in offered[0][0] and window.ghost.time == 3000 and window.ghost.character == 9


def test_playback(window: GhostWindow) -> None:
    window.slider.setValue(600)
    assert window.viewport.ghost.pose == tt.pose(window.ghost, 600) and window.clock.text() == "0:10.00 of 1:01.28"
    window.play.setChecked(True)
    window._started -= 1000
    window._tick()
    assert not window.play.isChecked() and window.slider.value() == window.slider.maximum()


def test_audio_browser_closes(rom: RomImage) -> None:
    from src.ui.audio_browser import AudioBrowser
    QApplication.instance() or QApplication([])
    browser = AudioBrowser(EditSession(rom), lambda: [])
    for leave in (browser.close, browser.reject):
        browser.show()
        leave()
        assert not browser.isVisible()
    browser.shutdown()


def test_game_data_window_lists_the_ghosts(rom: RomImage) -> None:
    QApplication.instance() or QApplication([])
    window = GameDataWindow(EditSession(rom))
    window.select_entry(tt.GHOSTS, 0)
    assert "Fossil Canyon" in window._entry_name(tt.GHOSTS, 0)
    window.close()
