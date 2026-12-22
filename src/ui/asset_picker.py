"""Choose a texture or sprite by picture instead of typing its ID."""
from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSplitter, QVBoxLayout,
                               QWidget)

from src.core import references
from src.core.references import SPRITE, TEXTURE_2D, TEXTURE_3D

if TYPE_CHECKING:
    from src.core.editing import EditSession

DATA = int(Qt.ItemDataRole.UserRole)
ICON = 64
NONE = ("none", -1)


class AssetArt:
    """Frames of textures and sprites as RGBA arrays, cached per session view (shared by pickers and previews)."""

    def __init__(self, session: EditSession) -> None:
        self.session = session
        self._frames: dict[tuple[str, int], list[np.ndarray]] = {}
        self._info: dict[tuple[str, int], tuple[int, int, int]] = {}
        self._revision = getattr(session, "image_revision", 0)

    def _check(self) -> None:
        """Forget cached pictures once the session's textures or sprites have changed."""
        revision = getattr(self.session, "image_revision", 0)
        if revision != self._revision:
            self._frames.clear()
            self._info.clear()
            self._revision = revision

    def count(self, kind: str) -> int:
        return self.session.asset_source.count(references.table_of(kind))

    def frames(self, kind: str, ident: int) -> list[np.ndarray]:
        self._check()
        key = kind, ident
        if key not in self._frames:
            from src.core.image_assets import sprite_canvas
            from src.core.textures import load_sprite, load_texture
            frames: list[np.ndarray] = []
            try:
                if kind == SPRITE:
                    for frame in range(max(1, load_sprite(self.session.asset_source, ident).frame_count)):
                        try:
                            frames.append(sprite_canvas(self.session.asset_source, ident, frame).pixels)
                        except Exception:  # A frame without tiles shows as empty.
                            frames.append(np.zeros((1, 1, 4), np.uint8))
                else:
                    texture = load_texture(self.session.asset_source, ident, asset_type=references.table_of(kind))
                    frames = [frame.pixels for frame in texture.frames]
            except Exception:  # Unreadable art just has no picture.
                frames = []
            self._frames[key] = frames
        return self._frames[key]

    def info(self, kind: str, ident: int) -> tuple[int, int, int]:
        """(width, height, frames) of an asset (0s when unreadable)."""
        self._check()
        key = kind, ident
        if key not in self._info:
            frames = self.frames(kind, ident)
            self._info[key] = (frames[0].shape[1], frames[0].shape[0], len(frames)) if frames else (0, 0, 0)
        return self._info[key]

    def image(self, kind: str, ident: int, frame: int = 0) -> QImage | None:
        frames = self.frames(kind, ident)
        if not frames:
            return None
        pixels = np.ascontiguousarray(frames[frame % len(frames)])
        return QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0],
                      QImage.Format.Format_RGBA8888).copy()


