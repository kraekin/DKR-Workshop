"""Track visibility: which segments the game draws from each camera segment.

A modal window with its own 3D preview. Edits are a draft until Apply, which
stores one undo step (EditSession.set_track_visibility).
"""
from __future__ import annotations

import logging

import numpy as np
from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPushButton, QSpinBox, QSplitter, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from src.core.editing import EditError, EditSession
from src.core.rom import AssetType
from src.core.textures import Texture
from src.core.track_segments import STOCK_MAX_VISIBLE_BATCHES
from src.core.track_visibility import BakeOptions, BakeResult, bake_track, camera_segment, drawn_batch_counts
from src.renderer.viewport import Viewport

LOGGER = logging.getLogger(__name__)
ROLE = Qt.ItemDataRole.UserRole


class BakeWorker(QThread):
    progress = Signal(int, int)

    def __init__(self, raw: bytes, refs: tuple, options: BakeOptions, parent: QWidget) -> None:
        super().__init__(parent)
        self.raw, self.refs, self.options = raw, refs, options
        self.result: BakeResult | None = None
        self.error = ''

    def run(self) -> None:
        try:
            self.result = bake_track(self.raw, self.refs, self.options, progress=self.progress.emit,
                                     cancelled=self.isInterruptionRequested)
        except InterruptedError:
            self.error = 'Bake cancelled.'
        except Exception as error:  # noqa: BLE001 - a worker must always report back
            LOGGER.exception('Visibility bake failed')
            self.error = f'{type(error).__name__}: {error}'


