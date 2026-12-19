"""Phase 2 review fixes: draft dialogs, main-window recovery and viewport behaviour."""
from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QAbstractItemView, QApplication, QSpinBox

from src.core.editing import EditError, EditSession
from src.core.rom import RomImage
from src.renderer.camera import Camera
from src.ui import draft_guard
from src.ui.draft_guard import DraftDialog

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def rom_path() -> Path:
    paths = list(ROOT.glob('*.z64'))
    if not paths:
        pytest.skip('Local original Rev1 ROM absent')
    return paths[0]


class Draft(DraftDialog):
    dirty = False

    def has_draft(self) -> bool:
        return self.dirty


def press_escape(widget) -> None:
    widget.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))


def test_escape_asks_only_when_a_draft_exists(app, monkeypatch) -> None:
    asked: list[str] = []
    answer = [False]
    monkeypatch.setattr(draft_guard, 'confirm_discard', lambda parent, label: asked.append(label) or answer[0])
    dialog = Draft()
    rejected: list[bool] = []
    dialog.rejected.connect(lambda: rejected.append(True))
    press_escape(dialog)
    assert rejected == [True] and asked == []

    dialog.dirty = True
    press_escape(dialog)
    assert rejected == [True] and asked == ['changes']
    answer[0] = True
    dialog.request_close()
    assert rejected == [True, True]
    # Code paths (Apply, tests, tear-down) still close without asking.
    dialog.reject()
    assert len(asked) == 2
    dialog.deleteLater()


def test_close_box_is_ignored_when_discard_is_cancelled(app, monkeypatch) -> None:
    monkeypatch.setattr(draft_guard, 'confirm_discard', lambda parent, label: False)
    dialog = Draft()
    dialog.dirty = True
    dialog.show()
    assert not dialog.close()
    assert dialog.isVisible()
    dialog.dirty = False
    assert dialog.close()
    dialog.deleteLater()


def test_course_builder_draft_tracks_history(app, monkeypatch) -> None:
    from src.ui.course_builder import CourseBuilder
    builder = CourseBuilder(EditSession(RomImage.from_file(rom_path())), 5)
    try:
        assert isinstance(builder, DraftDialog)
        assert not builder.has_draft()
        spin = next(w for w in builder._widgets.values() if isinstance(w, QSpinBox) and w.value() < w.maximum())
        spin.setValue(spin.value() + 1)
        assert builder.has_draft()
        asked: list[str] = []
        monkeypatch.setattr(draft_guard, 'confirm_discard', lambda parent, label: asked.append(label) or False)
        press_escape(builder)
        assert asked == ['course draft']
        spin.setValue(spin.value() - 1)
        assert not builder.has_draft()
    finally:
        builder.reject()
        builder.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('module, name', [('src.ui.model_editor', 'ModelEditorDialog'),
                                          ('src.ui.global_objects', 'GlobalObjectsDialog'),
                                          ('src.ui.course_names', 'CourseNamesDialog')])
def test_other_draft_editors_use_the_guard(app, module, name) -> None:
    import importlib
    cls = getattr(importlib.import_module(module), name)
    assert issubclass(cls, DraftDialog)
    dialog = cls.__new__(cls)
    dialog.drafts = {}
    assert not cls.has_draft(dialog)
    dialog.drafts = {1: b'x'}
    assert cls.has_draft(dialog)


@pytest.fixture
def window(app):
    from src.ui.main_window import MainWindow
    path = rom_path()
    widget = MainWindow()
    assert widget.load_rom(path, show_errors=False)
    widget.level_panel.select_level(5)
    yield widget
    widget.edit_session = None
    widget.viewport._timer.stop()
    widget.viewport.cleanup()
    widget.deleteLater()
    app.processEvents()


