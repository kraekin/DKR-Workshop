"""Keeps a recovery copy of unsaved edits, and offers copies left behind by an editor that did not close."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
from pathlib import Path
import threading
import time
from uuid import uuid4

from PySide6.QtCore import QLockFile, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QHeaderView, QLabel, QMessageBox, QPushButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from src.core.edit_common import EditError
from src.core.editing import EditSession
from src.core.recovery import SUFFIX, RecoveryInfo, read_info, recovery_writer

INTERVAL = 30_000  # Milliseconds between looks for new edits.
RETRY = 1_000  # While the mouse is dragging something.
ROW = int(Qt.ItemDataRole.UserRole)


def _lock(path: Path) -> QLockFile:
    lock = QLockFile(str(path.with_suffix('.lock')))
    lock.setStaleLockTime(0)  # Only a program that is gone gives its lock up, however long it has been running.
    return lock


@dataclass
class Leftover:
    """A recovery copy whose editor is gone. It is held, so that a second editor does not offer it too."""
    info: RecoveryInfo
    lock: QLockFile

    def delete(self) -> None:
        self.info.path.unlink(missing_ok=True)
        self.lock.unlock()


class Autosave(QObject):
    """Writes the current session's unsaved edits to a file of this running editor. Never touches the project file."""
    failed = Signal(str)

    def __init__(self, folder: Path, state: Callable[[], tuple[EditSession | None, int]], parent: QObject | None = None) -> None:
        super().__init__(parent)
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.state = folder, state
        self.path = folder / (uuid4().hex + SUFFIX)
        self._own = _lock(self.path)
        if not self._own.tryLock(0):
            raise OSError(f'{folder} cannot be written to')
        self._written: tuple[EditSession, str] | None = None
        self._writer: threading.Thread | None = None
        self._error = self._reported = ''
        self.timer = QTimer(self)
        self.timer.setInterval(INTERVAL)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    def _tick(self) -> None:
        busy = QApplication.mouseButtons() != Qt.MouseButton.NoButton
        self.timer.setInterval(RETRY if busy else INTERVAL)
        if not busy:
            self.check()

    def check(self) -> None:
        """Writes a copy if there are new unsaved edits, and removes it once there are none."""
        self.finish()
        session, level = self.state()
        if session is None or not session.dirty:
            self._remove()
            return
        signature = session._signature()
        if self._written is not None and self._written[0] is session and self._written[1] == signature:
            return
        try:
            write = recovery_writer(session, level, self.path)
        except EditError:
            return  # In the middle of a move; the next look gets it.
        except Exception as error:  # Autosave must never get in the way of editing.
            logging.exception('Autosave failed')
            self._report(str(error))
            return
        self._written = session, signature
        self._writer = threading.Thread(target=self._write, args=(write,), name='autosave')
        self._writer.start()

    def _write(self, write: Callable[[], Path]) -> None:
        try:
            write()
        except Exception as error:
            self._error = str(error) or type(error).__name__

    def finish(self) -> bool:
        """Waits for the copy being written. False: it could not be written, and is tried again."""
        if self._writer is None:
            return True
        self._writer.join()
        self._writer = None
        error, self._error = self._error, ''
        if error:
            self._written = None
            self._report(error)
        else:
            self._reported = ''
        return not error

    def _report(self, error: str) -> None:
        if error != self._reported:  # Once, not every half minute.
            self._reported = error
            self.failed.emit(error)

    def _remove(self) -> None:
        self._written = None
        try:
            self.path.unlink(missing_ok=True)
        except OSError as error:
            self._report(str(error))

    def stop(self) -> None:
        """The editor closes normally: nothing is left to recover."""
        self.timer.stop()
        self.finish()
        self._remove()
        self._own.unlock()

    def leftovers(self) -> list[Leftover]:
        """Copies of editors that are no longer running, newest first. Release or delete each one."""
        found = []
        for path in self.folder.glob('*' + SUFFIX):
            if path == self.path:
                continue
            lock = _lock(path)
            if not lock.tryLock(0):
                continue  # That editor is still open.
            try:
                found.append(Leftover(read_info(path), lock))
            except (OSError, ValueError) as error:
                logging.warning('Recovery copy %s cannot be read: %s', path, error)
                lock.unlock()
        for path in self.folder.glob('.dkr-*.tmp'):  # Cut off while being written.
            try:
                if time.time() - path.stat().st_mtime > 3600:
                    path.unlink()
            except OSError:
                pass
        return sorted(found, key=lambda item: item.info.saved, reverse=True)


class RecoveryDialog(QDialog):
    """Lists recovery copies. Accepted: `chosen` is the one to open."""

    def __init__(self, leftovers: list[Leftover], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.leftovers = leftovers
        self.chosen: Leftover | None = None
        self.setObjectName('recoveryDialog')
        self.setWindowTitle('Recover unsaved edits')
        self.setMinimumSize(520, 260)
        self.resize(680, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        note = QLabel('DKR Workshop closed before these edits were saved. Recovering opens them as unsaved edits; '
                      'your project file stays as it is until you save.', self)
        note.setWordWrap(True)
        layout.addWidget(note)
        self.tree = QTreeWidget(self)
        self.tree.setAccessibleName('Recovery copies')
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(('Project', 'Last kept', 'Folder'))
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        for number, item in enumerate(leftovers):
            info = item.info
            row = QTreeWidgetItem((info.name, datetime.fromtimestamp(info.saved).strftime('%Y-%m-%d %H:%M'),
                                   str(info.project.parent) if info.project is not None else ''))
            row.setData(0, ROW, number)
            row.setToolTip(2, str(info.project or ''))
            self.tree.addTopLevelItem(row)
        self.tree.itemDoubleClicked.connect(lambda *_: self._recover())
        self.tree.currentItemChanged.connect(lambda *_: self._selected())
        layout.addWidget(self.tree, 1)
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(self)
        self.recover = QPushButton('&Recover', self)
        self.recover.clicked.connect(self._recover)
        self.delete = QPushButton('&Delete…', self)
        self.delete.clicked.connect(self._delete)
        later = QPushButton('&Not now', self)
        later.setToolTip('Keep the copies. File → Recover Unsaved Edits shows them again.')
        later.clicked.connect(self.reject)
        buttons.addButton(self.recover, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(later, QDialogButtonBox.ButtonRole.RejectRole)
        buttons.addButton(self.delete, QDialogButtonBox.ButtonRole.ResetRole)
        self.delete.setAutoDefault(False)
        self.recover.setDefault(True)
        layout.addWidget(buttons)
        self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def _current(self) -> Leftover | None:
        item = self.tree.currentItem()
        return self.leftovers[item.data(0, ROW)] if item is not None else None

    def _selected(self) -> None:
        item = self._current()
        self.recover.setEnabled(item is not None)
        self.delete.setEnabled(item is not None)
        self.message.setText('The project file was saved after this copy was made, so saving will ask for a new file.'
                             if item is not None and item.info.outdated else '')

    def _recover(self) -> None:
        self.chosen = self._current()
        if self.chosen is not None:
            self.accept()

    def _delete(self) -> None:
        item = self._current()
        if item is None:
            return
        answer = QMessageBox.question(self, 'Delete recovery copy?', f'Delete the unsaved edits of "{item.info.name}"? This cannot be undone.',
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            item.delete()
        except OSError as error:
            self.message.setText(f'Not deleted: {error}')
            return
        self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(self.tree.currentItem()))
        if not self.tree.topLevelItemCount():
            self.reject()
