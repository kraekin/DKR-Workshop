"""Game Data pages for menu text and game text, with a preview drawn from the game's own font glyphs."""
from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
                               QPushButton, QSizePolicy, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from src.core import game_text, menu_text
from src.core.fonts import NO_GLYPH, Font, parse_fonts
from src.core.rom import AssetType

if TYPE_CHECKING:
    from src.core.editing import EditSession

SCREEN = QSize(320, 240)


def _mono() -> QFont:
    font = QFont("Consolas")
    font.setStyleHint(QFont.StyleHint.Monospace)
    if not QFontDatabase.hasFamily("Consolas"):
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    return font


class GlyphPainter:
    """Draws text with the ROM's font glyphs (font.c:466-500), cached until the fonts or their artwork change."""

    def __init__(self, session: EditSession) -> None:
        self.session = session
        self._raw = b""
        self._revision = session.image_revision
        self.fonts: tuple[Font, ...] = ()
        self._pages: dict[int, np.ndarray | None] = {}
        self._glyphs: dict[tuple[int, int, tuple[int, int, int] | None], QImage | None] = {}

    def refresh(self) -> None:
        raw = self.session.asset_source.section(AssetType.FONTS)
        if raw != self._raw or self._revision != self.session.image_revision:
            self._raw, self.fonts, self._revision = raw, parse_fonts(raw), self.session.image_revision
            self._pages.clear()
            self._glyphs.clear()

    def _page(self, texture: int) -> np.ndarray | None:
        if texture not in self._pages:
            from src.core.textures import load_texture
            try:
                self._pages[texture] = load_texture(self.session.asset_source, texture,
                                                    asset_type=AssetType.TEXTURES_2D).frames[0].pixels
            except Exception:  # A broken page just draws nothing.
                self._pages[texture] = None
        return self._pages[texture]

    def glyph(self, font: int, code: int, tint: tuple[int, int, int] | None = None) -> QImage | None:
        key = font, code, tint
        if key in self._glyphs:
            return self._glyphs[key]
        image = None
        entry = self.fonts[font].glyphs[code - 0x20]
        slot, _, _, _, u, v, width, height = entry
        if slot != NO_GLYPH and slot < len(self.fonts[font].textures) and width and height:
            page = self._page(self.fonts[font].textures[slot])
            if page is not None:
                cut = np.array(page[v:v + height, u:u + width], dtype=np.uint8)
                if cut.size:
                    if tint is not None:
                        cut[..., :3] = (cut[..., :3].astype(np.uint16) * np.array(tint, dtype=np.uint16) // 255).astype(np.uint8)
                    cut = np.ascontiguousarray(cut)
                    image = QImage(cut.data, cut.shape[1], cut.shape[0], cut.strides[0], QImage.Format.Format_RGBA8888).copy()
        self._glyphs[key] = image
        return image

    def draw(self, painter: QPainter, font: int, text: str, x: float, y: float,
             tint: tuple[int, int, int] | None = None) -> None:
        metrics = self.fonts[font]
        for char in text:
            code = ord(char)
            if code <= 0x20 or code >= 0x80:
                x += metrics.space
                continue
            entry = metrics.glyphs[code - 0x20]
            if entry[0] == NO_GLYPH:
                continue
            image = self.glyph(font, code, tint)
            if image is not None:
                painter.drawImage(QRectF(x + entry[2], y + entry[3], image.width(), image.height()), image)
            x += metrics.fixed or entry[1]


class TextPreview(QWidget):
    """A 320×240 screen drawn at 2×, showing one textbox page, subtitle screen or menu string."""

    def __init__(self, glyphs: GlyphPainter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.glyphs = glyphs
        self.setMinimumSize(SCREEN.width(), SCREEN.height() * 3 // 4)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.commands: list[tuple] = []
        self.message = ""

    def show_commands(self, commands: list[tuple], message: str = "") -> None:
        self.commands, self.message = commands, message
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#141a22"))
        scale = max(1, min(self.width() // SCREEN.width(), self.height() // SCREEN.height())) if self.width() >= 640 else \
            min(self.width() / SCREEN.width(), self.height() / SCREEN.height())
        caption = 22 if self.message else 0
        scale = min(scale, (self.height() - caption) / SCREEN.height())
        left = (self.width() - SCREEN.width() * scale) / 2
        top = caption + (self.height() - caption - SCREEN.height() * scale) / 2
        painter.translate(left, top)
        painter.scale(scale, scale)
        painter.fillRect(0, 0, SCREEN.width(), SCREEN.height(), QColor("#3a5560"))
        painter.setPen(QColor("#5f7f8a"))
        painter.drawRect(0, 0, SCREEN.width() - 1, SCREEN.height() - 1)
        self.glyphs.refresh()
        for command in self.commands:
            if command[0] == "box":
                _, x0, y0, x1, y1, colour = command
                painter.fillRect(QRectF(x0, y0, x1 - x0, y1 - y0), colour)
            elif command[0] == "text":
                _, font, text, x, y, tint, shadow = command
                if shadow:
                    self.glyphs.draw(painter, font, text, x + 1, y + 1, (0, 0, 0))
                self.glyphs.draw(painter, font, text, x, y, tint)
        painter.resetTransform()
        if self.message:
            painter.setPen(QColor("#e5e7eb"))
            painter.drawText(self.rect().adjusted(8, 4, -8, -4), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft,
                             self.message)


def textbox_pages(raw: bytes, fonts: tuple[Font, ...]) -> list[list[tuple]]:
    """Draw commands per page, following game_text.c:405-567 (earlier pages' settings carry over)."""
    pages: list[list[tuple]] = []
    state = {"font": 0, "box": game_text.DEFAULT_BOX, "centre": True, "indent": 5, "y": 10, "line": 15}
    current: list[tuple] = []

    def finish() -> None:
        x0, y0, x1, y1 = state["box"]
        pages.append([("box", x0, y0, x1, y1, QColor(0, 16, 16, 128))] + current)

    for item in game_text.decode_textbox(raw):
        if item.kind == "page":
            finish()
            current = []
            state["y"] = 10
        elif item.kind == "font":
            state["font"] = min(item.args[0], len(fonts) - 1)
        elif item.kind == "box":
            state["box"] = (item.args[0], item.args[1], item.args[2] + game_text.BOX_RIGHT, item.args[3])
        elif item.kind == "align":
            state["centre"] = item.args[0] == 0
        elif item.kind == "indent":
            state["indent"] = item.args[0]
        elif item.kind == "gap":
            state["y"] += item.args[0]
        elif item.kind == "lineheight":
            state["line"] = item.args[0]
        elif item.kind == "text":
            text = item.text.decode("latin-1").replace("~", "3")
            x0, y0, x1, _ = state["box"]
            width = fonts[state["font"]].width(text)
            x = (x0 + x1) / 2 - width / 2 if state["centre"] else x0 + state["indent"]
            current.append(("text", state["font"], text, x, y0 + state["y"], None, False))
            state["y"] += state["line"]
    finish()
    return pages


def subtitle_screens(raw: bytes, fonts: tuple[Font, ...]) -> list[list[tuple]]:
    screens: list[list[tuple]] = []
    for record in game_text.decode_subtitles(raw):
        if record.join != "line" or not screens:
            screens.append([])
        screens[-1].append(record)
    out = []
    for records in screens:
        commands: list[tuple] = []
        base = 200 - 14 * (len(records) - 1)
        for n, record in enumerate(records):
            _, r, g, b, _, font, align, _ = record.header
            font = min(font, len(fonts) - 1)
            text = record.text.decode("latin-1").replace("~", "1")
            width = fonts[font].width(text)
            x = 160 - width / 2 if align == 4 else 280 - width if align == 1 else 40
            commands.append(("text", font, text, x, base + 14 * n, (r, g, b), True))
        out.append(commands)
    return out


class MenuTextPage(QWidget):
    """One language's 192 menu strings; edit a cell to change a string."""

    commit = Signal(int, str)

    def __init__(self, glyphs: GlyphPainter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.glyphs = glyphs
        self.setObjectName("gameDataMenuText")
        self._loading = False
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        split = QSplitter(Qt.Orientation.Vertical, self)
        split.setChildrenCollapsible(False)
        self.table = QTableWidget(split)
        self.table.setObjectName("gameDataMenuStrings")
        self.table.setAccessibleName("Menu strings")
        self.table.setColumnCount(2)
        self.table.setHorizontalHeaderLabels(("Text", "FunFont width"))
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(self.table.fontMetrics().height() + 12)
        self.table.itemChanged.connect(self._changed)
        self.table.currentCellChanged.connect(lambda row, *_: self._preview(row))
        self.preview = TextPreview(glyphs, split)
        split.addWidget(self.table)
        split.addWidget(self.preview)
        split.setSizes([420, 220])
        column.addWidget(split, 1)
        self.strings: tuple[bytes | None, ...] = ()
        self.editable = False

    def show_block(self, language: int, raw: bytes, original: bytes) -> None:
        self._loading = True
        self.glyphs.refresh()
        fun = self.glyphs.fonts[0]
        self.editable = language in menu_text.EDITABLE
        self.strings = menu_text.parse_block(raw)
        before = menu_text.parse_block(original)
        bold = QFont(self.table.font())
        bold.setBold(True)
        self.table.setRowCount(len(self.strings))
        for row, (string, old) in enumerate(zip(self.strings, before)):
            self.table.setVerticalHeaderItem(row, QTableWidgetItem(menu_text.label(row)))
            if string is None:
                cell = QTableWidgetItem("(no string: the game uses this gap)")
                cell.setForeground(QColor("#7b8794"))
                cell.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
                width = QTableWidgetItem("")
            else:
                text = string.decode("latin-1") if self.editable else game_text._show(string)
                cell = QTableWidgetItem(text)
                flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
                if self.editable:
                    flags |= Qt.ItemFlag.ItemIsEditable
                cell.setFlags(flags)
                if string != old:
                    cell.setFont(bold)
                    cell.setToolTip(f"Original: {menu_text.text_of(old)}")
                width = QTableWidgetItem(f"{fun.width(text)} px" if self.editable else "")
            width.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(row, 0, cell)
            self.table.setItem(row, 1, width)
        self._loading = False
        self._preview(max(0, self.table.currentRow()))

    def _changed(self, item: QTableWidgetItem) -> None:
        if not self._loading and item.column() == 0 and self.editable:
            self.commit.emit(item.row(), item.text())

    def _preview(self, row: int) -> None:
        if not 0 <= row < len(self.strings) or self.strings[row] is None or not self.editable:
            self.preview.show_commands([], "Pick a string to preview it" if self.editable else
                                       "The Japanese block is shown as stored; the USA fonts cannot draw it")
            return
        text = self.strings[row].decode("latin-1")
        fonts = self.glyphs.fonts
        commands = []
        for n, (font, label) in enumerate(((0, "FunFont"), (1, "SmallFont"), (2, "BigFont"))):
            width = fonts[font].width(text)
            commands.append(("text", font, text, 160 - width / 2, 40 + n * 60, None, False))
        self.preview.show_commands(commands, "FunFont (menu items), SmallFont (lists), BigFont (titles: letters, . and ? only)")


class GameTextPage(QWidget):
    """One game text entry as a script, with Apply, and a preview of each page or subtitle screen."""

    apply = Signal(str)

    def __init__(self, glyphs: GlyphPainter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.glyphs = glyphs
        self.setObjectName("gameDataGameText")
        self.raw = b""
        self.subtitle = False
        self.editable = False
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        split.setChildrenCollapsible(False)
        left = QWidget(split)
        editor = QVBoxLayout(left)
        editor.setContentsMargins(0, 0, 0, 0)
        editor.setSpacing(8)
        self.help = QLabel(left)
        self.help.setWordWrap(True)
        self.help.setStyleSheet("color: #94a3b8;")
        editor.addWidget(self.help)
        self.script = QPlainTextEdit(left)
        self.script.setObjectName("gameDataScript")
        self.script.setAccessibleName("Text script")
        self.script.setFont(_mono())
        self.script.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.script.document().setDocumentMargin(8)
        self.script.textChanged.connect(self._typed)
        editor.addWidget(self.script, 1)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.apply_button = QPushButton("&Apply text", left)
        self.apply_button.setDefault(True)
        self.apply_button.clicked.connect(lambda: self.apply.emit(self.script.toPlainText()))
        self.discard = QPushButton("&Discard changes", left)
        self.discard.clicked.connect(lambda: self.show_entry(self.raw, self.subtitle, self.editable))
        buttons.addStretch(1)
        buttons.addWidget(self.discard)
        buttons.addWidget(self.apply_button)
        editor.addLayout(buttons)
        right = QWidget(split)
        view = QVBoxLayout(right)
        view.setContentsMargins(0, 0, 0, 0)
        view.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("Show", right))
        self.page = QComboBox(right)
        self.page.setAccessibleName("Page to preview")
        self.page.currentIndexChanged.connect(lambda _: self._draw())
        row.addWidget(self.page, 1)
        view.addLayout(row)
        self.preview = TextPreview(glyphs, right)
        view.addWidget(self.preview, 1)
        note = QLabel("Approximate preview with the game's font glyphs; ~ shows as a sample number.", right)
        note.setWordWrap(True)
        note.setStyleSheet("color: #94a3b8;")
        view.addWidget(note)
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([420, 520])
        column.addWidget(split, 1)
        self._pages: list[list[tuple]] = []

    def pending(self) -> str | None:
        """The script, if it holds changes that were not applied."""
        return self.script.toPlainText() if self.apply_button.isEnabled() else None

    def show_entry(self, raw: bytes, subtitle: bool, editable: bool, draft: str | None = None) -> None:
        """Shows an entry, with changes that were typed earlier but not applied."""
        if draft is not None and draft == self.pending() and (raw, subtitle, editable) == (self.raw, self.subtitle, self.editable):
            return  # Already shown: keep the cursor where it is.
        self.raw, self.subtitle, self.editable = raw, subtitle, editable
        self.help.setText((game_text.HELP_SUBTITLE if subtitle else game_text.HELP_TEXTBOX) if editable else
                          "Japanese text is kept as stored: the USA fonts cannot draw its two-byte codes.")
        self.script.blockSignals(True)
        try:
            self.script.setPlainText(game_text.script(raw, subtitle) if editable else game_text._show(raw))
        except ValueError as error:
            self.script.setPlainText(game_text._show(raw))
            self.help.setText(f"Could not read this entry ({error}); shown as stored bytes.")
            self.editable = False
        self.script.blockSignals(False)
        self.script.setReadOnly(not self.editable)
        self.apply_button.setEnabled(False)
        self.discard.setEnabled(False)
        self._layout(raw)
        if draft is not None and self.editable:
            self.script.setPlainText(draft)

    def _typed(self) -> None:
        changed = self.editable and self.script.toPlainText().strip() != game_text.script(self.raw, self.subtitle).strip()
        self.apply_button.setEnabled(changed)
        self.discard.setEnabled(changed)
        if not self.editable:
            return
        try:
            raw = game_text.from_script(self.raw, self.script.toPlainText(), self.subtitle)
        except ValueError:
            return  # The preview keeps the last readable version while typing.
        self._layout(raw)

    def _layout(self, raw: bytes) -> None:
        self.glyphs.refresh()
        try:
            if not self.editable:
                self._pages = []
            elif self.subtitle:
                self._pages = subtitle_screens(raw, self.glyphs.fonts)
            else:
                self._pages = textbox_pages(raw, self.glyphs.fonts)
        except ValueError:
            self._pages = []
        keep = self.page.currentIndex()
        self.page.blockSignals(True)
        self.page.clear()
        word = "Screen" if self.subtitle else "Page"
        for n in range(len(self._pages)):
            self.page.addItem(f"{word} {n + 1} of {len(self._pages)}")
        self.page.setCurrentIndex(min(max(keep, 0), len(self._pages) - 1))
        self.page.blockSignals(False)
        self._draw()

    def _draw(self) -> None:
        index = self.page.currentIndex()
        if 0 <= index < len(self._pages):
            self.preview.show_commands(self._pages[index])
        else:
            self.preview.show_commands([], "Nothing to preview")