def test_revert_errors_are_shown(window, monkeypatch) -> None:
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr('src.ui.main_window.QMessageBox.warning', lambda parent, title, text, *a: shown.append((title, text)))

    def refuse(*_):
        raise EditError('refused for test')
    for name in ('revert_minimap', 'revert_track_geometry', 'revert_track_materials', 'restore_stock_track', 'revert_object'):
        monkeypatch.setattr(window.edit_session, name, refuse)
    window._revert_minimap()
    window._revert_geometry()
    window._revert_materials()
    window._restore_stock_track()
    window.viewport.set_selection((0,), 0)
    window._revert_selected()
    assert [title for title, _ in shown] == ['Cannot revert minimap', 'Cannot revert geometry', 'Cannot revert materials',
                                            'Cannot restore the original track', 'Cannot revert object']
    assert all(text == 'refused for test' for _, text in shown)


def test_viewport_pick_keeps_tools_tab(window) -> None:
    inspector = window.object_inspector
    inspector.tabs.setCurrentWidget(inspector.tools)
    window.viewport.set_selection((0,), 0)
    window._select_picked_object(0)
    assert inspector.tabs.currentWidget() is inspector.tools
    inspector.tabs.setCurrentIndex(0)
    window._select_picked_object(0)
    assert inspector.tabs.currentIndex() == 1


def test_level_change_clears_render_error(window) -> None:
    window.viewport._fail(RuntimeError('test failure'))
    assert window.viewport.render_error == 'test failure'
    assert not window.viewport._timer.isActive()
    window.level_panel.select_level(6)
    assert window.viewport.render_error is None
    assert window.viewport._timer.isActive()


def test_failed_level_load_clears_object_panels(window, monkeypatch) -> None:
    window.viewport.set_selection((0,), 0)
    window._update_placement()
    assert window.object_inspector.routes.obj is not None or window._selected_entries()

    def broken(*_):
        raise ValueError('broken track for test')
    monkeypatch.setattr(window.edit_session, 'track_model', broken)
    monkeypatch.setattr('src.ui.main_window.QMessageBox.warning', lambda *a: None)
    window.level_panel.select_level(6)
    assert window._selected_entries() == ()
    assert window.object_inspector.routes.obj is None
    assert not window.duplicate_objects_action.isEnabled()


def test_menu_undo_discards_typed_coordinate(window, monkeypatch) -> None:
    inspector = window.object_inspector
    obj = window.current_objects[0]
    window.viewport.set_selection((0,), 0)
    inspector.set_selection((0,), 0)
    moved = (obj.position[0] + 10, obj.position[1], obj.position[2])
    window._apply_edit(obj.key, 'position', None, moved)
    assert window.edit_session.current_map(obj.key[0]).objects[obj.key[1]].position == moved
    spin = inspector.coordinates[0]
    assert spin.value() == moved[0]
    spin.lineEdit().setText(f'X {moved[0] + 500}')
    monkeypatch.setattr('src.ui.main_window.QApplication.focusWidget', staticmethod(lambda: spin.lineEdit()))
    window._undo()
    assert window.edit_session.current_map(obj.key[0]).objects[obj.key[1]].position == obj.position
    assert not window.edit_session.can_undo


def test_menu_undo_closes_cell_editor_without_commit(window, monkeypatch) -> None:
    from PySide6.QtWidgets import QAbstractItemDelegate
    view = window.object_inspector.properties
    calls: list[object] = []

    class Delegate:
        class closeEditor:  # noqa: N801 - mirrors the Qt signal name
            @staticmethod
            def emit(editor, hint):
                calls.append((editor, hint))
    editor = QSpinBox(view.viewport())
    monkeypatch.setattr(view, 'state', lambda: QAbstractItemView.State.EditingState)
    monkeypatch.setattr(view, 'itemDelegate', lambda: Delegate)
    monkeypatch.setattr('src.ui.main_window.QApplication.focusWidget', staticmethod(lambda: editor.lineEdit()))
    window._discard_editor()
    assert calls == [(editor, QAbstractItemDelegate.EndEditHint.NoHint)]
    editor.deleteLater()


