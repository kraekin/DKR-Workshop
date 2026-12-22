"""Edit a texture's size, format, alpha, frames and timing, build sprites, edit sprite frame tables."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import struct

import numpy as np
from PIL import UnidentifiedImageError
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from src.core import texture_editing as T
from src.core.editing import EditError, EditSession
from src.core.image_assets import png_flip_default, png_rows
from src.core.rom import AssetType
from src.core.textures import BITS, WRAP_SIZES, Pixels, SpriteAsset, TextureFormat, load_sprite, load_texture, open_image, rgba_pixels

MAX_PNG_SIDE = 4096
PREVIEW = 260


def qimage(pixels: Pixels) -> QImage:
    p = np.ascontiguousarray(pixels, dtype=np.uint8)
    return QImage(p.data, p.shape[1], p.shape[0], p.strides[0], QImage.Format.Format_RGBA8888).copy()


def checker(size: QSize, image: QImage | None = None, *, smooth: bool = False) -> QPixmap:
    """An image centred on a transparency checkerboard."""
    result = QPixmap(size)
    result.fill(QColor("#2b3440"))
    painter = QPainter(result)
    for y in range(0, size.height(), 8):
        for x in range(0, size.width(), 8):
            if (x // 8 + y // 8) % 2:
                painter.fillRect(x, y, 8, 8, QColor("#3a4553"))
    if image is not None and not image.isNull():
        mode = Qt.TransformationMode.SmoothTransformation if smooth else Qt.TransformationMode.FastTransformation
        scaled = image.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, mode)
        painter.drawImage((size.width() - scaled.width()) // 2, (size.height() - scaled.height()) // 2, scaled)
    painter.end()
    return result


def read_png(path: Path) -> Pixels:
    """An RGBA image from a PNG (any size up to 4096 px)."""
    with open_image(path) as image:
        if image.width > MAX_PNG_SIDE or image.height > MAX_PNG_SIDE:
            raise EditError(f"{path.name} is larger than {MAX_PNG_SIDE}×{MAX_PNG_SIDE}")
        if getattr(image, "n_frames", 1) != 1:
            raise EditError(f"{path.name} has several frames; add them as separate PNGs or a sheet")
        return rgba_pixels(image)


def read_pngs(paths: list[str]) -> tuple[list[Pixels], list[str]]:
    """The readable pictures, by name, and a line about each other one."""
    frames: list[Pixels] = []
    unread: list[str] = []
    for path in sorted(paths):
        try:
            frames.append(read_png(Path(path)))
        except (OSError, ValueError) as error:
            reason = "it is not a readable picture" if isinstance(error, UnidentifiedImageError) else str(error)
            unread.append(f"Could not read {Path(path).name}: {reason}")
    return frames, unread


def show_unread(label: QLabel, unread: list[str]) -> None:
    """Adds the lines to what the window says now; its next message replaces them."""
    if unread:
        more = [f"and {len(unread) - 4} more"] if len(unread) > 5 else []
        label.setStyleSheet("color: #f2b8b5;")
        label.setText("\n".join([*(unread[:4] if more else unread), *more, label.text()]).strip())


def ask_sheet(parent: QWidget, pixels: Pixels) -> tuple[Pixels, ...] | None:
    """Ask how an animation sheet splits into frames."""
    columns, ok = QInputDialog.getInt(parent, "Animation sheet", f"Frames across ({pixels.shape[1]} px wide)", 4, 1, 255)
    if not ok:
        return None
    rows, ok = QInputDialog.getInt(parent, "Animation sheet", f"Frames down ({pixels.shape[0]} px tall)", 1, 1, 255)
    if not ok:
        return None
    return T.sprite_frames_from_sheet(pixels, columns, rows)


def fit_size(width: int, height: int, format: TextureFormat) -> tuple[int, int]:
    """The largest texture size with this aspect that the game can load in one frame."""
    step = T.tile_step(format)
    scale = 1.0
    while True:
        w = max(step, min(255 // step * step, int(round(width * scale / step)) * step or step))
        h = max(1, min(255, int(round(height * scale))))
        if w * h * BITS[format] // 8 <= T.TMEM_BYTES:
            return w, h
        scale *= 0.9


class FrameStrip(QListWidget):
    """Frames as a vertical list of thumbnails."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setIconSize(QSize(56, 56))
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setMinimumWidth(150)

    def show_frames(self, frames: list[Pixels], flip: bool = False) -> None:
        current = self.currentRow()
        self.clear()
        for n, pixels in enumerate(frames):
            item = QListWidgetItem(QIcon(checker(QSize(56, 56), qimage(png_rows(pixels, flip_y=flip)))),
                                   f"Frame {n}  ·  {pixels.shape[1]}×{pixels.shape[0]}")
            self.addItem(item)
        if self.count():
            self.setCurrentRow(min(max(current, 0), self.count() - 1))


