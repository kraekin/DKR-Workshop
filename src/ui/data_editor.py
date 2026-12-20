"""Game Data window: browse every ROM data section and edit the ones with known layouts.

Sections with a registered schema (src/core/data_schema.py) open as a table of
records; every cell edit goes straight into the session as one undoable step.
All other sections show their entries as read-only hex, with sizes, so the
data is visible before an editor for it exists.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont, QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHeaderView,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget, QStyledItemDelegate,
    QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from src.core.data_schema import SECTION_DESCRIPTIONS, Schema, schema_for, section_title
from src.core.editing import EditSession
from src.core.rom import INDEX_TABLES, AssetError, AssetType, RomImage
from src.core.section_writer import SECTION_SPECS

ROLE = int(Qt.ItemDataRole.UserRole)
MAX_HEX_BYTES = 64 * 1024  # Larger entries show their first 64 KiB.
TABLE_SECTIONS = frozenset(INDEX_TABLES.values())


def hex_dump(raw: bytes, limit: int = MAX_HEX_BYTES) -> str:
    lines = []
    for offset in range(0, min(len(raw), limit), 16):
        row = raw[offset:offset + 16]
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
        lines.append(f"{offset:06X}  {row.hex(' ').upper():<47}  {text}")
    if len(raw) > limit:
        lines.append(f"… {len(raw) - limit:,} more bytes not shown")
    return "\n".join(lines) if lines else "(empty)"


class _FieldDelegate(QStyledItemDelegate):
    """Enum fields edit with a list of their allowed names; others as text."""

    def __init__(self, window: GameDataWindow) -> None:
        super().__init__(window.table)
        self.window = window

    def createEditor(self, parent, option, index):  # noqa: N802 - Qt override
        schema = self.window.schema
        if schema is None or index.column() >= len(schema.fields):
            return None
        field = schema.fields[index.column()]
        if field.read_only:
            return None
        if field.enum:
            combo = QComboBox(parent)
            combo.addItems([name for _, name in field.enum])
            return combo
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index):  # noqa: N802 - Qt override
        if isinstance(editor, QComboBox):
            editor.setCurrentText(index.data())
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):  # noqa: N802 - Qt override
        text = editor.currentText() if isinstance(editor, QComboBox) else editor.text()
        row, column = index.row(), index.column()
        # Rebuilding the table inside the delegate's own commit would delete the
        # item being edited; apply the value once the editor has closed.
        QTimer.singleShot(0, lambda: self.window.commit_cell(row, column, text))


class GameDataWindow(QDialog):
    """Non-modal browser/editor for data sections."""
    data_changed = Signal()
    history_requested = Signal(bool)

    def __init__(self, session: EditSession, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("gameDataWindow")
        self.setWindowTitle("Game Data — USA Rev 1")
        self.setMinimumSize(760, 480)
        self.resize(1180, 760)
        self.session = session
        self.section: AssetType | None = None
        self.index: int | None = None
        self.schema: Schema | None = None
        self._loading = False
        self._signature = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        split = QSplitter(self)
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        split.addWidget(self._build_sections(split))
        split.addWidget(self._build_detail(split))
        split.setStretchFactor(1, 1)
        split.setSizes([380, 800])
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.addButton(self.revert, QDialogButtonBox.ButtonRole.ResetRole)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        for keys, redo in ((QKeySequence.StandardKey.Undo, False), (QKeySequence.StandardKey.Redo, True)):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.activated.connect(lambda redo=redo: self.history_requested.emit(redo))
        self._fill_sections()
        self._show_nothing()

    # Layout ---------------------------------------------------------------

    def _build_sections(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 4, 0)
        column.setSpacing(8)
        self.search = QLineEdit(panel)
        self.search.setPlaceholderText("Filter sections, e.g. particles or 15")
        self.search.setAccessibleName("Filter data sections")
        self.search.textChanged.connect(self._filter)
        column.addWidget(self.search)
        self.tree = QTreeWidget(panel)
        self.tree.setObjectName("gameDataSections")
        self.tree.setHeaderLabels(("Section / entry", "Size", "Editor"))
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.currentItemChanged.connect(lambda item, _: self._select(item))
        column.addWidget(self.tree, 1)
        return panel

    def _build_detail(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        column = QVBoxLayout(panel)
        column.setContentsMargins(4, 0, 0, 0)
        column.setSpacing(8)
        self.caption = QLabel(panel)
        self.caption.setObjectName("gameDataCaption")
        self.caption.setWordWrap(True)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(self.caption)
        self.pages = QStackedWidget(panel)
        self.table = QTableWidget(self.pages)
        self.table.setObjectName("gameDataTable")
        self.table.setAccessibleName("Records")
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                   | QAbstractItemView.EditTrigger.EditKeyPressed
                                   | QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.table.setItemDelegate(_FieldDelegate(self))
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.pages.addWidget(self.table)
        self.hex = QPlainTextEdit(self.pages)
        self.hex.setObjectName("gameDataHex")
        self.hex.setAccessibleName("Entry bytes")
        self.hex.setReadOnly(True)
        self.hex.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        if not QFontDatabase.hasFamily("Consolas"):
            font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self.hex.setFont(font)
        self.hex.document().setDocumentMargin(8)
        self.pages.addWidget(self.hex)
        column.addWidget(self.pages, 1)
        self.status = QLabel(panel)
        self.status.setObjectName("gameDataStatus")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(self.status)
        self.revert = QPushButton("&Revert entry", panel)
        self.revert.setToolTip("Restore this entry's original bytes (one undoable step)")
        self.revert.clicked.connect(self._revert)
        return panel

    # Section list ---------------------------------------------------------

    @property
    def source(self) -> RomImage:
        return self.session.asset_source

    def _entry_count(self, section: AssetType) -> int | None:
        """Entries listed under a section, or None when it is one whole record."""
        if section in SECTION_SPECS:
            return None if SECTION_SPECS[section].kind == "record" else self.session.section_count(section)
        if section not in INDEX_TABLES:
            return None
        try:
            return self.source.count(section)
        except AssetError:
            return None

    def _fill_sections(self) -> None:
        self.tree.clear()
        for section in AssetType:
            if section in TABLE_SECTIONS:
                continue  # Index tables are shown through the section they index.
            size = len(self.session.rom.section(section))
            item = QTreeWidgetItem((f"{int(section):02d}  {section_title(section)}", f"{size:,} B", self._editor_label(section)))
            item.setData(0, ROLE, (int(section), None))
            item.setToolTip(0, SECTION_DESCRIPTIONS.get(section, ""))
            count = self._entry_count(section)
            if count:
                item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                item.setText(0, item.text(0) + f"  ({count})")
            self.tree.addTopLevelItem(item)

    def _editor_label(self, section: AssetType, index: int | None = None) -> str:
        if section not in SECTION_SPECS:
            return ""
        if index is None:
            return "Editable"
        return "Table" if schema_for(section, index) is not None else ""

    def _expand(self, item: QTreeWidgetItem) -> None:
        section, index = item.data(0, ROLE)
        if index is not None or item.childCount():
            return
        section = AssetType(section)
        for entry in range(self._entry_count(section) or 0):
            schema = schema_for(section, entry)
            name = f"{entry}" + (f"  {schema.title}" if schema is not None else "")
            try:
                size = f"{len(self._current(section, entry)):,} B"
            except (AssetError, ValueError):
                size = ""
            child = QTreeWidgetItem((name, size, self._editor_label(section, entry)))
            child.setData(0, ROLE, (int(section), entry))
            item.addChild(child)

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for row in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(row)
            item.setHidden(bool(needle) and needle not in item.text(0).casefold()
                           and needle not in item.toolTip(0).casefold())

    def _current(self, section: AssetType, index: int) -> bytes:
        if section in SECTION_SPECS:
            return self.session.current_asset(section, index)
        if section not in INDEX_TABLES:
            return self.session.rom.section(section)
        return self.source.read_asset(section, index)

    # Detail ---------------------------------------------------------------

    def select_entry(self, section: AssetType, index: int | None = None) -> None:
        """Select a section (and entry) in the list, as a user click would."""
        for row in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(row)
            if item.data(0, ROLE)[0] != int(section):
                continue
            if index is None:
                self.tree.setCurrentItem(item)
                return
            item.setExpanded(True)
            self._expand(item)
            for child in range(item.childCount()):
                if item.child(child).data(0, ROLE)[1] == index:
                    self.tree.setCurrentItem(item.child(child))
                    return

    def _select(self, item: QTreeWidgetItem | None) -> None:
        if item is None:
            self._show_nothing()
            return
        section, index = item.data(0, ROLE)
        section = AssetType(section)
        if index is None and self._entry_count(section) is not None:
            self.section, self.index, self.schema = section, None, None
            self._show_section(section)
            return
        self.section, self.index = section, 0 if index is None else index
        self._show_entry()

    def _show_nothing(self) -> None:
        self.section = self.index = self.schema = None
        self.caption.setText("Choose a data section. Sections marked Editable can be changed here; "
                             "the rest are shown as bytes.")
        self.hex.setPlainText("")
        self.pages.setCurrentWidget(self.hex)
        self.status.clear()
        self.revert.setEnabled(False)

    def _show_section(self, section: AssetType) -> None:
        span = self.session.rom.sections[int(section)]
        count = self._entry_count(section) or 0
        lines = [f"{int(section):02d} {section_title(section)}", SECTION_DESCRIPTIONS.get(section, ""),
                 f"{count} entries · {span.size:,} B at ROM 0x{span.start:X} (original layout)"]
        self.caption.setText("\n".join(line for line in lines if line))
        self.hex.setPlainText("Expand the section and choose an entry to see its bytes.")
        self.pages.setCurrentWidget(self.hex)
        self.status.clear()
        self.revert.setEnabled(False)

    def _show_entry(self) -> None:
        assert self.section is not None and self.index is not None
        section, index = self.section, self.index
        raw = self._current(section, index)
        editable = section in SECTION_SPECS
        self.schema = schema_for(section, index) if editable else None
        title = f"{int(section):02d} {section_title(section)}" + ("" if self._entry_count(section) is None else f" · entry {index}")
        details = [title + (f" · {self.schema.title}" if self.schema else ""), f"{len(raw):,} B"]
        if editable:
            spec = SECTION_SPECS[section]
            details.append(f"Read by {spec.source}" if spec.source else "")
            appended = spec.kind != "record" and index >= self.session.rom.count(section)
            details.append("New entry" if appended else "Edited" if raw != self.session.original_asset(section, index) else "Original")
        else:
            details.append("View only")
        self.caption.setText(" · ".join(d for d in details if d))
        self.status.setText("\n".join(self.schema.notes) if self.schema else "")
        if self.schema is not None:
            self._fill_table(raw)
            self.pages.setCurrentWidget(self.table)
        else:
            self.hex.setPlainText(hex_dump(raw))
            self.pages.setCurrentWidget(self.hex)
        appended = editable and SECTION_SPECS[section].kind != "record" and index >= self.session.rom.count(section)
        self.revert.setEnabled(editable and not appended and raw != self.session.original_asset(section, index))

    def _fill_table(self, raw: bytes) -> None:
        schema = self.schema
        assert schema is not None and self.section is not None and self.index is not None
        appended = SECTION_SPECS[self.section].kind != "record" and self.index >= self.session.rom.count(self.section)
        original = None if appended else self.session.original_asset(self.section, self.index)
        self._loading = True
        try:
            count = schema.records(raw)
        except ValueError as error:
            self.status.setText(str(error))
            count = 0
        self.table.clear()
        self.table.setColumnCount(len(schema.fields))
        self.table.setRowCount(count)
        for column, field in enumerate(schema.fields):
            header = QTableWidgetItem(field.label + (f" ({field.unit})" if field.unit else ""))
            low, high = field.shown_range
            tip = [field.note, f"Offset 0x{field.offset:X}, {field.kind}"
                   + ("" if field.enum or field.is_float else f", {low:g}..{high:g}"),
                   f"Read by {field.source}" if field.source else "", "Read-only" if field.read_only else ""]
            header.setToolTip("\n".join(t for t in tip if t))
            self.table.setHorizontalHeaderItem(column, header)
        bold = QFont(self.table.font())
        bold.setBold(True)
        for row in range(count):
            self.table.setVerticalHeaderItem(row, QTableWidgetItem(schema.label(row)))
            base = schema.base(row)
            for column, field in enumerate(schema.fields):
                cell = QTableWidgetItem(field.text(raw, base))
                flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
                if not field.read_only:
                    flags |= Qt.ItemFlag.ItemIsEditable
                cell.setFlags(flags)
                if original is not None and len(original) == len(raw) and field.read_stored(raw, base) != field.read_stored(original, base):
                    cell.setFont(bold)
                    cell.setToolTip(f"Original: {field.text(original, base)}")
                self.table.setItem(row, column, cell)
        self.table.resizeColumnsToContents()
        header = self.table.horizontalHeader()
        for column in range(len(schema.fields)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch if column == len(schema.fields) - 1
                                        else QHeaderView.ResizeMode.Interactive)
        self._loading = False

    def commit_cell(self, row: int, column: int, text: str) -> bool:
        """Write one typed or picked value; returns True when the entry changed."""
        if self._loading or self.schema is None or self.section is None or self.index is None:
            return False
        field = self.schema.fields[column]
        raw = self.session.current_asset(self.section, self.index)
        try:
            updated = self.schema.with_value(raw, row, field.key, text)
            changed = self.session.set_section_entry(self.section, self.index, updated,
                f"Edit {section_title(self.section)} {self.index}: {self.schema.label(row)} {field.label}")
        except ValueError as error:
            self._show_entry()  # Puts the stored value back in the cell.
            self.status.setText(f"Not changed: {error}")
            return False
        self._after_change()
        return changed

    def _revert(self) -> None:
        if self.section is None or self.index is None:
            return
        try:
            self.session.revert_section_entry(self.section, self.index)
        except ValueError as error:
            self.status.setText(f"Not reverted: {error}")
            return
        self._after_change()

    def _after_change(self) -> None:
        self._signature = self.session._signature()
        self._show_entry()
        self._refresh_sizes()
        self.data_changed.emit()

    def _refresh_sizes(self) -> None:
        for row in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(row)
            section = AssetType(item.data(0, ROLE)[0])
            if section not in SECTION_SPECS or not item.childCount():
                continue
            count = self._entry_count(section) or 0
            while item.childCount() > count:
                item.removeChild(item.child(item.childCount() - 1))
            for entry in range(count):
                if entry >= item.childCount():
                    child = QTreeWidgetItem((str(entry), "", self._editor_label(section, entry)))
                    child.setData(0, ROLE, (int(section), entry))
                    item.addChild(child)
                item.child(entry).setText(1, f"{len(self._current(section, entry)):,} B")

    def refresh(self) -> None:
        """Show the session's current bytes after undo/redo or edits made elsewhere."""
        signature = self.session._signature()
        if signature == self._signature:
            return
        self._signature = signature
        self._refresh_sizes()
        if self.section is not None and self.index is not None:
            if self._entry_count(self.section) is not None and self.index >= (self._entry_count(self.section) or 0):
                self._show_nothing()
            else:
                self._show_entry()
