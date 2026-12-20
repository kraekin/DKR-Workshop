"""Game Data window: browse every ROM data section and edit the ones with known layouts.

Sections with a registered schema (src/core/data_schema.py) open as a table of
records; every cell edit goes straight into the session as one undoable step.
All other sections show their entries as read-only hex, with sizes, so the
data is visible before an editor for it exists.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHeaderView,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget, QStyledItemDelegate,
    QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from src.core import ai_behaviour, magic_codes, misc_tables
from src.core.data_schema import SECTION_DESCRIPTIONS, Field, Schema, schema_for, section_title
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
    """Enum and level fields edit with a list of their allowed names; others as text."""

    def __init__(self, window: GameDataWindow, table: QTableWidget, *, header: bool = False) -> None:
        super().__init__(table)
        self.window = window
        self.header = header

    def _field(self, column: int) -> Field | None:
        schema = self.window.schema
        if schema is None:
            return None
        fields = schema.header if self.header else schema.fields
        return fields[column] if column < len(fields) else None

    def createEditor(self, parent, option, index):  # noqa: N802 - Qt override
        field = self._field(index.column())
        if field is None or field.read_only:
            return None
        choices = self.window.choices(field)
        if choices:
            combo = QComboBox(parent)
            combo.addItems([name for _, name in choices])
            combo.setMaxVisibleItems(20)
            return combo
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index):  # noqa: N802 - Qt override
        if isinstance(editor, QComboBox):
            editor.setCurrentText(index.data())
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):  # noqa: N802 - Qt override
        text = editor.currentText() if isinstance(editor, QComboBox) else editor.text()
        row, column, header = index.row(), index.column(), self.header
        # Rebuilding the table inside the delegate's own commit would delete the
        # item being edited; apply the value once the editor has closed.
        QTimer.singleShot(0, lambda: self.window.commit_cell(row, column, text, header=header))


class _CodeDelegate(QStyledItemDelegate):
    def __init__(self, window: GameDataWindow) -> None:
        super().__init__(window.codes)
        self.window = window

    def createEditor(self, parent, option, index):  # noqa: N802 - Qt override
        return super().createEditor(parent, option, index) if index.column() in (2, 3) else None

    def setModelData(self, editor, model, index):  # noqa: N802 - Qt override
        text, row, column = editor.text(), index.row(), index.column()
        QTimer.singleShot(0, lambda: self.window.commit_code(row, column, text))


class CurvePlot(QWidget):
    """Line plot of one numeric field across records; drag a point to change it."""
    point_moved = Signal(int, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("gameDataPlot")
        self.setMinimumHeight(180)
        self.values: list[float] = []
        self.original: list[float] = []
        self.dragging: int | None = None
        self.drag_value = 0.0
        self.setMouseTracking(True)

    def set_values(self, values: list[float], original: list[float]) -> None:
        self.values, self.original, self.dragging = list(values), list(original), None
        self.update()

    def _range(self) -> tuple[float, float]:
        pool = self.values + self.original + [0.0]
        low, high = min(pool), max(pool)
        if high - low < 1e-6:
            high = low + 1
        pad = (high - low) * 0.15
        return low - (pad if low < 0 else 0), high + pad

    def _area(self):
        from PySide6.QtCore import QRectF
        return QRectF(44, 10, max(10, self.width() - 56), max(10, self.height() - 34))

    def _point(self, index: int, value: float):
        from PySide6.QtCore import QPointF
        area, (low, high) = self._area(), self._range()
        x = area.left() + area.width() * index / max(1, len(self.values) - 1)
        return QPointF(x, area.bottom() - area.height() * (value - low) / (high - low))

    def paintEvent(self, event):  # noqa: N802 - Qt override
        from PySide6.QtGui import QPainter, QPen, QColor
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area, (low, high) = self._area(), self._range()
        painter.fillRect(self.rect(), self.palette().base())
        grid = QPen(QColor("#303b4b"))
        painter.setPen(grid)
        for step in range(5):
            y = area.top() + area.height() * step / 4
            painter.drawLine(int(area.left()), int(y), int(area.right()), int(y))
            painter.setPen(self.palette().text().color())
            painter.drawText(2, int(y) + 4, f"{high - (high - low) * step / 4:.2f}")
            painter.setPen(grid)
        painter.setPen(self.palette().text().color())
        for index in range(len(self.values)):
            x = self._point(index, low).x()
            painter.drawText(int(x) - 6, int(area.bottom()) + 16, str(index))
        values = list(self.values)
        if self.dragging is not None:
            values[self.dragging] = self.drag_value
        if self.original and self.original != values:
            painter.setPen(QPen(QColor("#697789"), 1, Qt.PenStyle.DashLine))
            for i in range(len(self.original) - 1):
                painter.drawLine(self._point(i, self.original[i]), self._point(i + 1, self.original[i + 1]))
        painter.setPen(QPen(QColor("#5c9ad6"), 2))
        for i in range(len(values) - 1):
            painter.drawLine(self._point(i, values[i]), self._point(i + 1, values[i + 1]))
        painter.setBrush(QColor("#5c9ad6"))
        for i, value in enumerate(values):
            painter.drawEllipse(self._point(i, value), 4, 4)

    def mousePressEvent(self, event):  # noqa: N802 - Qt override
        pos = event.position()
        for i, value in enumerate(self.values):
            point = self._point(i, value)
            if abs(point.x() - pos.x()) <= 8 and abs(point.y() - pos.y()) <= 8:
                self.dragging, self.drag_value = i, value
                return

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt override
        if self.dragging is None:
            return
        area, (low, high) = self._area(), self._range()
        y = min(max(event.position().y(), area.top()), area.bottom())
        self.drag_value = round(low + (area.bottom() - y) / area.height() * (high - low), 3)
        self.update()

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt override
        if self.dragging is not None:
            index, value = self.dragging, self.drag_value
            self.dragging = None
            if value != self.values[index]:
                self.point_moved.emit(index, value)
            self.update()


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
        split.setStretchFactor(0, 0)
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
        panel.setMinimumWidth(250)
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
        self.table_page = QWidget(self.pages)
        records = QVBoxLayout(self.table_page)
        records.setContentsMargins(0, 0, 0, 0)
        records.setSpacing(8)
        self.plot = CurvePlot(self.table_page)
        self.plot.point_moved.connect(self._plot_moved)
        records.addWidget(self.plot)
        self.header_table = self._make_table("gameDataHeader", "Entry fields", header=True)
        self.header_table.setRowCount(1)
        self.header_table.verticalHeader().setVisible(False)
        records.addWidget(self.header_table)
        self.table = self._make_table("gameDataTable", "Records")
        records.addWidget(self.table, 1)
        self.pages.addWidget(self.table_page)
        self.codes_page = QWidget(self.pages)
        codes = QVBoxLayout(self.codes_page)
        codes.setContentsMargins(0, 0, 0, 0)
        codes.setSpacing(8)
        self.codes = QTableWidget(self.codes_page)
        self.codes.setObjectName("gameDataCodes")
        self.codes.setAccessibleName("Magic codes")
        self.codes.setColumnCount(4)
        self.codes.setHorizontalHeaderLabels(("Slot", "Effect (fixed by the game)", "Code", "Name in menu"))
        self.codes.verticalHeader().setVisible(False)
        self.codes.setAlternatingRowColors(True)
        self.codes.setItemDelegate(_CodeDelegate(self))
        self.codes.horizontalHeader().setStretchLastSection(True)
        self.codes.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        codes.addWidget(self.codes, 1)
        self.codes_space = QLabel(self.codes_page)
        self.codes_space.setWordWrap(True)
        codes.addWidget(self.codes_space)
        self.pages.addWidget(self.codes_page)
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

    def _make_table(self, name: str, accessible: str, *, header: bool = False) -> QTableWidget:
        table = QTableWidget(self.table_page)
        table.setObjectName(name)
        table.setAccessibleName(accessible)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                              | QAbstractItemView.EditTrigger.EditKeyPressed
                              | QAbstractItemView.EditTrigger.AnyKeyPressed)
        table.setItemDelegate(_FieldDelegate(self, table, header=header))
        table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        table.setAlternatingRowColors(not header)
        table.horizontalHeader().setStretchLastSection(True)
        return table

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
        if self._is_codes(section, index):
            return "Codes"
        return "Table" if schema_for(section, index) is not None else ""

    @staticmethod
    def _is_codes(section: AssetType | None, index: int | None) -> bool:
        return section == AssetType.MISC and index == magic_codes.ENTRY and section in SECTION_SPECS

    def _entry_name(self, section: AssetType, entry: int) -> str:
        schema = schema_for(section, entry)
        title = schema.title if schema is not None else misc_tables.TITLES.get(entry, "") if section == AssetType.MISC else ""
        if section == AssetType.AI_BEHAVIOUR:
            title = ai_behaviour.preset_name(entry)
        return f"{entry}" + (f"  {title}" if title else "")

    def _expand(self, item: QTreeWidgetItem) -> None:
        section, index = item.data(0, ROLE)
        if index is not None or item.childCount():
            return
        section = AssetType(section)
        for entry in range(self._entry_count(section) or 0):
            name = self._entry_name(section, entry)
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
        name = self.schema.title if self.schema else misc_tables.TITLES.get(index, "") if self._is_codes(section, index) else ""
        details = [title + (f" · {name}" if name else ""), f"{len(raw):,} B"]
        if editable:
            spec = SECTION_SPECS[section]
            details.append(f"Read by {spec.source}" if spec.source else "")
            appended = spec.kind != "record" and index >= self.session.rom.count(section)
            details.append("New entry" if appended else "Edited" if raw != self.session.original_asset(section, index) else "Original")
        else:
            details.append("View only")
        self.caption.setText(" · ".join(d for d in details if d))
        self.status.setText("\n".join(self.schema.notes) if self.schema else "")
        if self._is_codes(section, index):
            self._fill_codes(raw)
            self.pages.setCurrentWidget(self.codes_page)
        elif self.schema is not None:
            self._fill_table(raw)
            self.pages.setCurrentWidget(self.table_page)
        else:
            self.hex.setPlainText(hex_dump(raw))
            self.pages.setCurrentWidget(self.hex)
        appended = editable and SECTION_SPECS[section].kind != "record" and index >= self.session.rom.count(section)
        self.revert.setEnabled(editable and not appended and raw != self.session.original_asset(section, index))

    def choices(self, field: Field) -> list[tuple[int, str]]:
        """Values a field may take, for a pick list (empty: type a value)."""
        if field.enum:
            return list(field.enum)
        if field.reference == "level":
            low, high = field.stored_range
            names = {level.index: level.name for level in self.session._catalog.levels}
            out = [(-1, "-1: None")] if low <= -1 else []
            out += [(i, f"{i}: {names[i]}") for i in sorted(names) if low <= i <= high]
            return out
        return []

    def _cell_text(self, field: Field, raw: bytes, base: int) -> str:
        if field.reference == "level":
            value = int(field.read_stored(raw, base))
            return "-1: None" if value == -1 else misc_tables.level_label(value)
        return field.text(raw, base)

    def _fill_row(self, table: QTableWidget, row: int, fields: tuple[Field, ...], raw: bytes,
                  original: bytes | None, base: int, swatches: tuple[tuple[str, str, str], ...] = ()) -> None:
        bold = QFont(table.font())
        bold.setBold(True)
        for column, field in enumerate(fields):
            cell = QTableWidgetItem(self._cell_text(field, raw, base))
            flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
            if not field.read_only:
                flags |= Qt.ItemFlag.ItemIsEditable
            cell.setFlags(flags)
            cell.setToolTip(cell.text())
            if original is not None and len(original) == len(raw) and field.read_stored(raw, base) != field.read_stored(original, base):
                cell.setFont(bold)
                cell.setToolTip(f"Original: {self._cell_text(field, original, base)}")
            table.setItem(row, column, cell)
        for offset, triple in enumerate(swatches):
            schema = self.schema
            assert schema is not None
            rgb = [int(schema.field(key).read_stored(raw, base)) for key in triple]
            swatch = QTableWidgetItem("")
            swatch.setFlags(Qt.ItemFlag.ItemIsEnabled)
            swatch.setBackground(QColor(*rgb))
            swatch.setToolTip(f"RGB {rgb[0]}, {rgb[1]}, {rgb[2]}")
            table.setItem(row, len(fields) + offset, swatch)

    def _set_headers(self, table: QTableWidget, fields: tuple[Field, ...], extra: int = 0) -> None:
        table.setColumnCount(len(fields) + extra)
        for column, field in enumerate(fields):
            header = QTableWidgetItem(field.label + (f" ({field.unit})" if field.unit else ""))
            low, high = field.shown_range
            tip = [field.note, f"Offset 0x{field.offset:X}, {field.kind}"
                   + ("" if field.enum or field.is_float or field.display or field.reference == "level"
                      else f", {low:g}..{high:g}"),
                   f"Read by {field.source}" if field.source else "", "Read-only" if field.read_only else ""]
            header.setToolTip("\n".join(t for t in tip if t))
            table.setHorizontalHeaderItem(column, header)
        for offset in range(extra):
            table.setHorizontalHeaderItem(len(fields) + offset, QTableWidgetItem("Colour"))

    def _fit_columns(self, table: QTableWidget) -> None:
        table.resizeColumnsToContents()
        header = table.horizontalHeader()
        last = table.columnCount() - 1
        for column in range(table.columnCount()):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch if column == last
                                        else QHeaderView.ResizeMode.Interactive)

    def _original(self) -> bytes | None:
        assert self.section is not None and self.index is not None
        appended = SECTION_SPECS[self.section].kind != "record" and self.index >= self.session.rom.count(self.section)
        return None if appended else self.session.original_asset(self.section, self.index)

    def _fill_table(self, raw: bytes) -> None:
        schema = self.schema
        assert schema is not None and self.section is not None and self.index is not None
        if self.section == AssetType.MISC:
            misc_tables.set_level_names({level.index: level.name for level in self.session._catalog.levels})
        original = self._original()
        self._loading = True
        try:
            count = schema.records(raw)
        except ValueError as error:
            self.status.setText(str(error))
            count = 0
        self.header_table.setVisible(bool(schema.header))
        if schema.header:
            self.header_table.clear()
            self._set_headers(self.header_table, schema.header)
            self._fill_row(self.header_table, 0, schema.header, raw, original, 0)
            self._fit_columns(self.header_table)
            self.header_table.setFixedHeight(self.header_table.horizontalHeader().height()
                                             + self.header_table.rowHeight(0) + 2 * self.header_table.frameWidth())
        self.table.clear()
        self._set_headers(self.table, schema.fields, len(schema.colours))
        self.table.setRowCount(count)
        for row in range(count):
            self.table.setVerticalHeaderItem(row, QTableWidgetItem(schema.label(row, raw)))
            self._fill_row(self.table, row, schema.fields, raw, original, schema.base(row, raw), schema.colours)
        self._fit_columns(self.table)
        self.plot.setVisible(bool(schema.plot))
        if schema.plot:
            key, shown = schema.plot[0], min(count, schema.plot_records or count)
            self.plot.set_values([float(schema.value(raw, i, key)) for i in range(shown)],
                                 [float(schema.value(original, i, key)) for i in range(shown)] if original else [])
        self._loading = False

    def _fill_codes(self, raw: bytes) -> None:
        try:
            codes = magic_codes.parse(raw)
            original = magic_codes.parse(self._original() or raw)
        except ValueError as error:
            self.status.setText(str(error))
            return
        self._loading = True
        self.codes.setRowCount(len(codes))
        bold = QFont(self.codes.font())
        bold.setBold(True)
        for row, item in enumerate(codes):
            effect = magic_codes.EFFECTS[row] if row < len(magic_codes.EFFECTS) else ""
            cells = (str(row), effect, item.code.decode("ascii", "replace"), item.description.decode("ascii", "replace"))
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
                if column in (2, 3):
                    flags |= Qt.ItemFlag.ItemIsEditable
                cell.setFlags(flags)
                before = (original[row].code, original[row].description)[column - 2] if column in (2, 3) and row < len(original) else None
                if before is not None and before.decode("ascii", "replace") != text:
                    cell.setFont(bold)
                    cell.setToolTip(f"Original: {before.decode('ascii', 'replace')}")
                if column == 2 and not item.code.isalpha():
                    cell.setToolTip("The in-game keyboard only types A-Z, so this original code cannot be entered.")
                self.codes.setItem(row, column, cell)
        self.codes.resizeColumnsToContents()
        used = magic_codes.used_bytes(codes)
        self.codes_space.setText(f"Space: {used:,} of {len(raw):,} B used. Codes are 1-{magic_codes.MAX_CODE} letters "
                                 f"A-Z; names are up to {magic_codes.MAX_DESCRIPTION} characters. Each slot's effect "
                                 "is fixed in the game code, so only its code and name change.")
        self._loading = False

    def commit_code(self, row: int, column: int, text: str) -> bool:
        """Change one magic code (column 2) or its menu name (column 3)."""
        if self._loading or not self._is_codes(self.section, self.index):
            return False
        raw = self.session.current_asset(AssetType.MISC, magic_codes.ENTRY)
        try:
            updated = magic_codes.with_text(raw, row, **({"code": text} if column == 2 else {"description": text}))
            found = magic_codes.problems(self.session.original_asset(AssetType.MISC, magic_codes.ENTRY), updated)
            if found:
                raise ValueError(found[0])
            changed = self.session.set_section_entry(AssetType.MISC, magic_codes.ENTRY, updated,
                f"Edit magic code {row} {'code' if column == 2 else 'name'}")
        except ValueError as error:
            self._show_entry()
            self.status.setText(f"Not changed: {error}")
            return False
        self._after_change()
        return changed

    def _plot_moved(self, record: int, value: float) -> None:
        if self.schema is not None and self.schema.plot:
            column = [f.key for f in self.schema.fields].index(self.schema.plot[0])
            self.commit_cell(record, column, f"{value:g}")

    def commit_cell(self, row: int, column: int, text: str, *, header: bool = False) -> bool:
        """Write one typed or picked value; returns True when the entry changed."""
        if self._loading or self.schema is None or self.section is None or self.index is None:
            return False
        fields = self.schema.header if header else self.schema.fields
        if column >= len(fields):
            return False
        field = fields[column]
        if field.read_only:
            return False
        raw = self.session.current_asset(self.section, self.index)
        if field.reference == "level" and ":" in text:
            text = text.split(":", 1)[0]
        try:
            if header:
                updated = self.schema.with_header(raw, field.key, text)
                where = field.label
            else:
                updated = self.schema.with_value(raw, row, field.key, text)
                where = f"{self.schema.label(row, raw)} {field.label}"
            problems = self.schema.problems(updated, self._original())
            if problems:
                raise ValueError(problems[0])
            changed = self.session.set_section_entry(self.section, self.index, updated,
                f"Edit {self.schema.title}: {where}")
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
                    child = QTreeWidgetItem((self._entry_name(section, entry), "", self._editor_label(section, entry)))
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