def frame_buttons(parent: QWidget, layout: QVBoxLayout, actions: list[tuple[str, object]]) -> dict[str, QPushButton]:
    grid = QGridLayout()
    grid.setSpacing(6)
    buttons: dict[str, QPushButton] = {}
    for n, (text, slot) in enumerate(actions):
        button = QPushButton(text, parent)
        button.setAutoDefault(False)
        button.clicked.connect(slot)
        grid.addWidget(button, n // 2, n % 2)
        buttons[text] = button
    layout.addLayout(grid)
    return buttons


class TextureEditorDialog(QDialog):
    """Rebuild a texture (or make a new 2D one): size, format, alpha, clamping, frames and timing."""

    def __init__(self, session: EditSession, section: AssetType, index: int | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session, self.section, self.index = session, section, index
        self.palettes = session.rom.section(AssetType.EMPTY_14)
        self.result_index: int | None = None
        self.original: T.TextureLayout | None = None
        self.model_users: tuple[str, ...] = ()
        self.sources: list[Pixels] = []
        self.built: bytes | None = None
        self.preview_frames: tuple[Pixels, ...] = ()
        self._tick = 0
        if index is not None:
            raw = session.current_asset(section, index)
            self.original = T.layout_of(session.original_asset(section, index)) if index < session.rom.count(section) else None
            self.base_layout = T.layout_of(raw)
            self.sources = list(T.decoded_frames(raw, self.palettes))
            self.model_users = session.texture_model_users(section, index)
            self.flip = png_flip_default(session.asset_source, section, index)
            title = f"Edit {'3D' if section == AssetType.TEXTURES_3D else '2D'} texture {index}"
        else:
            self.base_layout = T.TextureLayout(32, 32, TextureFormat.RGBA16, flags=T.CLAMP_X | T.CLAMP_Y, render_mode=1)
            self.flip = False
            title = "New 2D texture"
        self.setWindowTitle(title)
        self.setObjectName("textureEditor")
        self.resize(940, 640)
        self._build()
        self._load_controls()
        self.timer = QTimer(self)
        self.timer.setInterval(1000 // 30)
        self.timer.timeout.connect(self._animate)
        self.timer.start()
        self._rebuild()

    # Layout ---------------------------------------------------------------------------------

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)
        split = QSplitter(self)
        split.setChildrenCollapsible(False)
        left = QWidget(split)
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        column.addWidget(QLabel("Frames", left))
        self.frames = FrameStrip(left)
        self.frames.setAccessibleName("Texture frames")
        self.frames.currentRowChanged.connect(lambda _: self._draw())
        column.addWidget(self.frames, 1)
        self.frame_buttons = frame_buttons(left, column, [
            ("Add PNG frames…", self._add_pngs), ("Add sheet…", self._add_sheet),
            ("Replace frame…", self._replace_frame), ("Remove", self._remove),
            ("Move up", lambda: self._move(-1)), ("Move down", lambda: self._move(1))])
        right = QWidget(split)
        panel = QVBoxLayout(right)
        panel.setContentsMargins(0, 0, 0, 0)
        panel.setSpacing(12)
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        size_row = QHBoxLayout()
        self.width_box, self.height_box = QSpinBox(right), QSpinBox(right)
        self.width_box.setRange(1, 255)
        self.height_box.setRange(1, 255)
        self.width_box.setAccessibleName("Texture width")
        self.height_box.setAccessibleName("Texture height")
        self.fit = QPushButton("Fit first frame", right)
        self.fit.setAutoDefault(False)
        self.fit.setToolTip("Largest size with the first frame's shape that fits the N64 texture memory")
        self.fit.clicked.connect(self._fit)
        size_row.addWidget(self.width_box)
        size_row.addWidget(QLabel("×", right))
        size_row.addWidget(self.height_box)
        size_row.addWidget(self.fit)
        size_row.addStretch(1)
        form.addRow("Size", size_row)
        self.format_box = QComboBox(right)
        self.format_box.setAccessibleName("Texture format")
        formats = list(T.EDIT_FORMATS) + ([TextureFormat.CI4] if self.base_layout.format == TextureFormat.CI4 else [])
        for fmt in formats:
            self.format_box.addItem(f"{fmt.name}  —  {T.FORMAT_NOTES[fmt]}", int(fmt))
        form.addRow("Format", self.format_box)
        self.alpha_box = QComboBox(right)
        self.alpha_box.addItems(T.ALPHA_MODES)
        self.alpha_box.setAccessibleName("Alpha mode")
        self.alpha_box.setToolTip("Opaque ignores alpha. Cutout keeps fully transparent pixels see-through. "
                                  "Blend draws partial transparency.")
        form.addRow("Transparency", self.alpha_box)
        clamp_row = QHBoxLayout()
        self.clamp_u = QCheckBox("Horizontally", right)
        self.clamp_v = QCheckBox("Vertically", right)
        clamp_row.addWidget(self.clamp_u)
        clamp_row.addWidget(self.clamp_v)
        clamp_row.addStretch(1)
        form.addRow("Clamp edges", clamp_row)
        self.smooth_edges = QCheckBox("Anti-aliased edges", right)
        form.addRow("", self.smooth_edges)
        self.resample = QComboBox(right)
        self.resample.addItems(["Smooth", "Pixel art (nearest)"])
        self.resample.setToolTip("How images are scaled when their size differs from the texture size")
        form.addRow("Scaling", self.resample)
        speed_row = QHBoxLayout()
        self.advance = QSpinBox(right)
        self.advance.setRange(0, 0xFFFF)
        self.advance.setAccessibleName("Frame advance")
        self.advance.setToolTip("Animation speed in 1/256 frame per 60 Hz tick (256 = one frame per tick). "
                                "Whether it plays depends on where the game uses the texture.")
        self.speed = QLabel("", right)
        self.speed.setStyleSheet("color: #94a3b8;")
        speed_row.addWidget(self.advance)
        speed_row.addWidget(self.speed, 1)
        form.addRow("Frame advance", speed_row)
        panel.addLayout(form)
        self.preview = QLabel(right)
        self.preview.setMinimumSize(PREVIEW, PREVIEW)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setAccessibleName("N64 result preview")
        panel.addWidget(self.preview, 1)
        preview_row = QHBoxLayout()
        self.play = QCheckBox("Play animation", right)
        self.play.setChecked(True)
        preview_row.addWidget(self.play)
        preview_row.addStretch(1)
        panel.addLayout(preview_row)
        self.info = QLabel("", right)
        self.info.setWordWrap(True)
        panel.addWidget(self.info)
        self.problems = QLabel("", right)
        self.problems.setWordWrap(True)
        panel.addWidget(self.problems)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([260, 680])
        root.addWidget(split, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, self)
        self.apply = buttons.addButton("Apply" if self.index is not None else "Add texture", QDialogButtonBox.ButtonRole.AcceptRole)
        self.apply.setDefault(True)
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        for widget in (self.width_box, self.height_box, self.advance):
            widget.valueChanged.connect(self._rebuild)
        for widget in (self.format_box, self.alpha_box, self.resample):
            widget.currentIndexChanged.connect(self._rebuild)
        for widget in (self.clamp_u, self.clamp_v, self.smooth_edges):
            widget.toggled.connect(self._rebuild)
        # A side that cannot repeat shows a tick the user did not set; this is what they want when it can.
        self.clamp_u.toggled.connect(lambda on: self._clamp.__setitem__(0, on))
        self.clamp_v.toggled.connect(lambda on: self._clamp.__setitem__(1, on))

    def _load_controls(self) -> None:
        for widget in (self.width_box, self.height_box, self.advance, self.format_box, self.alpha_box,
                       self.clamp_u, self.clamp_v, self.smooth_edges):
            widget.blockSignals(True)
        layout = self.base_layout
        self.width_box.setValue(layout.width)
        self.height_box.setValue(layout.height)
        self.format_box.setCurrentIndex(max(0, self.format_box.findData(int(layout.format))))
        self.alpha_box.setCurrentText(layout.alpha)
        self._clamp = [layout.clamp_u, layout.clamp_v]
        self.clamp_u.setChecked(layout.clamp_u)
        self.clamp_v.setChecked(layout.clamp_v)
        self.smooth_edges.setChecked(bool(layout.flags & T.ANTI_ALIAS))
        self.advance.setValue(layout.advance)
        for widget in (self.width_box, self.height_box, self.advance, self.format_box, self.alpha_box,
                       self.clamp_u, self.clamp_v, self.smooth_edges):
            widget.blockSignals(False)
        locked = bool(self.model_users)
        self.width_box.setEnabled(not locked)
        self.height_box.setEnabled(not locked)
        self.fit.setEnabled(not locked)
        if locked:
            self.width_box.setToolTip("Models use this texture and store UVs in texels, so its size stays")

    # Frames ---------------------------------------------------------------------------------

    def _ask_pngs(self) -> list[Pixels]:
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose PNG frames", "", "PNG images (*.png)")
        frames, self._unread = read_pngs(paths)
        return [png_rows(pixels, flip_y=self.flip) for pixels in frames]

    def add_frames(self, frames: list[Pixels]) -> None:
        """Append frames (stored-row RGBA); a new texture takes the first frame's size."""
        if not frames:
            return
        first = not self.sources
        self.sources.extend(frames)
        if first and self.index is None:
            w, h = fit_size(frames[0].shape[1], frames[0].shape[0], self._format())
            transparent = np.any(frames[0][:, :, 3] < 255)
            partial = np.any((frames[0][:, :, 3] > 0) & (frames[0][:, :, 3] < 255))
            self.width_box.blockSignals(True)
            self.height_box.blockSignals(True)
            self.width_box.setValue(w)
            self.height_box.setValue(h)
            self.width_box.blockSignals(False)
            self.height_box.blockSignals(False)
            self.alpha_box.setCurrentText("Blend" if partial else "Cutout" if transparent else "Opaque")
        self._rebuild()
        self.frames.setCurrentRow(len(self.sources) - 1)

    def _add_pngs(self) -> None:
        self.add_frames(self._ask_pngs())
        show_unread(self.problems, self._unread)

    def _add_sheet(self) -> None:
        frames = self._ask_pngs()[:1]
        if frames:
            try:
                split = ask_sheet(self, png_rows(frames[0], flip_y=self.flip))
            except ValueError as error:
                self.problems.setText(str(error))
                return
            if split:
                self.add_frames([png_rows(f, flip_y=self.flip) for f in split])
        show_unread(self.problems, self._unread)

    def _replace_frame(self) -> None:
        row = self.frames.currentRow()
        frames = self._ask_pngs()[:1]
        if frames and 0 <= row < len(self.sources):
            self.sources[row] = frames[0]
            self._rebuild()
        show_unread(self.problems, self._unread)

    def _remove(self) -> None:
        rows = sorted({i.row() for i in self.frames.selectedIndexes()}, reverse=True)
        if len(rows) >= len(self.sources):
            self.problems.setText("A texture keeps at least one frame")
            return
        for row in rows:
            del self.sources[row]
        self._rebuild()

    def _move(self, step: int) -> None:
        row = self.frames.currentRow()
        target = row + step
        if 0 <= row < len(self.sources) and 0 <= target < len(self.sources):
            self.sources[row], self.sources[target] = self.sources[target], self.sources[row]
            self._rebuild()
            self.frames.setCurrentRow(target)

    def _fit(self) -> None:
        if self.sources:
            w, h = fit_size(self.sources[0].shape[1], self.sources[0].shape[0], self._format())
            self.width_box.setValue(w)
            self.height_box.setValue(h)

    # Building -------------------------------------------------------------------------------

    def _format(self) -> TextureFormat:
        return TextureFormat(self.format_box.currentData())

    def current_layout(self) -> T.TextureLayout:
        fmt = self._format()
        flags = self.base_layout.flags & ~(T.CLAMP_X | T.CLAMP_Y | T.ANTI_ALIAS)
        flags |= (T.CLAMP_X if self.clamp_u.isChecked() else 0) | (T.CLAMP_Y if self.clamp_v.isChecked() else 0)
        flags |= T.ANTI_ALIAS if self.smooth_edges.isChecked() else 0
        layout = replace(self.base_layout, width=self.width_box.value(), height=self.height_box.value(), format=fmt,
                         frames=max(1, len(self.sources)), advance=self.advance.value(), flags=flags)
        if fmt in (TextureFormat.IA16, TextureFormat.IA8, TextureFormat.IA4):
            return layout
        return T.with_alpha(layout, self.alpha_box.currentText(), sprite_style=self.section == AssetType.TEXTURES_2D)

    def _rebuild(self, *_: object) -> None:
        fmt = self._format()
        self.alpha_box.setEnabled(fmt not in (TextureFormat.IA16, TextureFormat.IA8, TextureFormat.IA4))
        if not self.alpha_box.isEnabled():
            self.alpha_box.setToolTip("IA formats are always drawn blended")
        self.width_box.setSingleStep(T.tile_step(fmt))
        # material_init clamps any side that is not a power of two up to 64, whatever the flags say.
        for box, side, wanted in ((self.clamp_u, self.width_box.value(), self._clamp[0]),
                                  (self.clamp_v, self.height_box.value(), self._clamp[1])):
            forced = side not in WRAP_SIZES
            box.setEnabled(not forced)
            box.setToolTip("Only sides of 1, 2, 4, 8, 16, 32 or 64 pixels can repeat; this side always clamps"
                           if forced else "Stop the texture repeating along this side")
            box.blockSignals(True)
            box.setChecked(forced or wanted)
            box.blockSignals(False)
        self.frames.show_frames(self.sources, self.flip)
        layout = self.current_layout()
        rate = layout.advance * 60 / 256
        self.speed.setText("paused" if not layout.advance else f"≈ {rate:.1f} frames per second")
        self.built, self.preview_frames = None, ()
        if not self.sources:
            self.info.setText("Add one or more PNG frames to start.")
            self.problems.setText("")
            self.apply.setEnabled(False)
            self._draw()
            return
        problems = T.layout_problems(layout, original=self.original, model_users=self.model_users, size_users=self.session.texture_model_users(
            self.section, self.index, size=(layout.width, layout.height)) if self.model_users else ())
        smooth = self.resample.currentIndex() == 0
        if not problems:
            try:
                frames = [T.fit_image(p, layout.width, layout.height, smooth=smooth) for p in self.sources]
                self.built = T.build_texture(layout, frames, palettes=self.palettes)
                self.preview_frames = T.quantized(self.built, self.palettes)
            except ValueError as error:
                problems = [str(error)]
        limit = max(T.TMEM_BYTES, self.original.frame_bytes if self.original else 0)
        self.info.setText(f"{layout.frame_bytes:,} B of {limit:,} B texture memory per frame  ·  "
                          f"{layout.frames} frame(s)  ·  {layout.alpha.lower()}  ·  "
                          f"{layout.runtime_bytes:,} B of game memory while in use")
        self.problems.setStyleSheet("color: #f2b8b5;" if problems else "color: #94a3b8;")
        late = self.section == AssetType.TEXTURES_3D and layout.frames > T.SURFACE_FRAMES
        if late and not problems:
            self.problems.setStyleSheet("color: #fbbf24;")
        self.problems.setText("\n".join(problems) if problems else
                              f"Tracks and models only ever show the first {T.SURFACE_FRAMES} frames of an animation." if late else
                              ("Used by " + ", ".join(self.model_users[:3]) + (" …" if len(self.model_users) > 3 else "")
                               + ": size and opaque/translucent class stay." if self.model_users else "Ready."))
        self.apply.setEnabled(self.built is not None)
        self._draw()

    def _animate(self) -> None:
        if self.play.isChecked() and len(self.preview_frames) > 1 and self.advance.value():
            self._tick += 2  # 30 fps preview of the game's 60 Hz counter
            self._draw()

    def _draw(self) -> None:
        frames = self.preview_frames
        if frames:
            if self.play.isChecked() and len(frames) > 1 and self.advance.value():
                index = (self._tick * self.advance.value() // 256) % len(frames)
            else:
                index = max(0, min(self.frames.currentRow(), len(frames) - 1))
            pixels = png_rows(frames[index], flip_y=self.flip)
        elif self.sources:
            row = max(0, min(self.frames.currentRow(), len(self.sources) - 1))
            pixels = png_rows(self.sources[row], flip_y=self.flip)
        else:
            pixels = None
        size = QSize(max(64, self.preview.width() - 8), max(64, self.preview.height() - 8))
        self.preview.setPixmap(checker(size, qimage(pixels) if pixels is not None else None))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if hasattr(self, "preview"):
            self._draw()

    def _apply(self) -> None:
        if self.built is None:
            return
        try:
            if self.index is None:
                self.result_index = self.session.add_texture(self.built)
            else:
                self.session.rebuild_texture(self.section, self.index, self.built)
                self.result_index = self.index
        except (EditError, ValueError) as error:
            self.problems.setStyleSheet("color: #f2b8b5;")
            self.problems.setText(str(error))
            return
        self.accept()


# Sprites ------------------------------------------------------------------------------------

def sprite_frames(session: EditSession, index: int) -> tuple[list[Pixels], tuple[int, int]]:
    """Every frame of a sprite drawn in one shared canvas; returns frames and the anchor in canvas pixels."""
    source = session.asset_source
    sprite = load_sprite(source, index)
    placed: list[list[tuple[int, int, Pixels]]] = []
    for frame in range(sprite.frame_count):
        tiles = []
        for tile in sprite.texture_ids(frame):
            texture = load_texture(source, tile, asset_type=AssetType.TEXTURES_2D).frames[0]
            x, y = struct.unpack_from(">bb", texture.header.raw, 3)
            tiles.append((x, y, texture.pixels))
        placed.append(tiles)
    every = [t for tiles in placed for t in tiles]
    left = min((x for x, _, _ in every), default=0)
    top = min((y for _, y, _ in every), default=0)
    right = max((x + p.shape[1] for x, _, p in every), default=1)
    bottom = max((y + p.shape[0] for _, y, p in every), default=1)
    frames = []
    for tiles in placed:
        canvas = np.zeros((bottom - top, right - left, 4), np.uint8)
        for x, y, p in tiles:
            region = canvas[y - top:y - top + p.shape[0], x - left:x - left + p.shape[1]]
            alpha = p[:, :, 3:4].astype(np.float32) / 255
            region[:] = np.rint(p * alpha + region * (1 - alpha)).astype(np.uint8)
            region[:, :, 3] = np.maximum(region[:, :, 3], p[:, :, 3])
        frames.append(canvas)
    return frames, (sprite.anchor[0] - left, sprite.anchor[1] - top)


class SpriteEditorDialog(QDialog):
    """Replace a sprite's artwork (any size and frame count) or make a new sprite."""

    FORMATS = (TextureFormat.RGBA16, TextureFormat.RGBA32, TextureFormat.IA8, TextureFormat.IA16)

    def __init__(self, session: EditSession, index: int | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session, self.index = session, index
        self.result_index: int | None = None
        self.sources: list[Pixels] = []
        self.build: T.SpriteBuild | None = None
        self._tick = 0
        anchor = (0, 0)
        if index is not None:
            self.sources, anchor = sprite_frames(session, index)
        self.setWindowTitle(f"Replace sprite {index} artwork" if index is not None else "New sprite")
        self.setObjectName("spriteEditor")
        self.resize(900, 620)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)
        split = QSplitter(self)
        split.setChildrenCollapsible(False)
        left = QWidget(split)
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        column.addWidget(QLabel("Frames", left))
        self.frames = FrameStrip(left)
        self.frames.currentRowChanged.connect(lambda _: self._draw())
        column.addWidget(self.frames, 1)
        frame_buttons(left, column, [
            ("Add PNG frames…", self._add_pngs), ("Add sheet…", self._add_sheet),
            ("Replace frame…", self._replace_frame), ("Remove", self._remove),
            ("Move up", lambda: self._move(-1)), ("Move down", lambda: self._move(1))])
        right = QWidget(split)
        panel = QVBoxLayout(right)
        panel.setContentsMargins(0, 0, 0, 0)
        panel.setSpacing(12)
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        anchor_row = QHBoxLayout()
        self.anchor_x, self.anchor_y = QSpinBox(right), QSpinBox(right)
        for spin, name in ((self.anchor_x, "Anchor X"), (self.anchor_y, "Anchor Y")):
            spin.setRange(-512, 512)
            spin.setAccessibleName(name)
            anchor_row.addWidget(spin)
        self.anchor_x.setValue(anchor[0])
        self.anchor_y.setValue(anchor[1])
        for text, where in (("Centre", "centre"), ("Bottom centre", "bottom")):
            button = QPushButton(text, right)
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, w=where: self._place_anchor(w))
            anchor_row.addWidget(button)
        anchor_row.addStretch(1)
        form.addRow("Anchor (pixels)", anchor_row)
        self.format_box = QComboBox(right)
        now = self._tile_layout()
        kept = (now.format,) if now is not None and now.format in T.EDIT_FORMATS and now.format not in self.FORMATS else ()
        for fmt in (*self.FORMATS, *kept):
            self.format_box.addItem(f"{fmt.name}  —  {T.FORMAT_NOTES[fmt]}", int(fmt))
        form.addRow("Tile format", self.format_box)
        self.alpha_box = QComboBox(right)
        self.alpha_box.addItems(["Cutout", "Blend"])
        form.addRow("Transparency", self.alpha_box)
        self.smooth_edges = QCheckBox("Anti-aliased edges", right)
        form.addRow("", self.smooth_edges)
        if now is not None:  # Start from how the sprite is drawn now.
            self.format_box.setCurrentIndex(max(0, self.format_box.findData(int(now.format))))
            self.alpha_box.setCurrentText("Cutout" if now.alpha == "Cutout" else "Blend")
            self.smooth_edges.setChecked(bool(now.flags & T.ANTI_ALIAS))
        panel.addLayout(form)
        self.preview = QLabel(right)
        self.preview.setMinimumSize(PREVIEW, PREVIEW)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        panel.addWidget(self.preview, 1)
        self.play = QCheckBox("Play frames (8 per second)", right)
        self.play.setChecked(True)
        panel.addWidget(self.play)
        self.info = QLabel("", right)
        self.info.setWordWrap(True)
        panel.addWidget(self.info)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([260, 640])
        root.addWidget(split, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, self)
        self.apply = buttons.addButton("Apply" if index is not None else "Add sprite", QDialogButtonBox.ButtonRole.AcceptRole)
        self.apply.setDefault(True)
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        for widget in (self.anchor_x, self.anchor_y):
            widget.valueChanged.connect(self._rebuild)
        self.format_box.currentIndexChanged.connect(self._rebuild)
        self.alpha_box.currentIndexChanged.connect(self._rebuild)
        self.smooth_edges.toggled.connect(self._rebuild)
        self.timer = QTimer(self)
        self.timer.setInterval(125)
        self.timer.timeout.connect(self._animate)
        self.timer.start()
        self._rebuild()

    def _tile_layout(self) -> T.TextureLayout | None:
        """The first tile of the sprite being replaced."""
        if self.index is None:
            return None
        sprite = SpriteAsset.from_bytes(self.session.current_asset(AssetType.SPRITES, self.index))
        return T.layout_of(self.session.current_asset(AssetType.TEXTURES_2D, sprite.base_texture_id))

    def _ask_pngs(self) -> list[Pixels]:
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose PNG frames", "", "PNG images (*.png)")
        frames, self._unread = read_pngs(paths)
        return frames

    def add_frames(self, frames: list[Pixels]) -> None:
        if not frames:
            return
        first = not self.sources
        self.sources.extend(frames)
        if first:
            self._place_anchor("bottom")
        self._rebuild()
        self.frames.setCurrentRow(len(self.sources) - 1)

    def _add_pngs(self) -> None:
        self.add_frames(self._ask_pngs())
        show_unread(self.info, self._unread)

    def _add_sheet(self) -> None:
        frames = self._ask_pngs()[:1]
        if frames:
            try:
                split = ask_sheet(self, frames[0])
            except ValueError as error:
                self.info.setText(str(error))
                return
            if split:
                self.add_frames(list(split))
        show_unread(self.info, self._unread)

    def _replace_frame(self) -> None:
        row = self.frames.currentRow()
        frames = self._ask_pngs()[:1]
        if frames and 0 <= row < len(self.sources):
            self.sources[row] = frames[0]
            self._rebuild()
        show_unread(self.info, self._unread)

    def _remove(self) -> None:
        rows = sorted({i.row() for i in self.frames.selectedIndexes()}, reverse=True)
        if len(rows) >= len(self.sources):
            self.info.setText("A sprite keeps at least one frame")
            return
        for row in rows:
            del self.sources[row]
        self._rebuild()

    def _move(self, step: int) -> None:
        row, target = self.frames.currentRow(), self.frames.currentRow() + step
        if 0 <= row < len(self.sources) and 0 <= target < len(self.sources):
            self.sources[row], self.sources[target] = self.sources[target], self.sources[row]
            self._rebuild()
            self.frames.setCurrentRow(target)

    def _place_anchor(self, where: str) -> None:
        if not self.sources:
            return
        w = max(p.shape[1] for p in self.sources)
        h = max(p.shape[0] for p in self.sources)
        self.anchor_x.setValue(w // 2)
        self.anchor_y.setValue(h // 2 if where == "centre" else h - 1)

    def _rebuild(self, *_: object) -> None:
        self.frames.show_frames(self.sources)
        self.build = None
        if not self.sources:
            self.info.setText("Add one or more PNG frames (or an animation sheet) to start.")
            self.apply.setEnabled(False)
            self._draw()
            return
        try:
            self.build = T.build_sprite_tiles(self.sources, (self.anchor_x.value(), self.anchor_y.value()),
                                              format=TextureFormat(self.format_box.currentData()),
                                              alpha=self.alpha_box.currentText(), anti_alias=self.smooth_edges.isChecked())
            appends, assets, _ = self.session.sprite_plan(self.build, self.index)
            new_tiles = len(appends.get(AssetType.TEXTURES_2D, ())) - len(self.session.section_appends(AssetType.TEXTURES_2D))
            where = (f"adds {new_tiles} new 2D texture(s)" if new_tiles > 0
                     else "reuses the sprite's own tiles" if self.index is not None else "")
            self.info.setStyleSheet("color: #94a3b8;")
            self.info.setText(f"{len(self.sources)} frame(s)  ·  {len(self.build.tiles)} tile(s) of the game's 255  ·  {where}")
            self.apply.setEnabled(True)
        except (ValueError, EditError) as error:
            self.info.setStyleSheet("color: #f2b8b5;")
            self.info.setText(str(error))
            self.apply.setEnabled(False)
        self._draw()

    def _animate(self) -> None:
        if self.play.isChecked() and len(self.sources) > 1:
            self._tick += 1
            self._draw()

    def _draw(self) -> None:
        if not self.sources:
            self.preview.setPixmap(checker(QSize(max(64, self.preview.width() - 8), max(64, self.preview.height() - 8))))
            return
        index = self._tick % len(self.sources) if self.play.isChecked() and len(self.sources) > 1 \
            else max(0, min(self.frames.currentRow(), len(self.sources) - 1))
        pixels = self.sources[index]
        size = QSize(max(64, self.preview.width() - 8), max(64, self.preview.height() - 8))
        pixmap = checker(size, qimage(pixels))
        scale = min(size.width() / pixels.shape[1], size.height() / pixels.shape[0])
        ox = (size.width() - pixels.shape[1] * scale) / 2
        oy = (size.height() - pixels.shape[0] * scale) / 2
        painter = QPainter(pixmap)
        painter.setPen(QPen(QColor("#38bdf8"), 2))
        x, y = ox + (self.anchor_x.value() + 0.5) * scale, oy + (self.anchor_y.value() + 0.5) * scale
        painter.drawLine(int(x - 10), int(y), int(x + 10), int(y))
        painter.drawLine(int(x), int(y - 10), int(x), int(y + 10))
        painter.end()
        self.preview.setPixmap(pixmap)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if hasattr(self, "preview"):
            self._draw()

    def _apply(self) -> None:
        if self.build is None:
            return
        try:
            if self.index is None:
                self.result_index = self.session.add_sprite(self.build)
            else:
                self.session.replace_sprite(self.index, self.build)
                self.result_index = self.index
        except (EditError, ValueError) as error:
            self.info.setStyleSheet("color: #f2b8b5;")
            self.info.setText(str(error))
            return
        self.accept()


class SpriteFramesDialog(QDialog):
    """Edit a sprite's frame table: first 2D texture, tiles per frame and anchor."""

    def __init__(self, session: EditSession, index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session, self.index = session, index
        sprite = SpriteAsset.from_bytes(session.current_asset(AssetType.SPRITES, index))
        self.setWindowTitle(f"Sprite {index} frame table")
        self.setObjectName("spriteFrames")
        self.resize(460, 480)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)
        note = QLabel("Each frame draws the next run of 2D textures, starting at the first texture. "
                      "Tiles are placed by their own X/Y.", self)
        note.setWordWrap(True)
        root.addWidget(note)
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        base_row = QHBoxLayout()
        self.base = QSpinBox(self)
        self.base.setRange(0, max(0, session.section_count(AssetType.TEXTURES_2D) - 1))
        self.base.setValue(sprite.base_texture_id)
        self.base.setAccessibleName("First 2D texture")
        choose = QPushButton("Choose…", self)
        choose.setAutoDefault(False)
        choose.clicked.connect(self._choose_base)
        base_row.addWidget(self.base)
        base_row.addWidget(choose)
        base_row.addStretch(1)
        form.addRow("First 2D texture", base_row)
        anchor_row = QHBoxLayout()
        self.anchor_x, self.anchor_y = QSpinBox(self), QSpinBox(self)
        for spin, value in ((self.anchor_x, sprite.anchor[0]), (self.anchor_y, sprite.anchor[1])):
            spin.setRange(-32768, 32767)
            spin.setValue(value)
            anchor_row.addWidget(spin)
        anchor_row.addStretch(1)
        form.addRow("Anchor", anchor_row)
        root.addLayout(form)
        self.table = QTableWidget(sprite.frame_count, 1, self)
        self.table.setHorizontalHeaderLabels(["Tiles"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setVerticalHeaderLabels([f"Frame {n}" for n in range(sprite.frame_count)])
        for n in range(sprite.frame_count):
            self.table.setItem(n, 0, QTableWidgetItem(str(sprite.frame_offsets[n + 1] - sprite.frame_offsets[n])))
        root.addWidget(self.table, 1)
        rows = QHBoxLayout()
        for text, slot in (("Add frame", self._add_row), ("Remove frame", self._remove_row)):
            button = QPushButton(text, self)
            button.setAutoDefault(False)
            button.clicked.connect(slot)
            rows.addWidget(button)
        rows.addStretch(1)
        root.addLayout(rows)
        self.status = QLabel("", self)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, self)
        apply = buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        apply.setDefault(True)
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _choose_base(self) -> None:
        from src.ui.asset_picker import pick_asset
        chosen = pick_asset(self, self.session, ("texture_2d",), ("texture_2d", self.base.value()),
                            title="Choose the first 2D texture")
        if chosen is not None and chosen[0] == "texture_2d":
            self.base.setValue(chosen[1])

    def _add_row(self) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setVerticalHeaderItem(row, QTableWidgetItem(f"Frame {row}"))
        self.table.setItem(row, 0, QTableWidgetItem("1"))

    def _remove_row(self) -> None:
        if self.table.rowCount() > 1:
            self.table.removeRow(self.table.rowCount() - 1)

    def entry(self) -> bytes:
        counts = []
        for row in range(self.table.rowCount()):
            text = self.table.item(row, 0).text().strip() if self.table.item(row, 0) else ""
            if not text.isdigit():
                raise EditError(f"Frame {row}: tiles must be a whole number")
            counts.append(int(text))
        offsets = [0]
        for count in counts:
            offsets.append(offsets[-1] + count)
        raw = T.sprite_entry(self.base.value(), offsets, (self.anchor_x.value(), self.anchor_y.value()))
        T.validate_sprite_entry(raw, self.session.section_count(AssetType.TEXTURES_2D))
        return raw

    def _apply(self) -> None:
        try:
            self.session.set_sprite_entry(self.index, self.entry())
        except (EditError, ValueError) as error:
            self.status.setStyleSheet("color: #f2b8b5;")
            self.status.setText(str(error))
            return
        self.accept()