class VisibilityDialog(QDialog):
    def __init__(self, session: EditSession, model_id: int, textures: dict[int, Texture],
                 parent: QWidget | None = None, *, route: tuple[tuple[float, float, float], ...] = ()) -> None:
        super().__init__(parent)
        self.setObjectName('trackVisibilityDialog')
        self.setWindowTitle(f'Track visibility — model {model_id}')
        self.session, self.model_id, self.route = session, model_id, route
        self.model = session.track_model(model_id)
        self.saved = session.track_visibility(model_id)
        self.rows = self.saved.copy()
        self.counts = drawn_batch_counts(self.model)
        self.worker: BakeWorker | None = None
        self._loading = False
        self._following = False
        self._close_after_bake = False
        self.applied = False

        layout = QVBoxLayout(self)
        split = QSplitter(self)
        layout.addWidget(split, 1)
        split.addWidget(self._build_lists(split))
        self.viewport = Viewport(split)
        self.viewport.setMinimumSize(420, 300)
        self.viewport.set_model(self.model, textures)
        self.viewport.set_catalog_caption('Visibility preview', model_id)
        split.addWidget(self.viewport)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([380, 820])
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(self)
        self.apply_button = buttons.addButton('Apply', QDialogButtonBox.ButtonRole.AcceptRole)
        self.apply_button.setDefault(True)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.follow_timer = QTimer(self)
        self.follow_timer.setInterval(200)
        self.follow_timer.timeout.connect(self._follow)
        self.follow_timer.start()
        self.finished.connect(self._cleanup)
        self.resize(1240, 760)
        self._fill_cameras()
        self.cameras.setCurrentItem(self.cameras.topLevelItem(0))
        self._update_summary()

    # Layout --------------------------------------------------------------
    def _build_lists(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(QLabel('Camera in segment', panel))
        self.cameras = QTreeWidget(panel)
        self.cameras.setObjectName('visibilityCameras')
        self.cameras.setHeaderLabels(['Segment', 'Draws', 'Batches'])
        self.cameras.setRootIsDecorated(False)
        self.cameras.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.cameras.currentItemChanged.connect(self._camera_selected)
        self.cameras.currentItemChanged.connect(self._camera_picked)
        self.cameras.itemPressed.connect(self._camera_picked)
        column.addWidget(self.cameras, 1)
        self.follow = QCheckBox('Follow the preview camera', panel)
        self.follow.setToolTip('Selects the segment the game would treat as the camera’s segment while you fly '
                               'around the preview (RMB + WASD). Choosing a segment in the list turns this off.')
        self.follow.setChecked(True)
        column.addWidget(self.follow)
        self.drawn_label = QLabel(panel)
        column.addWidget(self.drawn_label)
        self.segments = QTreeWidget(panel)
        self.segments.setObjectName('visibilitySegments')
        self.segments.setHeaderLabels(['Segment', 'Batches'])
        self.segments.setRootIsDecorated(False)
        self.segments.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.segments.itemChanged.connect(self._segment_toggled)
        column.addWidget(self.segments, 1)
        row = QHBoxLayout()
        self.all_button = QPushButton('Draw all', panel)
        self.all_button.setToolTip('Draw every segment from this camera segment.')
        self.all_button.clicked.connect(lambda: self._set_row(True))
        self.none_button = QPushButton('Only itself', panel)
        self.none_button.clicked.connect(lambda: self._set_row(False))
        self.mirror = QCheckBox('Mirror', panel)
        self.mirror.setToolTip('Also change the reverse pair: segment B seen from A follows A seen from B.')
        row.addWidget(self.all_button)
        row.addWidget(self.none_button)
        row.addWidget(self.mirror)
        row.addStretch(1)
        column.addLayout(row)
        self.summary = QLabel(panel)
        self.summary.setWordWrap(True)
        column.addWidget(self.summary)
        bake_row = QHBoxLayout()
        self.bake_button = QPushButton('Bake', panel)
        self.bake_button.setToolTip('Work out every row by rendering the track from points above its floors.')
        self.bake_button.clicked.connect(self._bake)
        self.everything_button = QPushButton('Draw everything everywhere', panel)
        self.everything_button.clicked.connect(self._everything)
        self.revert_button = QPushButton('Revert to original', panel)
        self.revert_button.setToolTip('The model’s visibility in the base ROM, or all segments for an imported track.')
        self.revert_button.clicked.connect(self._revert)
        bake_row.addWidget(self.bake_button)
        bake_row.addWidget(self.everything_button)
        bake_row.addWidget(self.revert_button)
        bake_row.addStretch(1)
        column.addLayout(bake_row)
        self.settings_button = QToolButton(panel)
        self.settings_button.setText('Bake settings')
        self.settings_button.setCheckable(True)
        self.settings_button.setArrowType(Qt.ArrowType.RightArrow)
        self.settings_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        column.addWidget(self.settings_button)
        self.settings = QWidget(panel)
        form = QFormLayout(self.settings)
        form.setContentsMargins(0, 0, 0, 0)
        defaults = BakeOptions()
        self.low = self._spin(defaults.camera_heights[0], 5, 2000, 'Low camera height above the floor (units).')
        self.high = self._spin(defaults.camera_heights[1], 5, 2000, 'High camera height above the floor (units).')
        self.grid = self._spin(defaults.grid, 1, 12, 'Floor points per segment side.')
        self.distance = self._spin(int(defaults.draw_distance), 1000, 15000,
                                   'Segments farther than this are not counted. The game’s far plane is 15,000.')
        self.distance.setSingleStep(500)
        self.margin = QCheckBox('Also draw neighbours of visible segments', self.settings)
        self.margin.setChecked(defaults.margin)
        self.margin.setToolTip('Safer: hides fewer segments, so less pop-in where the camera moves fast.')
        self.near_route = QCheckBox('Only camera points near checkpoints and AI nodes', self.settings)
        self.near_route.setEnabled(bool(self.route))
        self.near_route.setToolTip('Faster and tighter, but off-route areas are drawn everywhere.')
        form.addRow('Low camera', self.low)
        form.addRow('High camera', self.high)
        form.addRow('Floor points', self.grid)
        form.addRow('Draw distance', self.distance)
        form.addRow(self.margin)
        form.addRow(self.near_route)
        self.settings.hide()
        self.settings_button.toggled.connect(self._settings_toggled)
        column.addWidget(self.settings)
        return panel

    def _spin(self, value: float, low: int, high: int, tip: str) -> QSpinBox:
        spin = QSpinBox(self)
        spin.setRange(low, high)
        spin.setValue(int(value))
        spin.setToolTip(tip)
        spin.setMaximumWidth(110)
        return spin

    def _settings_toggled(self, shown: bool) -> None:
        self.settings.setVisible(shown)
        self.settings_button.setArrowType(Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow)

    # Lists ---------------------------------------------------------------
    def _row_batches(self, camera: int) -> int:
        return int(self.counts[self.rows[camera]].sum())

    def _fill_cameras(self) -> None:
        self.cameras.blockSignals(True)
        current = self._camera()
        self.cameras.clear()
        n = len(self.model.segments)
        for i in range(n):
            item = QTreeWidgetItem([str(i), f'{int(self.rows[i].sum())}/{n}', str(self._row_batches(i))])
            item.setData(0, ROLE, i)
            self.cameras.addTopLevelItem(item)
        if current >= 0:
            self.cameras.setCurrentItem(self.cameras.topLevelItem(current))
        self.cameras.blockSignals(False)

    def _refresh_camera_rows(self) -> None:
        n = len(self.model.segments)
        for i in range(self.cameras.topLevelItemCount()):
            item = self.cameras.topLevelItem(i)
            item.setText(1, f'{int(self.rows[i].sum())}/{n}')
            item.setText(2, str(self._row_batches(i)))

    def _camera(self) -> int:
        item = self.cameras.currentItem()
        return int(item.data(0, ROLE)) if item is not None else -1

    def _camera_selected(self, *_: object) -> None:
        camera = self._camera()
        self._loading = True
        self.segments.clear()
        if camera >= 0:
            for j in range(len(self.model.segments)):
                item = QTreeWidgetItem([str(j), str(int(self.counts[j]))])
                item.setData(0, ROLE, j)
                flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable
                if j == camera:
                    flags &= ~Qt.ItemFlag.ItemIsEnabled  # A segment always draws itself.
                    item.setToolTip(0, 'The camera’s own segment is always drawn.')
                item.setFlags(flags)
                item.setCheckState(0, Qt.CheckState.Checked if self.rows[camera, j] else Qt.CheckState.Unchecked)
                self.segments.addTopLevelItem(item)
        self._loading = False
        self._update_preview()

    def _segment_toggled(self, item: QTreeWidgetItem, column: int) -> None:
        camera = self._camera()
        if self._loading or column != 0 or camera < 0:
            return
        j = int(item.data(0, ROLE))
        value = item.checkState(0) == Qt.CheckState.Checked
        self.rows[camera, j] = value
        if self.mirror.isChecked():
            self.rows[j, camera] = value
        self._changed()

    def _set_row(self, value: bool) -> None:
        camera = self._camera()
        if camera < 0:
            return
        self.rows[camera, :] = value
        if self.mirror.isChecked():
            self.rows[:, camera] = value
        np.fill_diagonal(self.rows, True)
        self._camera_selected()
        self._changed()

    def _changed(self) -> None:
        np.fill_diagonal(self.rows, True)
        self._refresh_camera_rows()
        self._update_preview()
        self._update_summary()

    def _update_preview(self) -> None:
        camera = self._camera()
        self.viewport.hidden_segments = frozenset(np.flatnonzero(~self.rows[camera]).tolist()) if camera >= 0 else frozenset()
        self.viewport.update()
        if camera >= 0:
            self.drawn_label.setText(f'Drawn from segment {camera}: {int(self.rows[camera].sum())} segments, '
                                     f'{self._row_batches(camera)} batches')

    def _update_summary(self) -> None:
        per_row = self.rows.astype(np.int64) @ self.counts
        busiest = int(per_row.max()) if len(per_row) else 0
        text = (f'On average {self.rows.mean():.0%} of segments are drawn. Busiest camera segment: {busiest} batches '
                f'(stock tracks draw at most {STOCK_MAX_VISIBLE_BATCHES}).')
        if busiest > STOCK_MAX_VISIBLE_BATCHES:
            text += ' Above the stock maximum, the game may run out of draw commands.'
        self.summary.setText(text)
        self.apply_button.setEnabled(not np.array_equal(self.rows, self.saved) and self.worker is None)

    def _follow(self) -> None:
        if not self.follow.isChecked() or self.worker is not None or not self.isVisible():
            return
        segment = camera_segment(self.model, np.asarray(self.viewport.camera.position, np.float64))
        if segment >= 0 and segment != self._camera():
            self._following = True
            self.cameras.setCurrentItem(self.cameras.topLevelItem(segment))
            self._following = False

    def _camera_picked(self, *_: object) -> None:
        """A row the user chose stays: following would jump back to the camera's segment."""
        if self.isVisible() and not self._following:
            self.follow.setChecked(False)

    # Actions -------------------------------------------------------------
    def _everything(self) -> None:
        self.rows[:] = True
        self._camera_selected()
        self._changed()

    def _revert(self) -> None:
        from src.core.track_visibility import read_visibility
        imported = self.model_id in self.session._track_imports
        original = (np.ones_like(self.rows) if imported else
                    read_visibility(self.session.original_asset(AssetType.LEVEL_MODELS, self.model_id)))
        self.rows[:] = original
        self._camera_selected()
        self._changed()

    def _options(self) -> BakeOptions:
        return BakeOptions(camera_heights=(float(self.low.value()), float(self.high.value())), grid=self.grid.value(),
                           margin=self.margin.isChecked(), draw_distance=float(self.distance.value()),
                           route=self.route if self.near_route.isChecked() else ())

    def _bake(self) -> None:
        raw = self.session.current_asset(AssetType.LEVEL_MODELS, self.model_id)
        self.worker = BakeWorker(raw, self.session.material_references, self._options(), self)
        self.worker.progress.connect(self._bake_progress)
        self.worker.finished.connect(self._baked)
        self._set_busy(True)
        self.message.setText('Baking visibility… Cancel stops the bake.')
        self.worker.start()

    def _bake_progress(self, done: int, total: int) -> None:
        self.message.setText(f'Baking visibility: camera position {done:,} of {total:,}… Cancel stops the bake.')

    def _baked(self) -> None:
        worker, self.worker = self.worker, None
        self._set_busy(False)
        if self._close_after_bake:
            super().reject()
            return
        if worker is None:
            return
        if worker.result is None:
            self.message.setText(worker.error or 'The bake did not finish.')
        else:
            self.rows[:] = worker.result.rows
            self._camera_selected()
            self._changed()
            missing = len(worker.result.unsampled)
            self.message.setText('Bake finished. Review the rows, then Apply.' + (
                f' {missing} segment(s) had no camera positions and draw everything.' if missing else ''))
        worker.deleteLater()
        self._update_summary()

    def _set_busy(self, busy: bool) -> None:
        for widget in (self.cameras, self.segments, self.all_button, self.none_button, self.bake_button,
                       self.everything_button, self.revert_button, self.settings):
            widget.setEnabled(not busy)
        self.apply_button.setEnabled(not busy and not np.array_equal(self.rows, self.saved))

    def _apply(self) -> None:
        try:
            self.session.set_track_visibility(self.model_id, self.rows, 'Edit track visibility')
        except (EditError, ValueError) as error:
            QMessageBox.warning(self, 'Cannot apply visibility', str(error))
            return
        self.applied = True
        self.accept()

    def reject(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self._close_after_bake = True
            self.worker.requestInterruption()
            self.message.setText('Stopping the bake…')
            return
        if not np.array_equal(self.rows, self.saved) and QMessageBox.question(
                self, 'Discard visibility changes?', 'Close without applying your visibility changes?',
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Discard:
            return
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def _cleanup(self, _: int) -> None:
        self.follow_timer.stop()
        self.viewport._timer.stop()
        self.viewport._release_input()
        self.viewport.cleanup()
