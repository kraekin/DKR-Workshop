"""Game Data window: browse every ROM data section and edit the ones with known layouts.

Sections with a registered schema (src/core/data_schema.py) open as a table of
records; every cell edit goes straight into the session as one undoable step.
All other sections show their entries as read-only hex, with sizes, so the
data is visible before an editor for it exists.
"""
from __future__ import annotations

from dataclasses import dataclass
import struct

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget, QStyledItemDelegate,
    QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from src.core import ai_behaviour, game_text, id_lists, magic_codes, menu_text, misc_tables, particles, references, tt_ghosts
from src.core.data_schema import SECTION_DESCRIPTIONS, Field, Schema, schema_for, section_title
from src.core.editing import EditSession
from src.core.rom import INDEX_TABLES, AssetError, AssetType, RomImage
from src.core.section_writer import SECTION_SPECS
from src.ui.asset_picker import NONE, AssetArt, pick_asset
from src.ui.text_pages import GameTextPage, GlyphPainter, MenuTextPage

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


@dataclass(frozen=True)
class _Cell:
    """The value one table cell edits, whichever entry is shown later."""
    section: AssetType
    index: int
    schema: Schema
    field: Field
    record: int
    header: bool


class _FieldDelegate(QStyledItemDelegate):
    """Enum and level fields edit with a list of their allowed names; others as text."""

    def __init__(self, window: GameDataWindow, table: QTableWidget, *, header: bool = False) -> None:
        super().__init__(table)
        self.window = window
        self.header = header

    def _field(self, row: int, column: int) -> Field | None:
        return self.window.field_at(row, column, header=self.header)

    def createEditor(self, parent, option, index):  # noqa: N802 - Qt override
        field = self._field(index.row(), index.column())
        if field is None or field.read_only:
            return None
        row, column, header = index.row(), index.column(), self.header
        if self.window.picker(field, row) is not None:
            # Artwork is chosen by picture; open the picker once this edit request has finished.
            QTimer.singleShot(0, lambda: self.window.pick_cell(row, column, header=header))
            return None
        choices = self.window.choices(field, row)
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
        # Rebuilding the table inside the delegate's own commit would delete the
        # item being edited; apply the value once the editor has closed. By then a
        # click may have shown another entry, so note what the cell belongs to now.
        cell = self.window.cell_at(index.row(), index.column(), header=self.header)
        if cell is not None:
            QTimer.singleShot(0, lambda: self.window.write_cell(cell, text))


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