def test_ctrl_on_centre_handle_starts_snapping_drag(window, monkeypatch) -> None:
    viewport = window.viewport
    viewport.mouse_move_enabled = True
    viewport.transform_mode = 'Move'
    viewport.route_lane = -1
    viewport.set_selection((0,), 0)
    monkeypatch.setattr(viewport, 'translation_handle_at', lambda x, y: -1)
    monkeypatch.setattr(viewport, 'lane_at', lambda x, y: None)
    monkeypatch.setattr(viewport, 'grabMouse', lambda: None)
    point = QPointF(viewport.width() / 2, viewport.height() / 2)
    event = QMouseEvent(QMouseEvent.Type.MouseButtonPress, point, point, Qt.MouseButton.LeftButton,
                        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
    viewport.mousePressEvent(event)
    assert viewport._drag is not None
    assert viewport.selected_objects == (0,)
    viewport.finish_object_drag(cancel=True)


def test_fit_keeps_fov_and_cinematic_release_keeps_user_settings(window) -> None:
    camera = Camera()
    camera.fov = 42.0
    camera.fit_bounds(np.zeros(3, np.float32), np.ones(3, np.float32) * 100, 1.5)
    assert camera.fov == 42.0

    viewport = window.viewport
    viewport._saved_cinematic_camera = copy.deepcopy(viewport.camera)
    viewport.camera = copy.deepcopy(viewport.camera)
    viewport.cinematic_camera = 1
    viewport.set_camera_speed(250)
    viewport.camera.fov = 33.0
    speed = viewport.camera.speed
    viewport.release_cinematic_camera()
    assert viewport.cinematic_camera == -1
    assert (viewport.camera.speed, viewport.camera.fov) == (speed, 33.0)


def test_preview_bounds_scale_camera_speed(app) -> None:
    from src.renderer.viewport import Viewport
    viewport = Viewport()
    try:
        viewport.set_preview_bounds(np.zeros(3, np.float32), np.full(3, 10.0, np.float32))
        small = viewport.camera.speed
        viewport.set_preview_bounds(np.zeros(3, np.float32), np.full(3, 1000.0, np.float32))
        assert viewport.camera.speed > small * 50
    finally:
        viewport._timer.stop()
        viewport.deleteLater()


def test_idle_tick_does_not_redraw(window, monkeypatch) -> None:
    viewport = window.viewport
    updates: list[int] = []
    monkeypatch.setattr(viewport, 'update', lambda *a: updates.append(1))
    monkeypatch.setattr(viewport, 'isVisible', lambda: True)
    monkeypatch.setattr(viewport, 'hasFocus', lambda: True)
    viewport._keys.clear()
    viewport.preview_playing = False
    viewport._tick()
    assert updates == []
    viewport._keys.add(Qt.Key.Key_W)
    viewport._tick()
    assert updates == [1]
    viewport._keys.clear()
    viewport.continuous_redraw = True
    viewport._tick()
    assert updates == [1, 1]
    viewport.continuous_redraw = False


def test_workers_report_unexpected_errors(app) -> None:
    from src.ui.track_import_dialog import TrackCompileWorker
    from src.ui.track_rebuild_dialog import StockRebuildWorker

    class BrokenRom:
        def read_asset(self, *_args, **_kwargs):
            raise RuntimeError('unexpected for test')
    worker = StockRebuildWorker(BrokenRom(), (0,), None)
    results: list[tuple] = []
    worker.completed.connect(lambda *args: results.append(args))
    worker.run()
    assert len(results) == 1 and results[0][2] is False
    assert 'unexpected RuntimeError: unexpected for test' in results[0][1]

    compile_worker = TrackCompileWorker(None, b'', b'', (), {}, {}, None, 'Automatic', 0, None)
    compile_worker.run()
    assert compile_worker.result is None
    assert compile_worker.error.startswith('Unexpected ')
