"""Autosave and recovery of unsaved edits, including an editor that is killed."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from src.core.editing import EditSession
from src.core.object_structure import ObjectTemplate
from src.core.recovery import load_recovery, read_info
from src.core.rom import RomImage
from src.ui import autosave as autosave_module
from src.ui.autosave import Autosave, RecoveryDialog
from src.ui.main_window import MainWindow

SPOT = (-1000, 100, -7000)


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')).resolve())


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    QApplication.instance() or QApplication([])
    return EditSession(rom)


def _edit(session: EditSession, step: int = 0) -> tuple[int, int]:
    return session.add_object(73, ObjectTemplate(78), (SPOT[0] + step, *SPOT[1:]))


@pytest.fixture()
def keeper(session: EditSession, tmp_path: Path):
    keeper = Autosave(tmp_path / 'recovery', lambda: (session, 5))
    yield keeper
    keeper.stop()


def _window(rom: RomImage, folder: Path) -> MainWindow:
    window = MainWindow()
    window.start_autosave(folder)
    assert window.load_rom(rom.source_path)
    return window


def _close(window: MainWindow) -> None:
    window.edit_session = None
    window.close()
    window.deleteLater()


def test_a_copy_exists_only_while_edits_are_unsaved(session: EditSession, keeper: Autosave, tmp_path: Path) -> None:
    keeper.check()
    assert not keeper.path.exists()
    _edit(session)
    keeper.check()
    assert keeper.finish() and keeper.path.exists()
    written = keeper.path.stat().st_mtime_ns
    keeper.check()
    assert keeper.finish() and keeper.path.stat().st_mtime_ns == written  # Nothing new.
    session.save_project(tmp_path / 'a.dkrproj', 5)
    keeper.check()
    assert not keeper.path.exists()
    _edit(session, 50)
    keeper.check()
    assert keeper.finish() and keeper.path.exists()
    session.undo()
    keeper.check()
    assert not keeper.path.exists()


def test_a_copy_holds_the_edits_and_leaves_the_project_file_alone(session: EditSession, keeper: Autosave, tmp_path: Path) -> None:
    project = session.save_project(tmp_path / 'a.dkrproj', 5) if _edit(session) else None
    assert project is not None
    saved = project.read_bytes()
    _edit(session, 50)
    keeper.check()
    keeper.finish()
    assert project.read_bytes() == saved
    again = load_recovery(EditSession, read_info(keeper.path))
    assert again._signature() == session._signature() and again.build_rom() == session.build_rom()
    assert again.dirty and again.project_path == project and again.selected_level == 5


def test_a_copy_older_than_the_project_does_not_replace_it(session: EditSession, keeper: Autosave, tmp_path: Path) -> None:
    _edit(session)
    project = session.save_project(tmp_path / 'a.dkrproj', 5)
    _edit(session, 50)
    keeper.check()
    keeper.finish()
    later = read_info(keeper.path).saved + 100
    os.utime(project, (later, later))
    assert read_info(keeper.path).outdated
    assert load_recovery(EditSession, read_info(keeper.path)).project_path is None


def test_a_move_in_progress_waits(session: EditSession, keeper: Autosave) -> None:
    key = _edit(session)
    session.begin_move(key)
    keeper.check()
    assert not keeper.path.exists()
    session.finish_move(cancel=True)
    keeper.check()
    assert keeper.finish() and keeper.path.exists()


def test_a_failure_is_told_once_and_tried_again(session: EditSession, keeper: Autosave, monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[str] = []
    keeper.failed.connect(told.append)
    _edit(session)

    def full(*_):
        def write():
            raise OSError('The disk is full')
        return write
    with monkeypatch.context() as patch:
        patch.setattr(autosave_module, 'recovery_writer', full)
        for _ in range(3):
            keeper.check()
            assert not keeper.finish()
    assert told == ['The disk is full']
    keeper.check()
    assert keeper.finish() and keeper.path.exists()


def test_an_open_editor_keeps_its_copy_to_itself(session: EditSession, keeper: Autosave) -> None:
    _edit(session)
    keeper.check()
    keeper.finish()
    other = Autosave(keeper.folder, lambda: (None, 0))
    assert other.leftovers() == []
    other.stop()


CRASH = """
import os, sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from src.ui.main_window import MainWindow
from src.core.object_structure import ObjectTemplate
app = QApplication([])
window = MainWindow()
window.start_autosave(Path(sys.argv[1]))
assert window.load_rom(Path(sys.argv[2]))
window.edit_session.add_object(73, ObjectTemplate(78), (-1000, 100, -7000))
if sys.argv[3]:
    window.save_project_to(Path(sys.argv[3]))
    window.edit_session.add_object(73, ObjectTemplate(78), (-950, 100, -7000))