class ParticlePreviewWidget(QWidget):
    """Side view of one emitter releasing one particle kind (approximate preview, not the game renderer)."""

    def __init__(self, window: GameDataWindow, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.window = window
        self.setObjectName("gameDataParticlePreview")
        self.setMinimumHeight(200)
        self.model: particles.ParticlePreview | None = None
        self.scale = 1.0
        self.art_key = None
        self._tinted: dict[tuple, QImage | None] = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.partner_label = QLabel("Paired with", self)
        self.partner = QComboBox(self)
        self.partner.setAccessibleName("Preview partner")
        self.partner.setMaximumWidth(320)
        self.partner.currentIndexChanged.connect(lambda _: self.restart())
        restart = QPushButton("Restart", self)
        restart.clicked.connect(self.restart)
        row.addWidget(self.partner_label)
        row.addWidget(self.partner, 1)
        row.addWidget(restart)
        column.addLayout(row)
        self.canvas = QWidget(self)
        self.canvas.setMinimumHeight(170)
        self.canvas.paintEvent = self._paint  # type: ignore[method-assign]
        column.addWidget(self.canvas, 1)
        note = QLabel("Preview only, seen from the side: the emitter stands still (lines and trails sweep it to show "
                      "the ribbon); parent motion, the camera and the game renderer are not modelled.", self)
        note.setWordWrap(True)
        note.setStyleSheet("color: #94a3b8;")
        column.addWidget(note)
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)

    def show_entry(self, section: AssetType, index: int) -> None:
        session = self.window.session
        other = particles.BEHAVIOURS if section == particles.DESCRIPTORS else particles.DESCRIPTORS
        kind = "descriptor" if section == particles.DESCRIPTORS else "behaviour"
        partners = sorted(set(particles.header_pairs(session).get((kind, index), [])))
        count = session.section_count(other)
        self.partner.blockSignals(True)
        self.partner.clear()
        name = "Emitter" if other == particles.BEHAVIOURS else "Particle"
        for value in partners + [i for i in range(count) if i not in partners]:
            if value < count:
                self.partner.addItem(f"{name} {value}" + (" (used together in an object)" if value in partners else ""), value)
        self.partner.blockSignals(False)
        self.section, self.index = section, index
        self.restart()

    def restart(self) -> None:
        session = self.window.session
        value = self.partner.currentData()
        if value is None:
            self.model = None
            self.timer.stop()
            self.canvas.update()
            return
        if self.section == particles.DESCRIPTORS:
            descriptor = session.current_asset(particles.DESCRIPTORS, self.index)
            behaviour = session.current_asset(particles.BEHAVIOURS, int(value))
        else:
            behaviour = session.current_asset(particles.BEHAVIOURS, self.index)
            descriptor = session.current_asset(particles.DESCRIPTORS, int(value))
        loop = struct.unpack_from(">i", behaviour, 0x9C)[0]
        colours: tuple[tuple[int, int, int], ...] = ()
        if loop in particles.COLOUR_CYCLES:
            cycle = session.current_asset(AssetType.MISC, loop)
            count = struct.unpack_from(">i", cycle, 0)[0]
            colours = tuple(tuple(cycle[0x14 + 8 * k:0x17 + 8 * k]) for k in range(max(0, min(count, (len(cycle) - 0x14) // 8))))
        kind, texture = descriptor[0], struct.unpack_from(">H", descriptor, 4)[0]
        if kind == particles.KIND_SPRITE:
            self.art_key: tuple[str, int] | None = (references.SPRITE, texture)
        elif texture == 0xFFFF:
            self.art_key = None
        else:
            self.art_key = references.decode_texture(texture)
        frames = self.window.art.info(*self.art_key)[2] if self.art_key is not None else 1
        self.model = particles.ParticlePreview(descriptor, behaviour, colours, frames=max(1, frames),  # type: ignore[arg-type]
                                               moving=kind in (particles.KIND_LINE, particles.KIND_POINT))
        self.scale = 1.0
        self._tinted.clear()
        if self.isVisible():
            self.timer.start()
        self.canvas.update()

    def showEvent(self, event):  # noqa: N802 - Qt override
        super().showEvent(event)
        if self.model is not None:
            self.timer.start()

    def hideEvent(self, event):  # noqa: N802 - Qt override
        super().hideEvent(event)
        self.timer.stop()

    def _tick(self) -> None:
        if self.model is not None:
            self.model.step(2)  # The game usually runs two 60 Hz ticks per frame.
            self.canvas.update()

    def _paint(self, event) -> None:
        painter = QPainter(self.canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)  # the N64 filters textures too
        rect = self.canvas.rect()
        painter.fillRect(rect, QColor("#141a22"))
        cx, cy = rect.width() / 2, rect.height() * 0.6
        painter.setPen(QColor("#303b4b"))
        painter.drawLine(0, int(cy), rect.width(), int(cy))
        painter.drawLine(int(cx), 0, int(cx), rect.height())
        if self.model is None:
            painter.setPen(self.palette().text().color())
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Nothing to preview")
            return
        kind = self.model.d["kind"]
        # Frame at least 60 game units around the emitter (100 for sweeping trails) so one particle never
        # fills the view, and cap the zoom so the artwork is not blown up into blocks.
        floor = 100.0 if self.model.moving else 60.0
        reach = [(abs(p.x) + self._size(p, kind) / 2, p.y + self._size(p, kind) / 2, -p.y + self._size(p, kind) / 2)
                 for p in self.model.particles]
        side = max([floor] + [r[0] for r in reach])
        up = max([floor] + [r[1] for r in reach])
        down = max([floor * 0.6] + [r[2] for r in reach])  # less room below the emitter than above
        target = min(0.9 * min(cx / side, cy / up, (rect.height() - cy) / down), 6.0)
        self.scale = target if target < self.scale else self.scale + (target - self.scale) * 0.05
        if kind in (particles.KIND_LINE, particles.KIND_POINT):
            self._paint_ribbon(painter, cx, cy)
        else:
            for p in self.model.particles:
                self._paint_particle(painter, p, cx, cy, kind)
        painter.setOpacity(1.0)
        painter.setPen(QColor("#e5e7eb"))
        art = references.describe_asset(*self.art_key) if self.art_key is not None else "no texture"
        painter.drawText(8, 16, f"{len(self.model.particles)} particles · tick {self.model.tick} · {art}")

    def _size(self, p: particles.PreviewParticle, kind: int) -> float:
        """World size of a particle: sprite pixels × scale, a 12-unit quad for rectangles (particles.c:107)."""
        if kind == particles.KIND_SPRITE and self.art_key is not None:
            width, height, _ = self.window.art.info(*self.art_key)
            return max(width, height, 1) * p.scale
        return 12 * p.scale

    def _image(self, frame: int, colour: tuple[int, int, int], tint: float) -> QImage | None:
        if self.art_key is None:
            return None
        key = frame, colour, round(tint, 2)
        if key not in self._tinted:
            frames = self.window.art.frames(*self.art_key)
            image = None
            if frames:
                pixels = np.array(frames[frame % len(frames)], dtype=np.float32)
                if tint > 0:
                    pixels[..., :3] *= (1 - tint) + tint * np.array(colour, dtype=np.float32) / 255
                pixels = np.ascontiguousarray(np.clip(pixels, 0, 255).astype(np.uint8))
                image = QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0],
                               QImage.Format.Format_RGBA8888).copy()
            self._tinted[key] = image
            if len(self._tinted) > 512:
                self._tinted.pop(next(iter(self._tinted)))
        return self._tinted[key]

    def _paint_particle(self, painter: QPainter, p: particles.PreviewParticle, cx: float, cy: float, kind: int) -> None:
        opacity = max(0.0, min(1.0, p.opacity / 255))
        if opacity <= 0:
            return
        image = self._image(int(p.frame), tuple(int(c) for c in p.colour), p.tint)
        size = max(2.0, self._size(p, kind) * self.scale)
        painter.save()
        painter.translate(cx + p.x * self.scale, cy - p.y * self.scale)
        painter.rotate(-p.roll * 360 / 65536)
        painter.setOpacity(opacity)
        if image is None or image.isNull():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(*(int(c) for c in p.colour)))
            painter.drawEllipse(QPointF(0, 0), size / 2, size / 2)
        else:
            aspect = image.height() / max(1, image.width())
            width = size if aspect <= 1 else size / aspect
            painter.drawImage(QRectF(-width / 2, -width * aspect / 2, width, width * aspect), image)
        painter.restore()

    def _paint_ribbon(self, painter: QPainter, cx: float, cy: float) -> None:
        """Lines and trails join the particles in order (particles.c:2037, 2503)."""
        points = self.model.particles if self.model is not None else []
        for a, b in zip(points, points[1:]):
            r, g, bl = (int(c) for c in b.colour)
            pen = QPen(QColor(r, g, bl, max(0, min(255, int(b.opacity)))))
            pen.setWidthF(max(1.0, 2 * b.scale * self.scale))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx + a.x * self.scale, cy - a.y * self.scale),
                             QPointF(cx + b.x * self.scale, cy - b.y * self.scale))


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
        self.transposed = False
        self._table_shape: tuple | None = None  # The entry and layout the table shows.
        self._thumbs: dict[tuple[str, int], QIcon | None] = {}
        self._thumbs_revision = session.image_revision
        self._drafts: dict[int, str] = {}  # Game text typed but not applied, by entry.
        self._text_entry: int | None = None  # The entry the text page shows.
        self.art = AssetArt(session)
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
        buttons.addButton(self.add_copy, QDialogButtonBox.ButtonRole.ActionRole)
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
        # Graph or particle preview above the fields; drag the handle between them to resize.
        self.record_split = QSplitter(Qt.Orientation.Vertical, self.table_page)
        self.record_split.setObjectName("gameDataRecordSplit")
        self.record_split.setChildrenCollapsible(False)
        self.record_split.setHandleWidth(8)
        records.addWidget(self.record_split, 1)
        self.plot = CurvePlot(self.record_split)
        self.plot.point_moved.connect(self._plot_moved)
        self.record_split.addWidget(self.plot)
        self.preview = ParticlePreviewWidget(self, self.record_split)
        self.preview.hide()
        self.record_split.addWidget(self.preview)
        fields = QWidget(self.record_split)
        field_column = QVBoxLayout(fields)
        field_column.setContentsMargins(0, 0, 0, 0)
        field_column.setSpacing(8)
        self.header_table = self._make_table("gameDataHeader", "Entry fields", header=True)
        self.header_table.setRowCount(1)
        self.header_table.verticalHeader().setVisible(False)
        field_column.addWidget(self.header_table)
        self.table = self._make_table("gameDataTable", "Records")
        field_column.addWidget(self.table, 1)
        self.record_split.addWidget(fields)
        self.record_split.setStretchFactor(0, 0)
        self.record_split.setStretchFactor(1, 0)
        self.record_split.setStretchFactor(2, 1)
        # Heights the user chose for the graph and the preview (Qt forgets them while a pane is hidden).
        self._top_heights: dict[int, int] = {}
        self.record_split.splitterMoved.connect(lambda *_: self._remember_split())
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
        self.glyphs = GlyphPainter(self.session)
        self.menu_page = MenuTextPage(self.glyphs, self.pages)
        self.menu_page.commit.connect(self.commit_menu_string)
        self.pages.addWidget(self.menu_page)
        self.text_page = GameTextPage(self.glyphs, self.pages)
        self.text_page.apply.connect(self.apply_game_text)
        self.pages.addWidget(self.text_page)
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
        self.add_copy = QPushButton("Add a &copy as a new entry", panel)
        self.add_copy.setToolTip("Append a copy of this entry to the end of the table (one undoable step)")
        self.add_copy.clicked.connect(self._add_copy)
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
        if section not in SECTION_SPECS or section == tt_ghosts.GHOSTS:
            return ""  # Ghosts have their own window.
        if index is None:
            return "Editable"
        if self._is_codes(section, index):
            return "Codes"
        if section in (AssetType.MENU_TEXT, AssetType.GAME_TEXT):
            return "Text"
        return "Table" if schema_for(section, index) is not None else ""

    @staticmethod
    def _is_codes(section: AssetType | None, index: int | None) -> bool:
        return section == AssetType.MISC and index == magic_codes.ENTRY and section in SECTION_SPECS

    def _entry_name(self, section: AssetType, entry: int) -> str:
        schema = schema_for(section, entry)
        title = schema.title if schema is not None else misc_tables.TITLES.get(entry, "") if section == AssetType.MISC else ""
        if section == AssetType.AI_BEHAVIOUR:
            title = ai_behaviour.preset_name(entry)
        if section == AssetType.MENU_TEXT and section in SECTION_SPECS:
            return menu_text.LANGUAGES[entry] if entry < len(menu_text.LANGUAGES) else str(entry)
        if section == tt_ghosts.GHOSTS and section in SECTION_SPECS:
            return f"{entry}  {tt_ghosts.ghost_label(tt_ghosts.parse(self._current(section, entry)))}"
        if section == AssetType.GAME_TEXT and section in SECTION_SPECS:
            raw = self.session.current_asset(section, entry)
            first = game_text.first_line(raw, game_text.is_subtitle(self.session.rom.section(AssetType.GAME_TEXT_TABLE), entry)) \
                if entry // game_text.PER_LANGUAGE in game_text.EDITABLE_LANGUAGES else ""
            return game_text.label(entry) + (f"  “{first[:28]}”" if first else "")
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

    # Game text that was typed but not applied ------------------------------

    def _keep_draft(self) -> None:
        """Remembers the text page's changes before it shows something else."""
        if self._text_entry is None:
            return
        draft = self.text_page.pending()
        if draft is None:
            self._drafts.pop(self._text_entry, None)
        else:
            self._drafts[self._text_entry] = draft

    def drop_drafts(self) -> None:
        self._drafts.clear()
        self._text_entry = None

    def settle_drafts(self) -> bool:
        """Asks what to do with text that was typed but not applied. False: the user wants to go on editing."""
        self._keep_draft()
        if not self._drafts:
            return True
        names = ", ".join(game_text.label(index) for index in sorted(self._drafts))
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, "Game text not applied", f"Apply the changes you typed in game text {names}?",
                                      buttons.Apply | buttons.Discard | buttons.Cancel, buttons.Apply)
        if answer == buttons.Discard:
            shown = self._text_entry
            self.drop_drafts()
            if self.section == AssetType.GAME_TEXT and self.index == shown and shown is not None:
                self._show_entry()
            return True
        if answer != buttons.Apply:
            return False
        for index, script in sorted(self._drafts.items()):
            self.select_entry(AssetType.GAME_TEXT, index)
            self.apply_game_text(script)
            if index in self._drafts:
                return False  # The entry is open, and the status says what is wrong with it.
        return True

    def reject(self) -> None:
        """Esc and the close box both end here."""
        if self.settle_drafts():
            super().reject()

    def _select(self, item: QTreeWidgetItem | None) -> None:
        self._keep_draft()
        self._text_entry = None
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
        self.add_copy.setEnabled(False)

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
        self.add_copy.setEnabled(False)

    def _show_entry(self) -> None:
        assert self.section is not None and self.index is not None
        self._keep_draft()
        self._text_entry = None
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
            appended = index >= self.session.stored_count(section)
            details.append("New entry" if appended else "Edited" if raw != self.session.original_asset(section, index) else "Original")
        else:
            details.append("View only")
        self.caption.setText(" · ".join(d for d in details if d))
        self.status.setText("\n".join(self.schema.notes) if self.schema else "")
        if self._is_codes(section, index):
            self._fill_codes(raw)
            self.pages.setCurrentWidget(self.codes_page)
        elif editable and section == AssetType.MENU_TEXT:
            self.menu_page.show_block(index, raw, self.session.original_asset(section, index))
            self.pages.setCurrentWidget(self.menu_page)
            self.status.setText("\n".join(menu_text.warnings(self.session, raw, self.session.original_asset(section, index))
                                          if index in menu_text.EDITABLE else ()) or
                                "Edit a string in the table. Only English and French can be chosen in the USA game; "
                                "German is reachable through save data.")
        elif editable and section == AssetType.GAME_TEXT:
            subtitle = game_text.is_subtitle(self.session.rom.section(AssetType.GAME_TEXT_TABLE), index)
            editable_text = index // game_text.PER_LANGUAGE in game_text.EDITABLE_LANGUAGES
            self.text_page.show_entry(raw, subtitle, editable_text, self._drafts.get(index))
            self._text_entry = index
            self.pages.setCurrentWidget(self.text_page)
            found = game_text.warnings(self.session, index, raw) if editable_text else ()
            self.status.setText("\n".join(("Check: " + w for w in found)) or
                                ("Voice subtitle" if subtitle else "Textbox") + f" · {len(raw)} B")
        elif self.schema is not None:
            self._fill_table(raw)
            self.pages.setCurrentWidget(self.table_page)
        else:
            self.hex.setPlainText(hex_dump(raw))
            self.pages.setCurrentWidget(self.hex)
        appended = editable and index >= self.session.stored_count(section)
        self.revert.setEnabled(editable and not appended and raw != self.session.original_asset(section, index))
        spec = SECTION_SPECS.get(section)
        growable = spec is not None and spec.kind == "indexed" and spec.max_appends > 0
        self.add_copy.setVisible(growable)
        self.add_copy.setEnabled(growable and len(self.session.section_appends(section)) < spec.max_appends)
        showing = self.schema is not None and section in (particles.DESCRIPTORS, particles.BEHAVIOURS)
        self.preview.setVisible(showing)
        if showing:
            self._size_split()
            self.preview.show_entry(section, index)

    def _remember_split(self) -> None:
        sizes = self.record_split.sizes()
        for pane, widget in enumerate((self.plot, self.preview)):
            if widget.isVisibleTo(self) and sizes[pane] > 0:
                self._top_heights[pane] = sizes[pane]

    def _size_split(self) -> None:
        """Give a shown graph or preview its remembered height (first time: 40 % / half of the page)."""
        total = max(600, sum(self.record_split.sizes()) or self.record_split.height())
        tops = []
        for pane, (widget, share) in enumerate(((self.plot, 0.4), (self.preview, 0.5))):
            shown = widget.isVisibleTo(self)
            tops.append(self._top_heights.setdefault(pane, int(total * share)) if shown else 0)
        rest = max(200, total - sum(tops))
        self.record_split.setSizes(tops + [rest])

    def _record(self, row: int) -> int:
        return 0 if self.transposed else row

    def picker(self, field: Field, row: int) -> dict | None:
        """How a field's artwork is chosen by picture: allowed tables, current choice, rules (None: not artwork)."""
        schema, section, index = self.schema, self.section, self.index
        if schema is None or section is None or index is None or field not in schema.fields:
            return None
        record = self._record(row)
        raw = self.session.current_asset(section, index)
        base = schema.base(record, raw)
        value = int(field.read_stored(raw, base))
        kind = field.reference
        if kind == "sprite":
            return {"kinds": (references.SPRITE,), "current": (references.SPRITE, value)}
        if kind in ("texture_2d", "texture_3d"):
            return {"kinds": (kind,), "current": (kind, value)}
        if kind == "texture":
            return {"kinds": references.TEXTURES, "current": references.decode_texture(value)}
        if kind == "particle_texture":
            particle = raw[base]
            if particle == particles.KIND_SPRITE:
                return {"kinds": (references.SPRITE,), "current": (references.SPRITE, value)}
            return {"kinds": references.TEXTURES, "current": None if value == 0xFFFF else references.decode_texture(value),
                    "allow_none": particle in (particles.KIND_LINE, particles.KIND_POINT)}
        if kind in ("slot_asset", "weather_asset"):
            original = self._original() or raw
            now, before = schema.thumbnail(raw, record), schema.thumbnail(original, record)
            if now is None or now[0] not in ("texture", "sprite"):
                return None  # Objects and models are chosen from a named list.
            frames = id_lists.asset_frames(self.session, *before) if before is not None else 1
            if now[0] == "sprite":
                return {"kinds": (references.SPRITE,), "current": (references.SPRITE, now[1]), "minimum_frames": frames}
            kinds = references.TEXTURES if kind == "weather_asset" else (references.TEXTURE_2D,)
            return {"kinds": kinds, "current": references.decode_texture(now[1]), "minimum_frames": frames}
        return None

    def pick_cell(self, row: int, column: int, *, header: bool = False) -> bool:
        """Choose a cell's artwork in the picker and write it; returns True when the entry changed."""
        field = self.field_at(row, column, header=header)
        spec = self.picker(field, row) if field is not None and not header else None
        if field is None or spec is None or self.schema is None or self.section is None or self.index is None:
            return False
        chosen = self._pick(spec, title=f"Choose {field.label.lower()}")
        if chosen is None:
            return False
        return self.commit_artwork(row, field, *chosen)

    def _pick(self, spec: dict, title: str) -> tuple[str, int] | None:
        """The picker dialog (tests replace this with a stand-in)."""
        return pick_asset(self, self.session, spec["kinds"], spec.get("current"), art=self.art, title=title,
                          minimum_frames=spec.get("minimum_frames", 1), allow_none=spec.get("allow_none", False))

    def commit_artwork(self, row: int, field: Field, kind: str, ident: int) -> bool:
        """Write a chosen texture or sprite into a field (and the table bit where the layout keeps it apart)."""
        assert self.schema is not None and self.section is not None and self.index is not None
        record = self._record(row)
        raw = self.session.current_asset(self.section, self.index)
        try:
            if (kind, ident) == NONE:
                updated = self.schema.with_value(raw, record, field.key, 0xFFFF)
            elif field.reference == "weather_asset":
                updated = self.schema.with_value(raw, record, "table", int(kind == references.TEXTURE_3D))
                updated = self.schema.with_value(updated, record, field.key, ident)
            elif field.reference in ("slot_asset", "sprite", "texture_2d", "texture_3d"):
                updated = self.schema.with_value(raw, record, field.key, ident)
            else:
                updated = self.schema.with_value(raw, record, field.key, references.encode_texture(kind, ident))
            problems = self.schema.problems(updated, self._original())
            if problems:
                raise ValueError(problems[0])
            changed = self.session.set_section_entry(self.section, self.index, updated,
                f"Edit {self.schema.title}: {self.schema.label(record, raw)} {field.label}")
        except ValueError as error:
            self._show_entry()
            self.status.setText(f"Not changed: {error}")
            return False
        self._after_change()
        return changed

    def choices(self, field: Field, row: int = 0) -> list[tuple[int, str]]:
        """Values a field may take, for a pick list (empty: type a value)."""
        if field.enum:
            return list(field.enum)
        if field.reference == "colour_cycle":
            return references.colour_cycle_choices()
        if field.reference == "font_texture" and self.schema is not None and self.section is not None:
            from src.core.fonts import FONT_NAMES, GLYPHS, parse_fonts
            font = min(row // GLYPHS, len(FONT_NAMES) - 1)
            parsed = parse_fonts(self.session.current_asset(self.section, 0))[font]
            return [(n, f"{n}: texture {t}") for n, t in enumerate(parsed.textures)] + [(255, "255: No glyph")]
        if field.reference == "slot_asset" and self.schema is not None and self.section is not None:
            picture = self.schema.thumbnail(self.session.current_asset(self.section, 0), self._record(row))
            if picture is not None and picture[0] == "object":
                return references.object_choices(self.session, none=None)
            if picture is not None and picture[0] == "model":
                return references.model_choices(self.session)
            return []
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
        if field.reference == "colour_cycle":
            value = int(field.read_stored(raw, base))
            return dict(references.colour_cycle_choices()).get(value, str(value))
        if field.reference == "particle_texture":
            value = int(field.read_stored(raw, base))
            if value == 0xFFFF:
                return "No texture"
            kind = references.SPRITE if raw[base] == particles.KIND_SPRITE else references.decode_texture(value)[0]
            return references.describe_asset(kind, value if kind == references.SPRITE else value & 0x7FFF)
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
            self._place(table, row, column, cell)
        for offset, triple in enumerate(swatches):
            schema = self.schema
            assert schema is not None
            rgb = [int(schema.field(key).read_stored(raw, base)) for key in triple]
            swatch = QTableWidgetItem("")
            swatch.setFlags(Qt.ItemFlag.ItemIsEnabled)
            swatch.setBackground(QColor(*rgb))
            swatch.setToolTip(f"RGB {rgb[0]}, {rgb[1]}, {rgb[2]}")
            self._place(table, row, len(fields) + offset, swatch)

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

    def _original(self, section: AssetType | None = None, index: int | None = None) -> bytes | None:
        """An entry's original bytes (default: the shown entry); None for a new entry."""
        section = self.section if section is None else section
        index = self.index if index is None else index
        assert section is not None and index is not None
        return None if index >= self.session.stored_count(section) else self.session.original_asset(section, index)

    @staticmethod
    def _place(table: QTableWidget, row: int, column: int, cell: QTableWidgetItem) -> None:
        """Show `cell`. An item that is already there only changes where it differs, which
        keeps the current cell and an editor that Tab has opened in another one."""
        shown = table.item(row, column)
        if shown is None:
            table.setItem(row, column, cell)
            return
        if shown.text() != cell.text():
            shown.setText(cell.text())
        if shown.toolTip() != cell.toolTip():
            shown.setToolTip(cell.toolTip())
        if shown.font() != cell.font():
            shown.setFont(cell.font())
        if shown.flags() != cell.flags():
            shown.setFlags(cell.flags())
        if shown.background() != cell.background():
            shown.setBackground(cell.background())
        if shown.icon().cacheKey() != cell.icon().cacheKey():
            shown.setIcon(cell.icon())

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
        # The same entry with the same layout is updated in place (see _place).
        shape = (self.section, self.index, count, tuple(f.key for f in (*schema.header, *schema.fields)))
        rebuild, self._table_shape = shape != self._table_shape, shape
        self.header_table.setVisible(bool(schema.header))
        if schema.header:
            if rebuild:
                self.header_table.clear()
            self._set_headers(self.header_table, schema.header)
            self._fill_row(self.header_table, 0, schema.header, raw, original, 0)
            self._fit_columns(self.header_table)
            wide = sum(self.header_table.columnWidth(c) for c in range(self.header_table.columnCount())) \
                + self.header_table.verticalHeader().width() > self.header_table.width()
            self.header_table.setFixedHeight(self.header_table.horizontalHeader().height()
                                             + self.header_table.rowHeight(0) + 2 * self.header_table.frameWidth()
                                             + (self.header_table.horizontalScrollBar().sizeHint().height() if wide else 0))
        if rebuild:
            self.table.clear()
        self.transposed = count == 1 and len(schema.fields) > 8
        if self.transposed:
            self._fill_transposed(schema, raw, original)
        else:
            thumbs = 1 if schema.thumbnail else 0
            self._set_headers(self.table, schema.fields, len(schema.colours))
            if thumbs:
                self.table.setColumnCount(self.table.columnCount() + 1)
                self.table.setHorizontalHeaderItem(self.table.columnCount() - 1, QTableWidgetItem("Preview"))
            self.table.setRowCount(count)
            for row in range(count):
                self.table.setVerticalHeaderItem(row, QTableWidgetItem(schema.label(row, raw)))
                self._fill_row(self.table, row, schema.fields, raw, original, schema.base(row, raw), schema.colours)
                if thumbs:
                    self._set_thumbnail(row, self.table.columnCount() - 1, schema.thumbnail(raw, row))
            if thumbs:
                self.table.verticalHeader().setDefaultSectionSize(40)
                self.table.setIconSize(QSize(64, 32))
            else:
                self.table.verticalHeader().setDefaultSectionSize(self.table.fontMetrics().height() + 12)
        self._fit_columns(self.table)
        self.plot.setVisible(bool(schema.plot))
        self._size_split()
        if schema.plot:
            key, shown = schema.plot[0], min(count, schema.plot_records or count)
            self.plot.set_values([float(schema.value(raw, i, key)) for i in range(shown)],
                                 [float(schema.value(original, i, key)) for i in range(shown)] if original else [])
        self._loading = False

    def field_at(self, row: int, column: int, *, header: bool = False) -> Field | None:
        """The field a table cell edits (records are rows, or fields are rows when transposed)."""
        schema = self.schema
        if schema is None:
            return None
        fields = schema.header if header else schema.fields
        index = row if (self.transposed and not header) else column
        return fields[index] if 0 <= index < len(fields) else None

    def _fill_transposed(self, schema: Schema, raw: bytes, original: bytes | None) -> None:
        """One record with many fields: one row per field."""
        self.table.setColumnCount(1)
        self.table.setHorizontalHeaderItem(0, QTableWidgetItem("Value"))
        rows = len(schema.fields) + len(schema.colours)
        self.table.setRowCount(rows)
        bold = QFont(self.table.font())
        bold.setBold(True)
        base = schema.base(0, raw)
        picture = schema.thumbnail(raw, 0) if schema.thumbnail else None
        for row, field in enumerate(schema.fields):
            header = QTableWidgetItem(field.label + (f" ({field.unit})" if field.unit else ""))
            header.setToolTip("\n".join(t for t in (field.note, f"Offset 0x{field.offset:X}, {field.kind}"
                                                      + (f", bits 0x{field.mask:X}" if field.mask else "")) if t))
            self.table.setVerticalHeaderItem(row, header)
            cell = QTableWidgetItem(self._cell_text(field, raw, base))
            flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
            if not field.read_only:
                flags |= Qt.ItemFlag.ItemIsEditable
            cell.setFlags(flags)
            cell.setToolTip(field.note)
            if original is not None and len(original) == len(raw) and field.read_stored(raw, base) != field.read_stored(original, base):
                cell.setFont(bold)
                cell.setToolTip(f"Original: {self._cell_text(field, original, base)}")
            if picture is not None and field.key == "texture":
                icon = self._thumbnail(*picture)
                if icon is not None:
                    cell.setIcon(icon)
            self._place(self.table, row, 0, cell)
        for n, triple in enumerate(schema.colours):
            rgb = [int(schema.field(key).read_stored(raw, base)) for key in triple]
            self.table.setVerticalHeaderItem(len(schema.fields) + n, QTableWidgetItem("Colour"))
            swatch = QTableWidgetItem("")
            swatch.setFlags(Qt.ItemFlag.ItemIsEnabled)
            swatch.setBackground(QColor(*rgb))
            self._place(self.table, len(schema.fields) + n, 0, swatch)
        self.table.setIconSize(QSize(48, 24))
        self.table.verticalHeader().setDefaultSectionSize(self.table.fontMetrics().height() + 12)

    def _thumbnail(self, kind: str, ident: int) -> QIcon | None:
        if self._thumbs_revision != self.session.image_revision:
            self._thumbs_revision = self.session.image_revision
            self._thumbs.clear()
        key = (kind, ident)
        if key in self._thumbs:
            return self._thumbs[key]
        icon = None
        try:
            from src.core.image_assets import sprite_canvas
            from src.core.textures import load_texture
            if kind == "sprite":
                pixels = sprite_canvas(self.source, ident).pixels
            elif kind == "texture":
                table = AssetType.TEXTURES_3D if ident & 0x8000 else AssetType.TEXTURES_2D
                pixels = load_texture(self.source, ident & 0x7FFF, asset_type=table).frames[0].pixels
            else:
                pixels = None
            if pixels is not None:
                from src.ui.image_browser import image_pixmap
                icon = QIcon(image_pixmap(pixels, QSize(64, 32)))
        except Exception:  # Missing or broken artwork just has no picture.
            icon = None
        self._thumbs[key] = icon
        return icon

    def _set_thumbnail(self, row: int, column: int, picture: tuple[str, int] | None) -> None:
        cell = QTableWidgetItem("")
        cell.setFlags(Qt.ItemFlag.ItemIsEnabled)
        if picture is not None:
            icon = self._thumbnail(*picture)
            if icon is not None:
                cell.setIcon(icon)
            else:
                cell.setText({"model": "Model", "object": "Object"}.get(picture[0], "Missing"))
            cell.setToolTip(f"{picture[0]} {picture[1] & 0x7FFF if picture[0] == 'texture' else picture[1]}"
                            + (" (3D table)" if picture[0] == "texture" and picture[1] & 0x8000 else ""))
        self._place(self.table, row, column, cell)

    def _add_copy(self) -> None:
        if self.section is None or self.index is None:
            return
        try:
            added = self.session.append_section_entry(self.section, self.session.current_asset(self.section, self.index))
        except ValueError as error:
            self.status.setText(f"Not added: {error}")
            return
        self._signature = self.session._signature()
        self._refresh_sizes()
        self.data_changed.emit()
        self.select_entry(self.section, added)
        self.status.setText(f"Added entry {added}. Object headers can now use it; Ctrl+Z removes it.")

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
                self._place(self.codes, row, column, cell)
        self.codes.resizeColumnsToContents()
        used = magic_codes.used_bytes(codes)
        self.codes_space.setText(f"Space: {used:,} of {len(raw):,} B used. Codes are 1-{magic_codes.MAX_CODE} letters "
                                 f"A-Z; names are up to {magic_codes.MAX_DESCRIPTION} characters. Each slot's effect "
                                 "is fixed in the game code, so only its code and name change.")
        self._loading = False

    def _show_current(self) -> None:
        """Show the selected entry again (nothing to do on a section's own page)."""
        if self.section is not None and self.index is not None:
            self._show_entry()

    def commit_code(self, row: int, column: int, text: str) -> bool:
        """Change one magic code (column 2) or its menu name (column 3)."""
        if self._loading:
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
            self._show_current()
            self.status.setText(f"Not changed: {error}")
            return False
        self._after_change()
        return changed

    def commit_menu_string(self, row: int, text: str) -> bool:
        """Change one menu string of the selected language."""
        if self.section != AssetType.MENU_TEXT or self.index is None:
            return False
        raw = self.session.current_asset(AssetType.MENU_TEXT, self.index)
        try:
            updated = menu_text.with_string(raw, row, text)
            changed = self.session.set_section_entry(AssetType.MENU_TEXT, self.index, updated,
                f"Edit {menu_text.LANGUAGES[self.index]} menu text {menu_text.label(row)}")
        except ValueError as error:
            self._show_entry()
            self.status.setText(f"Not changed: {error}")
            return False
        self._after_change()
        return changed

    def apply_game_text(self, script: str) -> bool:
        """Write the selected game text entry from its script."""
        if self.section != AssetType.GAME_TEXT or self.index is None:
            return False
        subtitle = game_text.is_subtitle(self.session.rom.section(AssetType.GAME_TEXT_TABLE), self.index)
        raw = self.session.current_asset(AssetType.GAME_TEXT, self.index)
        try:
            updated = game_text.from_script(raw, script, subtitle)
            changed = self.session.set_section_entry(AssetType.GAME_TEXT, self.index, updated,
                f"Edit game text {game_text.label(self.index)}")
        except ValueError as error:
            self.status.setText(f"Not changed: {error}")
            return False
        self._drafts.pop(self.index, None)
        self._text_entry = None
        self._after_change()
        item = self.tree.currentItem()
        if item is not None and item.data(0, ROLE) == (int(AssetType.GAME_TEXT), self.index):
            item.setText(0, self._entry_name(AssetType.GAME_TEXT, self.index))
        return changed

    def _plot_moved(self, record: int, value: float) -> None:
        if self.schema is not None and self.schema.plot:
            column = [f.key for f in self.schema.fields].index(self.schema.plot[0])
            self.commit_cell(record, column, f"{value:g}")

    def cell_at(self, row: int, column: int, *, header: bool = False) -> _Cell | None:
        """What a table cell edits, or None when it can't be changed."""
        if self._loading or self.schema is None or self.section is None or self.index is None:
            return None
        field = self.field_at(row, column, header=header)
        if field is None or field.read_only:
            return None
        return _Cell(self.section, self.index, self.schema, field, 0 if self.transposed or header else row, header)

    def commit_cell(self, row: int, column: int, text: str, *, header: bool = False) -> bool:
        """Write one typed or picked value; returns True when the entry changed."""
        cell = self.cell_at(row, column, header=header)
        return cell is not None and self.write_cell(cell, text)

    def write_cell(self, cell: _Cell, text: str) -> bool:
        schema, field = cell.schema, cell.field
        raw = self.session.current_asset(cell.section, cell.index)
        if field.reference and ":" in text:
            text = references.choice_value(text)
        try:
            if cell.header:
                updated = schema.with_header(raw, field.key, text)
                where = field.label
            else:
                updated = schema.with_value(raw, cell.record, field.key, text)
                where = f"{schema.label(cell.record, raw)} {field.label}"
            problems = schema.problems(updated, self._original(cell.section, cell.index))
            if problems:
                raise ValueError(problems[0])
            changed = self.session.set_section_entry(cell.section, cell.index, updated,
                f"Edit {schema.title}: {where}")
        except ValueError as error:
            self._show_current()  # Puts the stored value back in the cell.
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
        if self.section == AssetType.GAME_TEXT:
            self._drafts.pop(self.index, None)
            self._text_entry = None
        self._after_change()

    def _after_change(self) -> None:
        self._signature = self.session._signature()
        self._show_current()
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
