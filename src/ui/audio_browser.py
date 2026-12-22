"""Audio Browser: listen to the ROM's songs, instruments and sounds, and export them as WAV or MIDI."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path

import numpy as np
from PySide6.QtCore import QRectF, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QCloseEvent, QColor, QKeySequence, QMouseEvent, QPainter, QPaintEvent, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSlider, QSpinBox, QSplitter,
    QStackedWidget, QStyle, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from src.core import audio_sequence as sequence
from src.core import audio_synth as synth
from src.core.audio_bank import RAW16, AudioData, Sound, load_audio
from src.core.audio_export import export_all, file_name, song_name
from src.core.rom import RomImage
from src.ui.audio_player import AudioPlayer

LOGGER = logging.getLogger(__name__)
ID_ROLE = int(Qt.ItemDataRole.UserRole)
SONGS, INSTRUMENTS, EFFECTS, SOUNDS = range(4)
KEY_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
MUTED = "color: #94a3b8;"


def key_name(key: int) -> str:
    return f"{KEY_NAMES[key % 12]}{key // 12 - 1}"


def clock(value: float) -> str:
    whole = int(value + 0.5)
    return f"{whole // 60}:{whole % 60:02d}"


def short_time(value: float) -> str:
    return clock(value) if value >= 60 else f"{value:.2f} s"


@dataclass(frozen=True)
class LevelMusic:
    """How a level plays its song (level header 0x52, 0x54 and 0xB3)."""
    name: str  # Different for every level.
    song: int
    channels: int
    voices: int


class AudioTask(QThread):
    """Runs one function off the GUI thread. It gets the task, to report progress and check for cancellation."""
    progress = Signal(int, int)

    def __init__(self, work: Callable[[AudioTask], object], parent: QWidget) -> None:
        super().__init__(parent)
        self.work = work
        self.result: object = None
        self.error = ""
        self.was_cancelled = False

    def run(self) -> None:
        try:
            self.result = self.work(self)
        except synth.Cancelled:
            self.was_cancelled = True
        except Exception as error:  # noqa: BLE001 - a worker must always report back
            LOGGER.exception("Audio task failed")
            self.error = f"{type(error).__name__}: {error}"


class NumberItem(QTreeWidgetItem):
    """Sorts by the stored number where a column has one."""

    def __lt__(self, other: QTreeWidgetItem) -> bool:
        tree = self.treeWidget()
        column = tree.sortColumn() if tree is not None else 0
        mine, theirs = self.data(column, ID_ROLE + 1), other.data(column, ID_ROLE + 1)
        if mine is not None and theirs is not None:
            return mine < theirs
        return self.text(column).casefold() < other.text(column).casefold()


class Keyboard(QWidget):
    """A piano for trying an instrument. Keys without a sound are grey."""
    pressed = Signal(int)
    LOW, HIGH = 24, 107  # C1 to B7.
    BLACK = (1, 3, 6, 8, 10)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.available: frozenset[int] = frozenset()
        self.down = -1
        self.setMinimumSize(392, 84)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Piano keys")
        self.setToolTip("Click a key to play the instrument. Grey keys have no sound.")

    def set_available(self, keys: frozenset[int]) -> None:
        self.available, self.down = keys, -1
        self.update()

    def key_rect(self, key: int) -> QRectF:
        whites = [k for k in range(self.LOW, self.HIGH + 1) if k % 12 not in self.BLACK]
        width = self.width() / len(whites)
        if key % 12 in self.BLACK:
            left = whites.index(key - 1) + 1
            return QRectF(left * width - width * 0.32, 0, width * 0.64, self.height() * 0.6)
        return QRectF(whites.index(key) * width, 0, width, self.height())

    def key_at(self, x: float, y: float) -> int:
        keys = sorted(range(self.LOW, self.HIGH + 1), key=lambda k: k % 12 not in self.BLACK)
        return next((key for key in keys if self.key_rect(key).contains(x, y)), -1)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        for key in sorted(range(self.LOW, self.HIGH + 1), key=lambda k: k % 12 in self.BLACK):
            black, usable = key % 12 in self.BLACK, key in self.available
            color = "#315c87" if key == self.down else ("#10151c" if black else "#d9e2ee") if usable else (
                "#2b3543" if black else "#465364")
            rect = self.key_rect(key)
            painter.fillRect(rect, QColor(color))
            painter.setPen(QColor("#171e28"))
            painter.drawRect(rect.adjusted(0, 0, 0, -1))
            if key % 12 == 0 and rect.width() >= 8:
                painter.setPen(QColor("#465364" if usable else "#94a3b8"))
                font = painter.font()
                font.setPixelSize(9)
                painter.setFont(font)
                painter.drawText(rect.adjusted(-6, 0, 6, -4), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                                 str(key // 12 - 1))
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        key = self.key_at(event.position().x(), event.position().y())
        if event.button() == Qt.MouseButton.LeftButton and key in self.available:
            self.down = key
            self.update()
            self.pressed.emit(key)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.down = -1
        self.update()


class SeekSlider(QSlider):
    """Jumps to where it is clicked."""

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.maximum():
            self.setSliderDown(True)
            self.setSliderPosition(self._value_at(event.position().x()))
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self.isSliderDown():
            self.setSliderPosition(self._value_at(event.position().x()))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self.isSliderDown():
            self.setSliderDown(False)

    def _value_at(self, x: float) -> int:
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), round(x) - 6, max(self.width() - 12, 1))


class AudioBrowser(QDialog):
    def __init__(self, rom: RomImage, levels: Callable[[], list[LevelMusic]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("audioBrowser")
        self.setWindowTitle("Audio Browser")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setMinimumSize(860, 540)
        self.resize(1080, 720)
        self.rom, self.levels = rom, levels
        self.audio: AudioData = load_audio(rom)
        self.waves = synth.Waves()
        self.infos: tuple[sequence.SongInfo, ...] = ()
        self.tasks: set[AudioTask] = set()
        self.render_task: AudioTask | None = None
        self.export_task: AudioTask | None = None
        self.last_folder = Path.home()
        self._loading = False
        self._shown_song = -1
        self._played: tuple[object, ...] | None = None  # What the player's samples are of.
        self.player = AudioPlayer(self)
        self.player.moved.connect(self._moved)
        self.player.stopped.connect(self._stopped)
        self.player.failed.connect(lambda message: self.status.setText(message))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        split = QSplitter(self)
        split.setChildrenCollapsible(False)
        split.addWidget(self._build_lists())
        split.addWidget(self._build_details())
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([620, 430])
        layout.addWidget(split, 1)
        layout.addLayout(self._build_transport())
        layout.addLayout(self._build_footer())
        self._fill_lists()
        # Muting several channels in a row renders once.
        self.mix_timer = QTimer(self)
        self.mix_timer.setSingleShot(True)
        self.mix_timer.setInterval(250)
        self.mix_timer.timeout.connect(self._mix_changed)
        for tree in self.trees:
            shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), tree)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self.toggle)
            tree.setCurrentItem(tree.topLevelItem(0))
        self.select(SONGS, 2 if len(self.audio.songs) > 2 else 0)
        songs = self.audio.songs
        self._start(lambda _: tuple(sequence.song_info(song) for song in songs), self._infos_ready)

    # Layout

    def _build_lists(self) -> QWidget:
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(8)
        row = QHBoxLayout()
        self.search = QLineEdit(panel)
        self.search.setPlaceholderText("Filter by name or ID…")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Filter audio")
        self.search.textChanged.connect(self._filter)
        self.show_empty = QCheckBox("Show empty entries", panel)
        self.show_empty.setToolTip("Sound effect IDs that play nothing")
        self.show_empty.toggled.connect(self._filter)
        row.addWidget(self.search, 1)
        row.addWidget(self.show_empty)
        self.tabs = QTabWidget(panel)
        self.tabs.setObjectName("audioTabs")
        self.trees = [self._tree(*spec) for spec in (
            ("Songs", ("ID", "Song", "Name in ROM", "Length", "BPM")),
            ("Instruments", ("ID", "Keys", "Sounds", "Used by")),
            ("Sound effects", ("ID", "Name", "Sound", "Volume", "Pitch")),
            ("Sounds", ("ID", "Name", "Length", "Used by")))]
        self.tabs.currentChanged.connect(self._tab_changed)
        layout.addLayout(row)
        layout.addWidget(self.tabs, 1)
        self.count = QLabel("", panel)
        self.count.setStyleSheet(MUTED)
        layout.addWidget(self.count)
        return panel

    def _tree(self, title: str, headers: tuple[str, ...]) -> QTreeWidget:
        tree = QTreeWidget(self)
        tree.setAccessibleName(title)
        tree.setHeaderLabels(list(headers))
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        tree.setUniformRowHeights(True)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tree.header().setStretchLastSection(False)
        for column, name in enumerate(headers):
            stretch = name in ("Song", "Name") or (title == "Instruments" and name == "Used by")
            tree.header().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch if stretch
                                               else QHeaderView.ResizeMode.ResizeToContents)
        tree.currentItemChanged.connect(self._selection_changed)
        tree.itemDoubleClicked.connect(lambda *_: self.play())
        self.tabs.addTab(tree, title)
        return tree

    def _build_details(self) -> QWidget:
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 0, 0, 0)
        layout.setSpacing(8)
        self.title = QLabel("", panel)
        self.title.setStyleSheet("font-weight: 600; font-size: 12pt;")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.facts = QLabel("", panel)
        self.facts.setTextFormat(Qt.TextFormat.PlainText)
        self.facts.setWordWrap(True)
        self.facts.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.pages = QStackedWidget(panel)
        for page in (self._song_page(), self._instrument_page(), self._effect_page(), self._sound_page()):
            self.pages.addWidget(page)
        layout.addWidget(self.title)
        layout.addWidget(self.facts)
        layout.addWidget(self.pages, 1)
        return panel

    @staticmethod
    def _page() -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        return page, layout

    def _button(self, text: str, action: Callable[[], None], tip: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setAutoDefault(False)
        button.setToolTip(tip)
        button.clicked.connect(lambda: action())
        return button

    def _song_page(self) -> QWidget:
        page, layout = self._page()
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        self.mix = QComboBox(page)
        self.mix.setAccessibleName("Channel mix")
        self.mix.setToolTip("Levels can play a song with some channels switched off")
        self.mix.currentIndexChanged.connect(self._mix_chosen)
        self.passes = QSpinBox(page)
        self.passes.setRange(1, 10)
        self.passes.setMaximumWidth(90)
        self.passes.setToolTip("How often the repeating part plays before fading out")
        self.passes.valueChanged.connect(lambda *_: None if self._loading else self.mix_timer.start())
        form.addRow("Play as in", self.mix)
        form.addRow("Loops", self.passes)
        layout.addLayout(form)
        self.channels = QTreeWidget(page)
        self.channels.setAccessibleName("Song channels")
        self.channels.setHeaderLabels(["Channel", "Instruments"])
        self.channels.setRootIsDecorated(False)
        self.channels.setAlternatingRowColors(True)
        self.channels.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.channels.setToolTip("Untick a channel to mute it. Double-click to open its first instrument.")
        self.channels.itemChanged.connect(self._channel_toggled)
        self.channels.itemDoubleClicked.connect(self._open_instrument)
        layout.addWidget(self.channels, 1)
        row = QHBoxLayout()
        row.addWidget(self._button("Export WAV…", self.export_wav, "Save the song as it plays here, with the chosen channels"))
        row.addWidget(self._button("Export MIDI…", self.export_midi,
                                   "Save the notes once through. Program numbers are the game's own instruments, not General MIDI."))
        row.addStretch(1)
        layout.addLayout(row)
        return page

    def _instrument_page(self) -> QWidget:
        page, layout = self._page()
        self.keyboard = Keyboard(page)
        self.keyboard.pressed.connect(self._key_pressed)
        layout.addWidget(self.keyboard)
        self.zones = QTreeWidget(page)
        self.zones.setAccessibleName("Instrument samples")
        self.zones.setHeaderLabels(["Keys", "Recorded at", "Length", "Loops"])
        self.zones.setRootIsDecorated(False)
        self.zones.setAlternatingRowColors(True)
        self.zones.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.zones.setToolTip("Double-click to play this sample at the key it was recorded at")
        self.zones.itemDoubleClicked.connect(self._play_zone)
        layout.addWidget(self.zones, 1)
        row = QHBoxLayout()
        row.addWidget(self._button("Export samples…", self.export_samples,
                                   "Save the instrument's samples as WAV files with their key and loop points"))
        row.addStretch(1)
        layout.addLayout(row)
        return page

    def _effect_page(self) -> QWidget:
        page, layout = self._page()
        row = QHBoxLayout()
        row.addWidget(self._button("Export WAV…", self.export_wav, "Save the effect as it plays here"))
        self.open_sound = self._button("Open its sound", self._open_effect_sound, "Show the stored sound this effect plays")
        row.addWidget(self.open_sound)
        row.addStretch(1)
        layout.addStretch(1)
        layout.addLayout(row)
        return page

    def _sound_page(self) -> QWidget:
        page, layout = self._page()
        row = QHBoxLayout()
        row.addWidget(self._button("Export WAV…", self.export_wav, "Save the sound as it plays here"))
        row.addWidget(self._button("Export raw sample…", self.export_sample,
                                   "Save the stored sample without its volume, pitch and reverb, with its loop points"))
        row.addStretch(1)
        layout.addStretch(1)
        layout.addLayout(row)
        return page

    def _build_transport(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.play_button = QPushButton("Play", self)
        self.play_button.setObjectName("audioPlay")
        self.play_button.setDefault(True)
        self.play_button.setMinimumWidth(88)
        self.play_button.setToolTip("Play or stop (Space in a list, or double-click a row)")
        self.play_button.clicked.connect(self.toggle)
        self.seek = SeekSlider(Qt.Orientation.Horizontal, self)
        self.seek.setRange(0, 0)
        self.seek.setAccessibleName("Position")
        self.seek.sliderReleased.connect(self._sought)
        self.seek.sliderMoved.connect(lambda value: self._show_time(value / 1000))
        self.time = QLabel("0:00 / 0:00", self)
        self.time.setMinimumWidth(84)
        self.time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.volume = SeekSlider(Qt.Orientation.Horizontal, self)
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedWidth(110)
        self.volume.setAccessibleName("Volume")
        self.volume.valueChanged.connect(lambda value: self.player.set_volume(value / 100))
        row.addWidget(self.play_button)
        row.addWidget(self.seek, 1)
        row.addWidget(self.time)
        row.addWidget(QLabel("Volume", self))
        row.addWidget(self.volume)
        return row

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.status = QLabel("", self)
        self.status.setStyleSheet(MUTED)
        self.status.setWordWrap(True)
        self.progress = QProgressBar(self)
        self.progress.setMaximumWidth(220)
        self.progress.hide()
        self.export_button = self._button("Export everything…", self._export_all_clicked,
                                          "Save every song, sound effect and sample into a new folder")
        row.addWidget(self.status, 1)
        row.addWidget(self.progress)
        row.addWidget(self.export_button)
        return row

    # Lists

    def _row(self, tab: int, index: int, values: tuple[object, ...]) -> NumberItem:
        item = NumberItem([value if isinstance(value, str) else str(value) for value in values])
        item.setData(0, ID_ROLE, index)
        for column, value in enumerate(values):
            if isinstance(value, (int, float)):
                item.setData(column, ID_ROLE + 1, value)
        self.trees[tab].addTopLevelItem(item)
        return item

    def _fill_lists(self) -> None:
        audio = self.audio
        for index, name in enumerate(audio.song_names):
            self._row(SONGS, index, (index, song_name(audio, index), name, "", ""))
        for index, instrument in enumerate(audio.music_bank.instruments):
            if instrument is None:
                continue
            keys = [key for key in range(128) if instrument.sound_for(key, 110)]
            self._row(INSTRUMENTS, index, (index, f"{key_name(keys[0])} to {key_name(keys[-1])}" if keys else "None", len(instrument.sounds), ""))
        for index, row in enumerate(audio.effects):
            item = self._row(EFFECTS, index, (index, audio.effect_names[index],
                                              audio.sound_names[row.sound - 1] if row.sound else "None", row.volume, f"{row.pitch}%"))
            item.setData(4, ID_ROLE + 1, row.pitch)
        self.sound_users: dict[int, list[str]] = {}
        for index, row in enumerate(audio.effects):
            if row.sound:
                self.sound_users.setdefault(row.sound, []).append(f"{audio.effect_names[index]} ({index})")
        for engine in audio.engines:
            for sound in engine.sounds:
                if sound:
                    text = f"engine of vehicle {engine.vehicle}, character {engine.character}"
                    self.sound_users.setdefault(sound, []).append(text)
        for number, sound in enumerate(audio.sounds, 1):
            if sound.next_sound:
                self.sound_users.setdefault(sound.next_sound, []).append(f"{audio.sound_names[number - 1]} (sound {number})")
        for number, sound in enumerate(audio.sounds, 1):
            seconds = sound.wave.length / synth.cents_ratio(sound.effect_cents) / synth.RATE
            uses = self.sound_users.get(number, [])
            item = self._row(SOUNDS, number, (number, audio.sound_names[number - 1], short_time(seconds),
                                              f"{len(uses)} use{'s' if len(uses) != 1 else ''}" if uses else "Unused"))
            item.setData(2, ID_ROLE + 1, seconds)
            item.setData(3, ID_ROLE + 1, len(uses))
        for tree in self.trees:
            tree.sortItems(0, Qt.SortOrder.AscendingOrder)
            tree.setSortingEnabled(True)
        self._filter()

    def _infos_ready(self, task: AudioTask) -> None:
        if not isinstance(task.result, tuple):
            self.status.setText("Some songs could not be read." if task.error else "")
            return
        self.infos = task.result
        users: dict[int, list[int]] = {}
        for index, info in enumerate(self.infos):
            for program in {program for _, used in info.programs for program in used}:
                users.setdefault(program, []).append(index)
        self.instrument_users = users
        tree = self.trees[SONGS]
        tree.setSortingEnabled(False)
        for row in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(row)
            info = self.infos[item.data(0, ID_ROLE)]
            seconds = sequence.seconds(info, self.audio.song_settings[item.data(0, ID_ROLE)])
            tempo = 60_000_000 / (info.tempos[0][1] if info.tempos else sequence.start_tempo(self.audio.song_settings[item.data(0, ID_ROLE)]))
            item.setText(3, clock(seconds) if info.notes else "Silent")
            item.setData(3, ID_ROLE + 1, seconds if info.notes else 0.0)
            item.setText(4, f"{tempo:.0f}" if info.notes else "")
            item.setData(4, ID_ROLE + 1, tempo if info.notes else 0.0)
        tree.setSortingEnabled(True)
        tree = self.trees[INSTRUMENTS]
        tree.setSortingEnabled(False)
        for row in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(row)
            used = users.get(item.data(0, ID_ROLE), [])
            names = ", ".join(song_name(self.audio, song) for song in used)
            item.setText(3, names or "Not used by any song")
            item.setToolTip(3, names)
            item.setData(3, ID_ROLE + 1, len(used))
        tree.setSortingEnabled(True)
        self._filter()
        self._show_selected()

    def _filter(self, *_: object) -> None:
        tab = self.tabs.currentIndex()
        self.show_empty.setVisible(tab == EFFECTS)
        query = self.search.text().strip().casefold()
        tree, shown = self.trees[tab], 0
        for row in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(row)
            index = item.data(0, ID_ROLE)
            text = " ".join(item.text(column) for column in range(1, tree.columnCount())).casefold()
            visible = query == str(index) if query.isdigit() else query in text
            if tab == EFFECTS and not self.show_empty.isChecked() and not self.audio.effects[index].sound:
                visible = False
            item.setHidden(not visible)
            shown += visible
        noun = ("songs", "instruments", "sound effects", "sounds")[tab]
        self.count.setText(f"{shown} of {tree.topLevelItemCount()} {noun}")

    def current(self) -> tuple[int, int]:
        tab = self.tabs.currentIndex()
        item = self.trees[tab].currentItem()
        return tab, -1 if item is None else item.data(0, ID_ROLE)

    def select(self, tab: int, index: int) -> None:
        tree = self.trees[tab]
        for row in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(row)
            if item.data(0, ID_ROLE) == index:
                if item.isHidden():
                    self.search.clear()
                self.tabs.setCurrentIndex(tab)
                tree.setCurrentItem(item)
                tree.scrollToItem(item)
                return

    def show_level(self, name: str) -> None:
        """Opens a level's song with the level's own channels."""
        level = next((level for level in self.levels() if level.name == name), None)
        if level is None or not 0 < level.song < len(self.audio.songs):
            return
        self.select(SONGS, level.song)
        self._show_selected()
        self.mix.setCurrentIndex(max(self.mix.findText(name), 0))

    def _tab_changed(self, tab: int) -> None:
        self.pages.setCurrentIndex(tab)
        self._filter()
        self._selection_changed()

    def _selection_changed(self, *_: object) -> None:
        if self.sender() in self.trees and self.sender() is not self.trees[self.tabs.currentIndex()]:
            return
        self._cancel_render()
        self.player.stop()
        self.seek.setRange(0, 0)
        self.time.setText("0:00 / 0:00")
        self._show_selected()

    # Details

    def _show_selected(self) -> None:
        tab, index = self.current()
        self.play_button.setEnabled(index >= 0)
        if index < 0:
            self.title.clear()
            self.facts.clear()
            return
        (self._show_song, self._show_instrument, self._show_effect, self._show_sound)[tab](index)

    def _show_song(self, index: int) -> None:
        audio, settings = self.audio, self.audio.song_settings[index]
        self.title.setText(f"{index} · {song_name(audio, index)}")
        levels = [level for level in self.levels() if level.song == index]
        lines = [f"Volume {settings.volume} of 127, reverb {'on' if settings.reverb else 'off'}"]
        if self.infos:
            info = self.infos[index]
            seconds = sequence.seconds(info, settings)
            start = sequence.seconds(info, settings, info.end - info.loop_length)
            lines.insert(0, f"{clock(seconds)} long, " + (f"repeats from {clock(start)}" if info.loops else "plays once")
                         + f", {info.notes:,} notes" if info.notes else "Silent")
        names = ", ".join(level.name for level in levels)
        lines.append(f"Levels: {names}" if names else "No level header uses this song")
        self.facts.setText("\n".join(lines))
        previous = self.mix.currentText() if self._shown_song == index else ""
        self._loading = True
        self.mix.clear()
        self.mix.addItem("All channels", (0xFFFF, synth.MUSIC_VOICES))
        for level in levels:
            self.mix.addItem(level.name, (level.channels, level.voices))
        self.mix.setCurrentIndex(max(self.mix.findText(previous), 0))
        self.passes.setEnabled(not self.infos or self.infos[index].loops)
        self._loading = False
        self._shown_song = index
        self._show_channels()

    def _show_channels(self) -> None:
        self._loading = True
        self.channels.clear()
        mask = (self.mix.currentData() or (0xFFFF, 0))[0]
        if self.infos and self._shown_song >= 0:
            for channel, programs in self.infos[self._shown_song].programs:
                item = QTreeWidgetItem([str(channel), ", ".join(map(str, programs))])
                item.setData(0, ID_ROLE, channel)
                item.setData(1, ID_ROLE, programs[0])
                item.setCheckState(0, Qt.CheckState.Checked if mask >> channel & 1 else Qt.CheckState.Unchecked)
                self.channels.addTopLevelItem(item)
        self._loading = False

    def _show_instrument(self, index: int) -> None:
        instrument = self.audio.music_bank.instruments[index]
        assert instrument is not None
        self.title.setText(f"Instrument {index}")
        used = getattr(self, "instrument_users", {}).get(index, [])
        names = ", ".join(song_name(self.audio, song) for song in used[:6])
        more = f" and {len(used) - 6} more" if len(used) > 6 else ""
        self.facts.setText(f"Volume {instrument.volume} of 127, pan {instrument.pan} (64 is the middle), "
                           f"bends {instrument.bend_range / 100:g} semitones\n"
                           + (f"Songs: {names}{more}" if used else "Not used by any song"))
        self.keyboard.set_available(frozenset(key for key in range(128) if instrument.sound_for(key, 110)))
        self.play_button.setEnabled(bool(self.keyboard.available))
        self.zones.clear()
        for zone, sound in enumerate(instrument.sounds):
            keymap = sound.keymap
            item = QTreeWidgetItem([f"{key_name(keymap.key_min)} to {key_name(keymap.key_max)}",
                                    key_name(keymap.key_base) + (f" {keymap.detune:+d} cents" if keymap.detune else ""),
                                    short_time(sound.wave.length / synth.RATE), "Yes" if sound.wave.loop else "No"])
            item.setData(0, ID_ROLE, zone)
            self.zones.addTopLevelItem(item)

    def _sound_facts(self, sound: Sound) -> str:
        cents = sound.effect_cents
        parts = [f"Sample of {sound.wave.length:,} points, {'uncompressed' if sound.wave.kind == RAW16 else 'compressed'}"
                 f", {len(sound.wave.data) / 1024:.1f} KiB"]
        if sound.wave.loop:
            parts.append("Repeats until stopped (played for 4 seconds here)" if sound.envelope.decay == -1 else "The sample loops")
        if cents:
            parts.append(f"Pitch {cents / 100:+g} semitones" + (", then slides" if sound.slides else ""))
        if sound.next_sound:
            parts.append(f"Also starts {self.audio.sound_names[sound.next_sound - 1]} (sound {sound.next_sound})")
        return "\n".join(parts)

    def _show_effect(self, index: int) -> None:
        row = self.audio.effects[index]
        self.title.setText(f"{index} · {self.audio.effect_names[index]}")
        self.open_sound.setEnabled(bool(row.sound))
        self.play_button.setEnabled(bool(row.sound))
        if not row.sound:
            self.facts.setText("This ID plays nothing.")
            return
        self.facts.setText(f"Sound {row.sound}: {self.audio.sound_names[row.sound - 1]}\n"
                           f"Volume {row.volume} (at least {row.min_volume}), pitch {row.pitch}%\n"
                           f"Heard up to {row.range:,} units away, priority {row.priority}\n"
                           + self._sound_facts(self.audio.sounds[row.sound - 1]))

    def _show_sound(self, number: int) -> None:
        sound = self.audio.sounds[number - 1]
        self.title.setText(f"{number} · {self.audio.sound_names[number - 1]}")
        uses = self.sound_users.get(number, [])
        more = f" and {len(uses) - 8} more" if len(uses) > 8 else ""
        self.facts.setText(self._sound_facts(sound) + "\n" + (f"Used by {', '.join(uses[:8])}{more}" if uses else "Not used by any table"))

    def _mix_chosen(self, *_: object) -> None:
        if not self._loading:
            self._show_channels()
            self.mix_timer.start()

    def _channel_toggled(self, *_: object) -> None:
        if not self._loading:
            self.mix_timer.start()

    def _mix_changed(self) -> None:
        """Keeps playing from the same place with the new channels."""
        if self.tabs.currentIndex() == SONGS and (self.player.playing or self.render_task is not None):
            self.play(self.player.position)

    def _open_instrument(self, item: QTreeWidgetItem, column: int) -> None:
        self.select(INSTRUMENTS, item.data(1, ID_ROLE))

    def _open_effect_sound(self) -> None:
        self.select(SOUNDS, self.audio.effects[self.current()[1]].sound)

    # Playback

    def request(self) -> tuple[object, ...]:
        """What Play would play now."""
        tab, index = self.current()
        if tab == SONGS:
            muted = frozenset(self.channels.topLevelItem(row).data(0, ID_ROLE) for row in range(self.channels.topLevelItemCount())
                              if self.channels.topLevelItem(row).checkState(0) == Qt.CheckState.Unchecked)
            voices = (self.mix.currentData() or (0, synth.MUSIC_VOICES))[1]
            return tab, index, muted, voices, self.passes.value()
        if tab == INSTRUMENTS:
            available = [key for key in range(128) if key in self.keyboard.available]
            key = min(available, key=lambda k: abs(k - 60), default=60)
            return tab, index, key
        return tab, index

    def render_request(self, request: tuple[object, ...], cancelled: Callable[[], bool] | None = None) -> np.ndarray:
        tab, index = request[0], request[1]
        assert isinstance(index, int)
        if tab == SONGS:
            _, _, muted, voices, passes = request
            return synth.render_song(self.audio, index, passes=passes, muted=muted, voices=voices,  # type: ignore[arg-type]
                                     waves=self.waves, cancelled=cancelled)
        if tab == INSTRUMENTS:
            return synth.render_note(self.audio, index, request[2], waves=self.waves)  # type: ignore[arg-type]
        if tab == EFFECTS:
            return synth.render_effect(self.audio, index, waves=self.waves)
        return synth.render_sound(self.audio, index, waves=self.waves)

    def toggle(self) -> None:
        if self.player.playing or self.render_task is not None:
            self._cancel_render()
            self.player.stop()
            self._stopped()
        else:
            self.play()

    def play(self, seconds: float = 0.0) -> None:
        if self.current()[1] >= 0 and self.play_button.isEnabled():
            self._play(self.request(), seconds)

    def _play(self, request: tuple[object, ...], seconds: float = 0.0) -> None:
        self._cancel_render()
        if request == self._played and len(self.player.samples):
            self._begin(self.player.samples, seconds)
            return
        if request[0] != SONGS:  # Short enough to make at once.
            try:
                samples = self.render_request(request)
            except (ValueError, ArithmeticError) as error:
                self.status.setText(str(error))
                return
            self._played = request
            self._begin(samples, seconds)
            return
        if not self.player.playing:
            self.status.setText("Preparing the song…")
        self.play_button.setText("Stop")

        def ready(task: AudioTask) -> None:
            if task is not self.render_task:
                return
            self.render_task = None
            if isinstance(task.result, np.ndarray):
                self.status.clear()
                # The old mix kept playing while this one was made.
                self._played = request
                self._begin(task.result, self.player.position if self.player.playing else seconds)
            else:
                self.status.setText(task.error)
                self._stopped()
        self.render_task = self._start(lambda task: self.render_request(request, task.isInterruptionRequested), ready)

    def _begin(self, samples: np.ndarray, seconds: float) -> None:
        self.status.clear()
        self.play_button.setText("Stop")
        self.seek.setRange(0, round(len(samples) / synth.RATE * 1000))
        self.player.play(samples, seconds)

    def _key_pressed(self, key: int) -> None:
        self._play((INSTRUMENTS, self.current()[1], key))

    def _play_zone(self, item: QTreeWidgetItem, column: int) -> None:
        instrument = self.audio.music_bank.instruments[self.current()[1]]
        if instrument is not None:
            keymap = instrument.sounds[item.data(0, ID_ROLE)].keymap
            self._key_pressed(min(max(keymap.key_base, keymap.key_min), keymap.key_max))

    def _show_time(self, seconds: float) -> None:
        self.time.setText(f"{clock(seconds)} / {clock(self.player.duration)}")

    def _moved(self, seconds: float) -> None:
        if not self.seek.isSliderDown():
            self.seek.setValue(round(seconds * 1000))
            self._show_time(seconds)

    def _sought(self) -> None:
        if len(self.player.samples) and self._played is not None and self._played[:2] == self.current():
            self._begin(self.player.samples, self.seek.value() / 1000)

    def _stopped(self) -> None:
        if self.render_task is None:
            self.play_button.setText("Play")
        if not self.seek.isSliderDown():
            self.seek.setValue(0)
            self._show_time(0)

    # Background work

    def _start(self, work: Callable[[AudioTask], object], done: Callable[[AudioTask], None]) -> AudioTask:
        task = AudioTask(work, self)
        self.tasks.add(task)

        def finished() -> None:
            self.tasks.discard(task)
            if not task.was_cancelled:
                done(task)
            task.deleteLater()
        task.finished.connect(finished)
        task.start()
        return task

    def _cancel_render(self) -> None:
        if self.render_task is not None:
            self.render_task.requestInterruption()
            self.render_task = None
            self.status.clear()
            self.play_button.setText("Play")

    def shutdown(self) -> None:
        """Stops sound and background work; call before the window goes away."""
        self.player.stop()
        self.render_task = None
        for task in list(self.tasks):
            task.requestInterruption()
        for task in list(self.tasks):
            task.wait()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._cancel_render()
        self.player.stop()
        super().closeEvent(event)

    def reject(self) -> None:
        self.close()

    # Export

    def _names(self) -> tuple[int, str]:
        tab, index = self.current()
        name = song_name(self.audio, index) if tab == SONGS else f"Instrument {index}" if tab == INSTRUMENTS else (
            self.audio.effect_names[index] if tab == EFFECTS else self.audio.sound_names[index - 1])
        return index, name

    def _ask_file(self, suffix: str, kind: str) -> Path | None:
        path, _ = QFileDialog.getSaveFileName(self, f"Export {kind}", str(self.last_folder / file_name(*self._names(), suffix)),
                                              f"{kind} (*{suffix})")
        if not path:
            return None
        target = Path(path)
        if target.suffix.lower() != suffix:
            target = target.with_name(target.name + suffix)
        self.last_folder = target.parent
        return target

    def _write(self, path: Path, make: Callable[[AudioTask], bytes]) -> None:
        def work(task: AudioTask) -> object:
            path.write_bytes(make(task))
            return path

        def done(task: AudioTask) -> None:
            if task.error:
                self._export_failed(task.error)
            else:
                self.status.setText(f"Saved {path}")
        self.status.setText("Exporting…")
        self._start(work, done)

    def _export_failed(self, details: str) -> None:
        self.status.setText("Export failed")
        box = QMessageBox(QMessageBox.Icon.Warning, "Export failed", "The files could not be saved. Check that the folder is "
                          "writable and has free space.", QMessageBox.StandardButton.Ok, self)
        box.setDetailedText(details)
        box.exec()

    def export_wav(self) -> None:
        tab, index = self.current()
        if index < 0 or (tab == EFFECTS and not self.audio.effects[index].sound):
            return
        path = self._ask_file(".wav", "WAV audio")
        if path is not None:
            request = self.request()
            self._write(path, lambda _: synth.wav_bytes(self.render_request(request)))

    def export_midi(self) -> None:
        index, name = self._names()
        path = self._ask_file(".mid", "MIDI file") if index >= 0 else None
        if path is not None:
            audio = self.audio
            self._write(path, lambda _: sequence.to_midi(audio.songs[index], audio.song_settings[index], audio.music_bank, name))

    def export_sample(self) -> None:
        index = self.current()[1]
        path = self._ask_file(".wav", "WAV audio") if index > 0 else None
        if path is not None:
            self._write(path, lambda _: synth.sample_wav(self.audio.sounds[index - 1], effect=True))

    def _new_folder(self, title: str, name: str) -> Path | None:
        """A folder of its own inside the chosen one, so nothing there is overwritten."""
        chosen = QFileDialog.getExistingDirectory(self, title, str(self.last_folder))
        if not chosen:
            return None
        self.last_folder = Path(chosen)
        target, number = self.last_folder / name, 2
        while target.exists():
            target, number = self.last_folder / f"{name} {number}", number + 1
        return target

    def export_samples(self) -> None:
        index = self.current()[1]
        instrument = self.audio.music_bank.instruments[index] if index >= 0 else None
        folder = self._new_folder("Export the instrument's samples", f"DKR instrument {index}") if instrument else None
        if folder is None or instrument is None:
            return
        try:
            folder.mkdir()
            for zone, sound in enumerate(instrument.sounds):
                keys = f"keys {sound.keymap.key_min}-{sound.keymap.key_max}"
                (folder / file_name(zone, keys, ".wav")).write_bytes(synth.sample_wav(sound))
        except OSError as error:
            self._export_failed(str(error))
            return
        self.status.setText(f"Saved {len(instrument.sounds)} samples in {folder}")

    def _export_all_clicked(self) -> None:
        if self.export_task is not None:
            self.export_task.requestInterruption()
            self.export_button.setEnabled(False)
            return
        folder = self._new_folder("Export all audio", "DKR audio")
        if folder is not None:
            self.export_everything(folder)

    def export_everything(self, folder: Path) -> None:
        audio = self.audio

        def work(task: AudioTask) -> object:
            return export_all(audio, folder, progress=task.progress.emit, cancelled=task.isInterruptionRequested)
        self.progress.setValue(0)
        self.progress.show()
        self.export_button.setText("Cancel export")
        self.status.setText(f"Exporting to {folder}")
        task = self.export_task = self._start(work, lambda _: None)
        task.progress.connect(self._export_progress)
        task.finished.connect(lambda: self._export_finished(task, folder))

    def _export_progress(self, done: int, total: int) -> None:
        self.progress.setMaximum(total)
        self.progress.setValue(done)

    def _export_finished(self, task: AudioTask, folder: Path) -> None:
        self.export_task = None
        self.progress.hide()
        self.export_button.setEnabled(True)
        self.export_button.setText("Export everything…")
        if task.was_cancelled:
            self.status.setText(f"Export cancelled. Files made so far are in {folder}")
        elif task.error:
            self._export_failed(task.error)
        else:
            self.status.setText(f"Saved {task.result:,} files in {folder}")
