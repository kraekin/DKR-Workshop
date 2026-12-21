"""Create a new object type: a named copy of an existing definition under an unused object ID."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtCore import QRegularExpression
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
    QVBoxLayout, QWidget)

from src.core import object_types
from src.core.editing import EditSession


class NewObjectTypeDialog(QDialog):
    """Name and object ID for a copy of header `source`; explains what a copy can and cannot change."""

    def __init__(self, session: EditSession, source: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle('New object type')
        self.setMinimumWidth(460)
        definition = session.database.definitions[source]
        root_header = session.object_type_source(source)
        root = session.database.definitions[root_header]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        form.addRow('Copy of', QLabel(f'{definition.name} (header {source}, {definition.behavior})', self))
        self.name = QLineEdit(self)
        self.name.setMaxLength(object_types.NAME_SIZE - 1)
        self.name.setValidator(QRegularExpressionValidator(QRegularExpression('[ -~]{1,15}'), self))
        self.name.setText(_suggest(session, definition.name))
        self.name.selectAll()
        self.name.setAccessibleName('New object type name')
        form.addRow('Name', self.name)
        self.object_id = QComboBox(self)
        self.object_id.setAccessibleName('Object ID')
        for value in session.free_object_ids():
            self.object_id.addItem(str(value), value)
        self.object_id.setMaximumWidth(120)
        form.addRow('Object ID', self.object_id)
        layout.addLayout(form)
        lines = [f'The new type behaves exactly like {root.name}: behaviour code is part of the game program, '
                 'so a new type reuses it. After creating it, change its artwork and properties here, '
                 'then place it from Add Objects.']
        if root_header in object_types.SPECIAL_HEADERS:
            lines.append(object_types.SPECIAL_HEADERS[root_header])
        if not session.definition_uses[root_header].instances:
            lines.append(f'No course places {root.name}; the game spawns it from code by its own ID. '
                         'A copy is only used where you place it.')
        lines.append(f'Object definitions: {session.object_header_count} of {object_types.MAX_HEADERS}. '
                     f'Unused object IDs: {self.object_id.count()}.')
        note = QLabel('\n\n'.join(lines), self)
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(note)
        layout.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, self)
        self.create_button = buttons.addButton('Create type', QDialogButtonBox.ButtonRole.AcceptRole)
        self.create_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.name.textChanged.connect(self._check)
        self._check()

    def _check(self, *_: object) -> None:
        self.create_button.setEnabled(bool(self.name.text().strip()) and self.object_id.count() > 0)

    @property
    def chosen(self) -> tuple[str, int]:
        return self.name.text().strip(), int(self.object_id.currentData())


def _suggest(session: EditSession, name: str) -> str:
    """`name` plus the first free number, trimmed to 15 characters."""
    taken = {d.name for d in session.database.definitions}
    for n in range(2, 1000):
        suffix = str(n)
        candidate = name[:object_types.NAME_SIZE - 1 - len(suffix)] + suffix
        if candidate not in taken:
            return candidate
    return name[:object_types.NAME_SIZE - 1]
