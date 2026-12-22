"""T.T. Ghosts: see, change, import and export the staff runs of Time Trial.

The window lists the ghosts and edits the selected one; the run itself is drawn in the track view, where its
nodes can be dragged. Every change is one undo step (core/tt_ghosts.py).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import math
from pathlib import Path
import time

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QHideEvent, QKeySequence, QShortcut, QShowEvent
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QSlider, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from src.core import tt_ghosts as tt
from src.core.data_schema import format_time, parse_time
from src.core.editing import EditSession
from src.core.misc_tables import CHARACTERS, level_label
from src.core.object_models import ModelInstance, ObjectLibrary
from src.renderer.viewport import Viewport

M, L, XL = 8, 12, 16
MUTED, WARNING = "color: #94a3b8;", "color: #f0b860;"
COLUMNS = ("Time", "X", "Y", "Z", "Facing", "Pitch", "Tilt", "Speed")
AXES, ANGLES = {1: "x", 2: "y", 3: "z"}, {4: "yaw", 5: "pitch", 6: "roll"}
FILES = "T.T. ghosts (*.json *.csv *.mpk *.pak *.n64);;All files (*)"

Racer = Callable[[int], tuple[ObjectLibrary, ModelInstance] | None]


class GhostWindow(QDialog):
    data_changed = Signal()
    history_requested = Signal(bool)
    level_requested = Signal(int)

    def __init__(self, session: EditSession, viewport: Viewport, level: int, racer: Racer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session, self.viewport, self.racer = session, viewport, racer
        self.level = level  # The level in the track view.
        self.index = 0
        self.ghosts: tuple[tt.Ghost, ...] = ()
        self.draft: tt.Ghost | None = None  # While a node is dragged.
        self.last_folder = Path.home()
        self._started = 0.
        self._open = False  # isVisible() is still true while the window hides.
        self.setWindowTitle("T.T. ghosts")
        self.setObjectName("ghostWindow")
        self.setMinimumSize(820, 520)
        self.resize(960, 680)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(XL, XL, XL, XL)
        layout.setSpacing(L)
        splitter = QSplitter(self)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_list())
        splitter.addWidget(self._build_detail())
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([310, 620])
        layout.addWidget(splitter, 1)
        layout.addLayout(self._build_buttons())
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick)
        for keys, redo in ((QKeySequence.StandardKey.Undo, False), (QKeySequence.StandardKey.Redo, True)):
            QShortcut(QKeySequence(keys), self).activated.connect(lambda again=redo: self.history_requested.emit(again))
        viewport.ghost_node_picked.connect(self._picked)
        viewport.ghost_drag_preview.connect(self._dragged)
        viewport.ghost_drag_finished.connect(self._drag_finished)
        self.refresh()
        self.list.setCurrentItem(self.list.topLevelItem(self._ghost_of(level) or 0))

    # Construction

    def _build_list(self) -> QWidget:
        self.list = QTreeWidget(self)
        self.list.setHeaderLabels(["Track", "Vehicle", "T.T.'s time"])
        self.list.setRootIsDecorated(False)
        self.list.setAccessibleName("T.T. ghosts")
        self.list.setMinimumWidth(270)
        header = self.list.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.list.currentItemChanged.connect(self._ghost_selected)
        return self.list

    def _build_detail(self) -> QWidget:
        panel = QWidget(self)
        column = QVBoxLayout(panel)
        column.setContentsMargins(L, 0, 0, 0)
        column.setSpacing(L)
        form = QFormLayout()
        form.setHorizontalSpacing(L)
        form.setVerticalSpacing(M)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
        self.track, self.vehicle = QComboBox(self), QComboBox(self)
        self.track.setAccessibleName("Track of the ghost")
        self.vehicle.setAccessibleName("Vehicle of the ghost")
        for level in range(self.session.rom.count(tt.AssetType.LEVEL_HEADERS)):
            self.track.addItem(level_label(level), level)
        self.vehicle.addItems(tt.VEHICLES)
        self.vehicle.setToolTip("T.T. only appears in the track's default vehicle")
        self.track.activated.connect(self._target_changed)
        self.vehicle.activated.connect(self._target_changed)
        form.addRow("Track", self._row(self.track, self.vehicle))
        self.finish, self.unlock = QLineEdit(self), QLineEdit(self)
        for edit, name in ((self.finish, "T.T.'s finish time"), (self.unlock, "Unlock time")):
            edit.setAccessibleName(name)
            edit.setFixedWidth(110)
        self.finish.setToolTip("The time to beat, as minutes:seconds.hundredths")
        self.unlock.setToolTip("T.T. appears once the player's best time on this track is this fast")
        self.finish.editingFinished.connect(self._finish_edited)
        self.unlock.editingFinished.connect(self._unlock_edited)
        self.match_speed = QCheckBox("Drive faster or slower to match", self)
        self.match_speed.setChecked(True)
        self.match_speed.setToolTip("Off: only the time to beat changes, and T.T. drives as before")
        form.addRow("T.T.'s time", self._row(self.finish, self.match_speed))
        form.addRow("Appears after beating", self._row(self.unlock))
        column.addLayout(form)
        self.warning = QLabel(self)
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet(WARNING)
        column.addWidget(self.warning)
        self.play = QPushButton("Play", self)
        self.play.setCheckable(True)
        self.play.setAutoDefault(False)
        self.play.toggled.connect(self._play_toggled)
        self.slider = QSlider(Qt.Orientation.Horizontal, self)
        self.slider.setAccessibleName("Race time")
        self.slider.setPageStep(5 * 60)
        self.slider.setSingleStep(tt.NODE_FRAMES)
        self.slider.valueChanged.connect(self._scrubbed)
        self.clock = QLabel(self)
        self.clock.setMinimumWidth(self.clock.fontMetrics().horizontalAdvance("00:00.00 of 00:00.00"))
        self.clock.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row = QHBoxLayout()
        row.setSpacing(M)
        row.addWidget(self.play)
        row.addWidget(self.slider, 1)
        row.addWidget(self.clock)
        column.addLayout(row)
        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setAccessibleName("Nodes of the run")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.verticalHeader().setMinimumWidth(40)
        self.table.horizontalHeaderItem(4).setToolTip("Direction T.T. faces, in degrees")
        self.table.horizontalHeaderItem(7).setToolTip("Units per second to the next node")
        self.table.currentCellChanged.connect(self._row_changed)
        self.table.cellChanged.connect(self._cell_edited)
        self.table.cellDoubleClicked.connect(self._cell_opened)
        column.addWidget(self.table, 1)
        self.spread = QSpinBox(self)
        self.spread.setRange(0, 40)
        self.spread.setValue(3)
        self.spread.setSuffix(" nodes each side")
        self.spread.setSpecialValueText("Only the node")
        self.spread.setToolTip("How many neighbours follow when a node is moved, less with distance")
        hint = QLabel("Drag a node in the track view, or type here", self)
        hint.setStyleSheet(MUTED)
        row = QHBoxLayout()
        row.setSpacing(M)
        row.addWidget(QLabel("Move with", self))
        row.addWidget(self.spread)
        row.addWidget(hint)
        row.addStretch(1)
        column.addLayout(row)
        return panel

    def _row(self, *widgets: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(M)
        for widget in widgets:
            row.addWidget(widget)
        return row

    def _build_buttons(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(M)
        self.import_button = QPushButton("Import run…", self)
        self.import_button.setToolTip("Replace this run with an exported one, or with your own ghost from a Controller Pak file")
        self.export_button = QPushButton("Export run…", self)
        self.revert_button = QPushButton("Revert ghost", self)
        close = QPushButton("Close", self)
        for button, slot in ((self.import_button, self._import), (self.export_button, self._export),
                             (self.revert_button, self._revert), (close, self.close)):
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, run=slot: run())
        self.message = QLabel(self)
        self.message.setStyleSheet(MUTED)
        row.addWidget(self.import_button)
        row.addWidget(self.export_button)
        row.addWidget(self.revert_button)
        row.addWidget(self.message, 1)
        row.addWidget(close)
        return row

    # State

    @property
    def ghost(self) -> tt.Ghost:
        return self.draft or self.ghosts[self.index]

    def _ghost_of(self, level: int) -> int | None:
        vehicle = self.session.level_header(level).vehicle
        matches = [(g.vehicle != vehicle, i) for i, g in enumerate(self.ghosts) if g.level == level]
        return min(matches)[1] if matches else None

    def set_level(self, level: int) -> None:
        """The track view shows another level."""
        self.level = level
        found = self._ghost_of(level)
        if self.ghosts[self.index].level != level and found is not None:
            self.list.setCurrentItem(self.list.topLevelItem(found))
        self._update_view()

    def refresh(self) -> None:
        """Show the session's ghosts, after an edit, undo or redo."""
        self.draft = None
        ghosts = tt.session_ghosts(self.session)
        if len(ghosts) != self.list.topLevelItemCount():
            with QSignalBlocker(self.list):
                self.list.clear()
                self.list.addTopLevelItems([QTreeWidgetItem() for _ in ghosts])
        self.ghosts = ghosts
        for index, ghost in enumerate(ghosts):
            item = self.list.topLevelItem(index)
            edited = self.session.current_asset(tt.GHOSTS, index) != self.session.original_asset(tt.GHOSTS, index)
            texts = (level_label(ghost.level).partition(": ")[2] or level_label(ghost.level),
                     tt.VEHICLES[ghost.vehicle], format_time(ghost.time))
            for column, text in enumerate(texts):
                item.setText(column, text)
                font = item.font(column)
                font.setBold(edited)
                item.setFont(column, font)
            item.setToolTip(0, "Changed in this project" if edited else "")
        self._show_ghost()

    def _show_ghost(self) -> None:
        ghost = self.ghost
        self.track.setCurrentIndex(self.track.findData(ghost.level))
        self.vehicle.setCurrentIndex(ghost.vehicle)
        self.finish.setText(format_time(ghost.time))
        unlock = tt.unlock_time(self.session, ghost.level)
        self.unlock.setEnabled(unlock is not None)
        self.unlock.setText("" if unlock is None else format_time(unlock))
        warnings = tt.ghost_warnings(self.session, self.index, self.ghosts)
        self.warning.setText("\n".join(warnings))
        self.warning.setVisible(bool(warnings))
        self.revert_button.setEnabled(self.session.current_asset(tt.GHOSTS, self.index)
                                      != self.session.original_asset(tt.GHOSTS, self.index))
        with QSignalBlocker(self.slider):
            self.slider.setRange(0, max(ghost.end_frame - 1, 0))
        self._fill_table()
        self._update_view()

    def _fill_table(self) -> None:
        nodes = self.ghost.nodes
        with QSignalBlocker(self.table):
            row, column = self.table.currentRow(), max(self.table.currentColumn(), 0)
            self.table.setRowCount(len(nodes))
            self.table.setVerticalHeaderLabels([str(i) for i in range(len(nodes))])
            for index, node in enumerate(nodes):
                speed = math.dist(node[:3], nodes[index + 1][:3]) * 60 / tt.NODE_FRAMES if index + 1 < len(nodes) else 0
                values = (format_time(index * tt.NODE_FRAMES), node.x, node.y, node.z,
                          *(f"{getattr(node, name) * 360 / 0x10000:.1f}°" for name in ANGLES.values()), round(speed))
                for position, value in enumerate(values):
                    item = self.table.item(index, position)
                    if item is None:
                        item = QTableWidgetItem()
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                        if position in (0, 7):
                            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                        self.table.setItem(index, position, item)
                    if item.text() != str(value):
                        item.setText(str(value))
            if row >= len(nodes):
                self.table.setCurrentCell(len(nodes) - 1, column)

    def _update_view(self) -> None:
        """Give the track view the run, if it shows this track."""
        overlay, ghost, frame = self.viewport.ghost, self.ghost, self.slider.value()
        shown = self._open and ghost.level == self.level
        overlay.set_ghost(ghost if shown else None)
        overlay.selected = self.table.currentRow() if shown else -1
        overlay.pose = tt.pose(ghost, frame) if shown else None
        overlay.library, overlay.racer = (self.racer(ghost.vehicle) if shown else None) or (None, None)
        self.clock.setText(f"{format_time(frame)} of {format_time(ghost.time)}")
        self.viewport.update()

    def _commit(self, ghost: tt.Ghost, label: str) -> bool:
        """Store the ghost as one undo step. Refusals are shown and the fields return to the stored values."""
        try:
            changed = tt.set_ghost(self.session, self.index, ghost, label)
        except ValueError as error:
            self._refused(error)
            return False
        self.message.clear()
        self.refresh()
        if changed:
            self.data_changed.emit()
        return changed

    def _refused(self, error: Exception) -> None:
        self.refresh()
        self.message.setText(f"Not changed: {error}")
        self.message.setToolTip(str(error))

    # List and fields

    def _ghost_selected(self, item: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None = None) -> None:
        if item is None:
            return
        self.play.setChecked(False)
        self.index, self.draft = self.list.indexOfTopLevelItem(item), None
        self.message.clear()
        with QSignalBlocker(self.table):
            self.table.setCurrentCell(-1, -1)
            self.table.scrollToTop()
        with QSignalBlocker(self.slider):
            self.slider.setValue(0)
        self._show_ghost()
        if self.isVisible() and self.ghost.level != self.level:
            self.level_requested.emit(self.ghost.level)

    def _target_changed(self) -> None:
        ghost = self.ghost
        target = replace(ghost, level=int(self.track.currentData()), vehicle=self.vehicle.currentIndex())
        if target != ghost and self._commit(target, f"Move the T.T. ghost to {tt.ghost_label(target)}") and target.level != self.level:
            self.level_requested.emit(target.level)

    def _finish_edited(self) -> None:
        if self.finish.text() == format_time(self.ghost.time):
            return  # Hundredths do not hold every frame, so an untouched field is left alone.
        try:
            ghost = tt.retimed(self.ghost, parse_time(self.finish.text()), change_speed=self.match_speed.isChecked())
        except ValueError as error:
            self._refused(error)
            return
        self._commit(ghost, f"Change T.T.'s time to {format_time(ghost.time)}")

    def _unlock_edited(self) -> None:
        current = tt.unlock_time(self.session, self.ghost.level)
        if current is None or self.unlock.text() == format_time(current):
            return
        try:
            changed = tt.set_unlock_time(self.session, self.ghost.level, parse_time(self.unlock.text()))
        except ValueError as error:
            self._refused(error)
            return
        self.message.clear()
        self.refresh()
        if changed:
            self.data_changed.emit()

    # Nodes

    def _row_changed(self, row: int, _column: int, before: int, _before_column: int) -> None:
        if row != before:
            self._update_view()

    def _cell_opened(self, row: int, column: int) -> None:
        if column in (0, 7) and self.ghost.level == self.level:
            self.viewport.focus_point(self.ghost.nodes[row][:3])

    def _cell_edited(self, row: int, column: int) -> None:
        text, ghost = self.table.item(row, column).text().strip().rstrip("°"), self.ghost
        node = ghost.nodes[row]
        try:
            value = float(text)
            if not math.isfinite(value):
                raise ValueError
        except ValueError:
            self._refused(ValueError(f"{text!r} is not a number"))
            return
        try:
            if column in AXES:
                place = [float(v) for v in node[:3]]
                place["xyz".index(AXES[column])] = value
                ghost = tt.moved(ghost, row, (place[0], place[1], place[2]), self.spread.value())
            else:
                angle = tt.angle_units(value)
                nodes = list(ghost.nodes)
                nodes[row] = node._replace(**{ANGLES[column]: angle})
                ghost = replace(ghost, nodes=tuple(nodes))
        except ValueError as error:
            self._refused(error)
            return
        self._commit(ghost, f"Edit node {row} of the T.T. ghost")

    def _picked(self, index: int) -> None:
        if not self.isVisible():
            return
        if index < 0:
            self.table.setCurrentCell(-1, -1)
            self.table.clearSelection()
        else:
            self.table.setCurrentCell(index, 1)
            self.table.scrollToItem(self.table.item(index, 1))
        self._update_view()

    def _dragged(self, position: tuple[float, float, float]) -> None:
        row = self.table.currentRow()
        if not self.isVisible() or row < 0:
            return
        try:
            self.draft = tt.moved(self.ghosts[self.index], row, position, self.spread.value())
        except ValueError:
            return  # Past the edge of the world: keep the last place.
        self._update_view()

    def _drag_finished(self, cancelled: bool) -> None:
        draft, self.draft = self.draft, None
        if draft is None or cancelled:
            self._update_view()
        else:
            self._commit(draft, f"Move node {self.table.currentRow()} of the T.T. ghost")

    # Playback

    def _play_toggled(self, playing: bool) -> None:
        self.play.setText("Pause" if playing else "Play")
        if playing:
            if self.slider.value() >= self.slider.maximum():
                self.slider.setValue(0)
            self._started = time.perf_counter() - self.slider.value() / 60
            self.timer.start()
        else:
            self.timer.stop()

    def _tick(self) -> None:
        frame = int((time.perf_counter() - self._started) * 60)
        with QSignalBlocker(self.slider):
            self.slider.setValue(frame)
        self._update_view()
        if frame >= self.slider.maximum():
            self.play.setChecked(False)

    def _scrubbed(self, frame: int) -> None:
        self._started = time.perf_counter() - frame / 60
        self._update_view()

    # Files

    def _import(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Import run", str(self.last_folder), FILES)
        if name:
            self.last_folder = Path(name).parent
            self.import_file(Path(name))

    def import_file(self, path: Path) -> bool:
        target = self.ghosts[self.index]
        try:
            suffix = path.suffix.casefold()
            if suffix in (".json", ".csv"):
                read = tt.from_json if suffix == ".json" else tt.from_csv
                ghost = read(path.read_text(encoding="utf-8-sig"), target)
            else:
                chosen = self._choose_saved(tt.pak_ghosts(path.read_bytes()), target)
                if chosen is None:
                    return False
                ghost = replace(target, time=chosen.time, nodes=chosen.nodes)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Cannot import the run", str(error))
            return False
        return self._commit(ghost, "Import a T.T. ghost run")

    def _choose_saved(self, saved: tuple[tt.Ghost, ...], target: tt.Ghost) -> tt.Ghost | None:
        """Pick one of the player's own ghosts; this track and vehicle come first."""
        ordered = sorted(saved, key=lambda g: ((g.level, g.vehicle) != (target.level, target.vehicle), g.level != target.level))
        names = [f"{number + 1}. {tt.ghost_label(g)} · {CHARACTERS[g.character] if g.character < len(CHARACTERS) else 'T.T.'}"
                 f" · {format_time(g.time)}" for number, g in enumerate(ordered)]
        text, accepted = QInputDialog.getItem(self, "Choose a saved ghost", f"Run to use for {tt.ghost_label(target)}", names, 0, False)
        return ordered[names.index(text)] if accepted else None

    def _export(self) -> None:
        ghost = self.ghost
        name = "".join(c for c in tt.ghost_label(ghost).partition(": ")[2] if c.isalnum() or c == " ").replace("  ", " ")
        path, _ = QFileDialog.getSaveFileName(self, "Export run", str(self.last_folder / f"{name}.json"),
                                              "Ghost run (*.json);;Spreadsheet table (*.csv)")
        if not path:
            return
        self.last_folder = Path(path).parent
        try:
            Path(path).write_text(tt.to_csv(ghost) if path.casefold().endswith(".csv") else tt.to_json(ghost),
                                  encoding="utf-8", newline="\n")
        except OSError as error:
            QMessageBox.warning(self, "Cannot export the run", str(error))
            return
        self.message.setText(f"Exported {Path(path).name}")

    def _revert(self) -> None:
        if self.session.revert_section_entry(tt.GHOSTS, self.index):
            self.refresh()
            self.data_changed.emit()

    # Window

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._open = True
        self._update_view()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._open = False
        self.play.setChecked(False)
        self.draft = None
        self._update_view()
