"""Ask before Esc, Close/Cancel or the window close box discards an editor draft."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QKeyEvent
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget


def confirm_discard(parent: QWidget, label: str) -> bool:
    """True when the user agrees to throw the draft away."""
    answer = QMessageBox.question(parent, 'Discard draft?',
        f'Close and discard the unapplied {label}?',
        QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
        QMessageBox.StandardButton.Cancel)
    return answer == QMessageBox.StandardButton.Discard


class DraftDialog(QDialog):
    """A dialog that holds an unapplied draft.

    Connect Close/Cancel to ``request_close``. A programmatic ``reject()``
    still closes silently; only the user's paths (Esc, the button, the
    close box) ask first.
    """

    draft_label = 'changes'

    def has_draft(self) -> bool:
        return False

    def _discard_confirmed(self) -> bool:
        try:
            dirty = self.has_draft()
        except (ValueError, OSError):
            dirty = True
        return not dirty or confirm_discard(self, self.draft_label)

    def request_close(self) -> None:
        if self._discard_confirmed():
            self.reject()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and not event.modifiers():
            event.accept()
            self.request_close()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.isVisible() and not self._discard_confirmed():
            event.ignore()
            return
        super().closeEvent(event)