def checker_pixmap(image: QImage | None, size: QSize) -> QPixmap:
    result = QPixmap(size)
    result.fill(QColor("#2b3440"))
    painter = QPainter(result)
    for y in range(0, size.height(), 8):
        for x in range(0, size.width(), 8):
            if (x // 8 + y // 8) % 2:
                painter.fillRect(x, y, 8, 8, QColor("#3a4553"))
    if image is not None and not image.isNull():
        scaled = image.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
        painter.drawImage((size.width() - scaled.width()) // 2, (size.height() - scaled.height()) // 2, scaled)
    painter.end()
    return result


class AssetPicker(QDialog):
    """A grid of every texture or sprite in the allowed tables; double-click or Choose to pick one."""

    def __init__(self, session: EditSession, kinds: tuple[str, ...], current: tuple[str, int] | None = None, *,
                 minimum_frames: int = 1, allow_none: bool = False, title: str = "Choose artwork",
                 art: AssetArt | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("assetPicker")
        self.setWindowTitle(title)
        self.setMinimumSize(640, 420)
        self.resize(940, 620)
        self.session = session
        self.art = art or AssetArt(session)
        self.kinds = kinds
        self.minimum_frames = max(1, minimum_frames)
        self.result_value: tuple[str, int] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.table = QComboBox(self)
        self.table.setAccessibleName("Artwork table")
        for kind in kinds:
            self.table.addItem(references.KIND_NAMES[kind], kind)
        self.table.setVisible(len(kinds) > 1)
        self.table.currentIndexChanged.connect(lambda _: self._populate())
        row.addWidget(self.table)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Find by ID, e.g. 170")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        row.addWidget(self.search, 1)
        self.enough = QCheckBox(f"Only with at least {self.minimum_frames} frames", self)
        self.enough.setChecked(self.minimum_frames > 1)
        self.enough.setVisible(self.minimum_frames > 1)
        self.enough.toggled.connect(lambda _: self._filter())
        row.addWidget(self.enough)
        layout.addLayout(row)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        split.setChildrenCollapsible(False)
        self.grid = QListWidget(split)
        self.grid.setObjectName("assetPickerGrid")
        self.grid.setAccessibleName("Artwork")
        self.grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.grid.setIconSize(QSize(ICON, ICON))
        self.grid.setGridSize(QSize(ICON + 24, ICON + 26))
        self.grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.grid.setMovement(QListWidget.Movement.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.grid.currentItemChanged.connect(lambda *_: self._selected())
        self.grid.itemDoubleClicked.connect(lambda _: self._choose())
        self.grid.verticalScrollBar().valueChanged.connect(lambda _: self._icons.start())
        side = QWidget(split)
        detail = QVBoxLayout(side)
        detail.setContentsMargins(0, 0, 0, 0)
        detail.setSpacing(8)
        self.preview = QLabel(side)
        self.preview.setFixedSize(224, 224)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        detail.addWidget(self.preview)
        self.caption = QLabel(side)
        self.caption.setWordWrap(True)
        detail.addWidget(self.caption)
        detail.addStretch(1)
        split.addWidget(self.grid)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        split.setSizes([680, 240])
        layout.addWidget(split, 1)
        buttons = QDialogButtonBox(self)
        self.choose = buttons.addButton("&Choose", QDialogButtonBox.ButtonRole.AcceptRole)
        self.choose.setDefault(True)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        if allow_none:
            none = QPushButton("&No texture", self)
            none.clicked.connect(self._choose_none)
            buttons.addButton(none, QDialogButtonBox.ButtonRole.ResetRole)
        buttons.accepted.connect(self._choose)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._icons = QTimer(self)
        self._icons.setSingleShot(True)
        self._icons.setInterval(30)
        self._icons.timeout.connect(self._load_visible)
        self._frame = 0
        self._animate = QTimer(self)
        self._animate.setInterval(160)
        self._animate.timeout.connect(self._step_preview)
        if current is not None and current[0] in kinds:
            self.table.setCurrentIndex(kinds.index(current[0]))
        self._populate(current[1] if current is not None and current[0] in kinds else None)

    @property
    def kind(self) -> str:
        return self.table.currentData() or self.kinds[0]

    def _populate(self, select: int | None = None) -> None:
        self.grid.clear()
        blank = QIcon(checker_pixmap(None, QSize(ICON, ICON)))
        for ident in range(self.art.count(self.kind)):
            item = QListWidgetItem(blank, str(ident))
            item.setData(DATA, ident)
            item.setData(DATA + 1, False)
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.grid.addItem(item)
        if select is not None and 0 <= select < self.grid.count():
            self.grid.setCurrentRow(select)
            QTimer.singleShot(0, lambda: self.grid.scrollToItem(self.grid.currentItem(),
                                                                QAbstractItemView.ScrollHint.PositionAtCenter))
        self._filter()

    def _filter(self, *_: object) -> None:
        text = self.search.text().strip()
        enough = self.enough.isChecked() and self.minimum_frames > 1
        for row in range(self.grid.count()):
            item = self.grid.item(row)
            ident = item.data(DATA)
            hidden = bool(text) and text not in str(ident)
            if not hidden and enough:
                hidden = self.art.info(self.kind, ident)[2] < self.minimum_frames
            item.setHidden(hidden)
        current = self.grid.currentItem()
        if text and (current is None or current.isHidden()):  # Enter then takes the typed ID, or else the first one found.
            shown = [item for row in range(self.grid.count()) if not (item := self.grid.item(row)).isHidden()]
            if shown:
                self.grid.setCurrentItem(next((item for item in shown if item.text() == text), shown[0]))
        self._icons.start()

    def _load_visible(self) -> None:
        viewport = self.grid.viewport().rect()
        loaded = 0
        for row in range(self.grid.count()):
            item = self.grid.item(row)
            if item.isHidden() or item.data(DATA + 1) or not self.grid.visualItemRect(item).intersects(viewport):
                continue
            ident = item.data(DATA)
            item.setIcon(QIcon(checker_pixmap(self.art.image(self.kind, ident), QSize(ICON, ICON))))
            width, height, frames = self.art.info(self.kind, ident)
            item.setToolTip(f"{references.describe_asset(self.kind, ident)}\n{width}×{height}, {frames} frame(s)")
            item.setData(DATA + 1, True)
            loaded += 1
            if loaded >= 48:
                self._icons.start()  # Keep the window responsive; continue shortly.
                return

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._icons.start()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._icons.start()

    def _selected(self) -> None:
        item = self.grid.currentItem()
        self._frame = 0
        if item is None:
            self.preview.clear()
            self.caption.setText("")
            self._animate.stop()
            return
        ident = item.data(DATA)
        width, height, frames = self.art.info(self.kind, ident)
        note = f"\nNeeds at least {self.minimum_frames} frames here." if frames < self.minimum_frames else ""
        self.caption.setText(f"{references.describe_asset(self.kind, ident)}\n{width}×{height} px · {frames} frame(s){note}")
        self._step_preview()
        if frames > 1:
            self._animate.start()
        else:
            self._animate.stop()

    def _step_preview(self) -> None:
        item = self.grid.currentItem()
        if item is None:
            return
        self.preview.setPixmap(checker_pixmap(self.art.image(self.kind, item.data(DATA), self._frame), self.preview.size()))
        self._frame += 1

    def _choose(self) -> None:
        item = self.grid.currentItem()
        if item is None or item.isHidden():
            return
        self.result_value = self.kind, item.data(DATA)
        self.accept()

    def _choose_none(self) -> None:
        self.result_value = NONE
        self.accept()


def pick_asset(parent: QWidget | None, session: EditSession, kinds: tuple[str, ...], current: tuple[str, int] | None = None,
               **options) -> tuple[str, int] | None:
    """Open the picker; returns (kind, id), ("none", -1), or None when cancelled."""
    dialog = AssetPicker(session, kinds, current, parent=parent, **options)
    try:
        return dialog.result_value if dialog.exec() == QDialog.DialogCode.Accepted else None
    finally:
        dialog.deleteLater()