window.autosave.check()
window.autosave.finish()
print(window.edit_session._signature(), flush=True)
os.abort()
"""


def _crash(folder: Path, rom: RomImage, project: str = '') -> str:
    result = subprocess.run([sys.executable, '-c', CRASH, str(folder), str(rom.source_path), project], capture_output=True, text=True,
                            timeout=120, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'PYTHONPATH': str(Path.cwd())})
    assert result.returncode and result.stdout.strip(), result.stderr
    return result.stdout.split()[-1]


def test_edits_come_back_after_a_crash(rom: RomImage, session: EditSession, tmp_path: Path) -> None:
    folder, project = tmp_path / 'recovery', tmp_path / 'course.dkrproj'
    signature = _crash(folder, rom, str(project))
    saved = project.read_bytes()
    window = MainWindow()
    window.start_autosave(folder)
    items = window.autosave.leftovers()
    assert [item.info.name for item in items] == ['course.dkrproj']
    assert window.recover(items[0], show_errors=False)
    assert window.edit_session._signature() == signature and window.edit_session.dirty
    assert window.edit_session.project_path == project and project.read_bytes() == saved
    assert list(folder.glob('*.dkrproj')) == [window.autosave.path]  # The old copy went, this editor's own exists.
    window.save_project_to(project)
    assert not window.edit_session.dirty and not list(folder.glob('*.dkrproj'))
    assert EditSession.load_project(project)._signature() == signature
    window.close()
    assert not list(folder.iterdir())
    window.deleteLater()


def test_the_dialog_recovers_keeps_or_deletes(rom: RomImage, session: EditSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / 'recovery'
    _crash(folder, rom)
    window = _window(rom, folder)
    shown: list[RecoveryDialog] = []

    def answer(act):
        def run(dialog: RecoveryDialog) -> int:
            shown.append(dialog)
            act(dialog)
            return dialog.result()
        monkeypatch.setattr(RecoveryDialog, 'exec', run)
    answer(lambda dialog: dialog.reject())
    window.offer_recovery()
    assert shown[0].tree.topLevelItem(0).text(0) == 'Never saved'
    assert len(window.autosave.leftovers()) == 1  # Not now: still there.
    for item in window.autosave.leftovers():
        item.lock.unlock()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    answer(lambda dialog: dialog.delete.click())
    window.offer_recovery()
    assert not list(folder.glob('*.dkrproj'))
    window.offer_recovery()
    assert len(shown) == 2  # Nothing left, so no window.
    _close(window)


def test_discarding_on_close_leaves_nothing(rom: RomImage, session: EditSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    window = _window(rom, tmp_path / 'recovery')
    _edit(window.edit_session)
    window._check_autosave()
    window.autosave.finish()
    assert window.autosave.path.exists()
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_: QMessageBox.StandardButton.Cancel)
    window.close()
    assert window.autosave is not None and window.autosave.path.exists()
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_: QMessageBox.StandardButton.Discard)
    window.close()
    assert not list((tmp_path / 'recovery').iterdir())
    window.deleteLater()


def test_a_missing_rom_uses_the_open_one(rom: RomImage, session: EditSession, tmp_path: Path) -> None:
    folder = tmp_path / 'recovery'
    moved = tmp_path / 'rom.z64'
    moved.write_bytes(rom.source_path.read_bytes())
    signature = _crash(folder, RomImage.from_file(moved))
    moved.unlink()
    window = MainWindow()
    window.start_autosave(folder)
    item, = window.autosave.leftovers()
    assert not window.recover(item, show_errors=False) and item.info.path.exists()
    assert window.load_rom(rom.source_path) and window.recover(item, show_errors=False)
    assert window.edit_session._signature() == signature
    _close(window)
