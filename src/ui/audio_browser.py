"""Audio Browser: listen to, change and export the game's songs, instruments and sounds.

Every change goes through EditSession.set_audio as one undo step, and the lists are rebuilt from the result.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import logging
from pathlib import Path

import numpy as np
from PySide6.QtCore import QRectF, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QMouseEvent, QPainter, QPaintEvent, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSlider, QSpinBox, QSplitter,
    QScrollArea, QStackedWidget, QStyle, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from src.core import audio_edit as edit
from src.core import audio_encode as encode
from src.core import audio_midi as midi
from src.core import audio_sequence as sequence
from src.core import audio_synth as synth
from src.core.audio_bank import RAW16, AudioData, Sound, Wave
from src.core.audio_export import export_all, file_name, song_name
from src.core.editing import EditSession
from src.core.misc_tables import CHARACTERS
from src.ui.audio_editor import EngineTable, Field, Fields, MidiDialog, ReverbDialog, SampleDialog, ask_level, key_name, refuse
from src.ui.audio_player import AudioPlayer

LOGGER = logging.getLogger(__name__)
ID_ROLE = int(Qt.ItemDataRole.UserRole)
SONGS, INSTRUMENTS, EFFECTS, SOUNDS, ENGINES = range(5)
VEHICLES = ("Car", "Hovercraft", "Plane")
HUB_SONG = 20  # Placed objects in Central Area fade this song's channels (objects.c).
MUTED = "color: #94a3b8;"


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
    index: int = -1


MILLISECONDS = 60_000
TIMES = (
    Field("attack", "Fade in", 0, MILLISECONDS, " ms", "Time to reach the start volume"),
    Field("attack_volume", "Start volume", tip="Volume after the fade in"),
    Field("decay", "Change over", -1, 2_000_000, " ms", "Time to go from the start volume to the end volume", special="Holds"),
    Field("decay_volume", "End volume", tip="Volume it settles at"),
    Field("release", "Fade out", 0, MILLISECONDS, " ms", "Time to fade once the note ends"))
SONG_FIELDS = (
    Field("volume", "Volume"),
    Field("tempo", "Tempo", 0, 255, " BPM", "Speed at the start. The song's own tempo marks replace it.", special="From the song"),
    Field("reverb", "Reverb", kind="check", tip="Lets the song's reverb amounts be heard"))
INSTRUMENT_FIELDS = (
    Field("volume", "Volume"), Field("pan", "Pan", tip="0 is left, 64 the middle, 127 right"),
    Field("bend_range", "Bend range", 0, 2400, " cents", "How far a full pitch bend goes; 200 is two semitones"),
    Field("priority", "Priority", tip="Higher values keep their notes when too many sound at once"))
ZONE_FIELDS = (
    Field("key_min", "Lowest key", kind="note"), Field("key_max", "Highest key", kind="note"),
    Field("key_base", "Recorded at", kind="note", tip="The key that plays the sample at its own speed"),
    Field("detune", "Tuning", -128, 127, " cents", "Raises or lowers the sample"),
    Field("volume", "Volume"), Field("pan", "Pan", tip="0 is left, 64 the middle, 127 right"), *TIMES)
EFFECT_FIELDS = (
    Field("sound", "Sound", 0, 1023, kind="named", tip="The stored sound this effect plays. 0 plays nothing."),
    Field("volume", "Volume"), Field("min_volume", "Lowest volume", tip="Volume at the edge of its range"),
    Field("pitch", "Pitch", 0, 255, "%"), Field("range", "Range", 0, 65535, " units", "How far away it can be heard"),
    Field("priority", "Priority", 0, 255))
SOUND_FIELDS = (
    Field("volume", "Volume"), Field("semitones", "Pitch", -60, 67, " semitones"),
    Field("next_sound", "Also starts", 0, 1023, kind="named", tip="Another sound that starts with this one"),
    Field("delay", "Starts after", 0, 8500, " ms", "Wait before this sound starts, in steps of 33 ms"), *TIMES)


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


def level_mixes(levels: list[LevelMusic]) -> dict[tuple[int, int], list[str]]:
    """Level names by the (channels, voices) they play a song with."""
    mixes: dict[tuple[int, int], list[str]] = {}
    for level in levels:
        mixes.setdefault((level.channels, level.voices), []).append(level.name)
    return mixes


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
    data_changed = Signal()
    history_requested = Signal(bool)  # True to redo.

    def __init__(self, session: EditSession, levels: Callable[[], list[LevelMusic]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("audioBrowser")
        self.setWindowTitle("Audio Browser")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setMinimumSize(980, 560)
        self.resize(1180, 820)
        self.session, self.levels = session, levels
        self.audio: AudioData = session.audio
        self.stock: AudioData = session.stock_audio
        self.revision = session.audio_revision
        self._shown_levels: list[LevelMusic] = []
        self.info_cache: dict[bytes, sequence.SongInfo] = {}
        self.instrument_users: dict[int, list[int]] = {}
        self.rows: tuple[dict[int, NumberItem], ...] = ({}, {}, {}, {}, {})
        self.waves = synth.Waves()
        self.infos: tuple[sequence.SongInfo, ...] = ()
        self.tasks: set[AudioTask] = set()
        self.render_task: AudioTask | None = None
        self.export_task: AudioTask | None = None
        self.encode_task: AudioTask | None = None
        self.last_folder = Path.home()
        self._loading = False
        self._shown_song = self._shown_instrument = -1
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
        split.setSizes([600, 540])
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
        for keys, redo in ((QKeySequence.StandardKey.Undo, False), (QKeySequence.StandardKey.Redo, True)):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.activated.connect(lambda redo=redo: self._history(redo))
        self._load_infos()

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
            ("Sounds", ("ID", "Name", "Length", "Used by")),
            ("Engines", ("ID", "Vehicle", "Character", "Sounds")))]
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
            stretch = name in ("Song", "Name", "Character") or (title == "Instruments" and name == "Used by")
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
        for page in (self._song_page(), self._instrument_page(), self._effect_page(), self._sound_page(), self._engine_page()):
            self.pages.addWidget(page)
        layout.addWidget(self.title)
        layout.addWidget(self.facts)
        scroll = QScrollArea(panel)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.pages)
        layout.addWidget(scroll, 1)
        return panel

    @staticmethod
    def _page() -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(8)
        return page, layout

    def _button(self, text: str, action: Callable[[], None], tip: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setAutoDefault(False)
        button.setToolTip(tip)
        button.clicked.connect(lambda: action())
        return button

    def _buttons(self, layout: QVBoxLayout, *buttons: QPushButton) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        for button in buttons:
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)

    def _heading(self, text: str) -> QLabel:
        label = QLabel(text, self)
        label.setStyleSheet("font-weight: 600;")
        return label

    def _song_page(self) -> QWidget:
        page, layout = self._page()
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        self.mix = QComboBox(page)
        self.mix.setAccessibleName("Channel mix")
        self.mix.setToolTip("Levels limit how many notes sound at once, usually to 18, and some switch channels off. "
                            "The other choice plays the song without the level's settings.")
        self.mix.currentIndexChanged.connect(self._mix_chosen)
        self.passes = QSpinBox(page)
        self.passes.setRange(1, 10)
        self.passes.setMaximumWidth(90)
        self.passes.setToolTip("How often the repeating part plays before fading out")
        self.passes.valueChanged.connect(lambda *_: None if self._loading else self.mix_timer.start())
        form.addRow("Play", self.mix)
        self.mix_label = form.labelForField(self.mix)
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
        self.song_fields = Fields(SONG_FIELDS, page, columns=3)
        self.song_fields.edited.connect(self._song_edited)
        layout.addWidget(self.song_fields)
        self.song_revert = self._button("Revert", self.revert, "Go back to the original song")
        self._buttons(layout, self._button("Import MIDI…", self.import_midi, "Turn a MIDI file into a new song, or replace this one"),
                      self._button("Use in a level…", self.use_in_level, "Make this song a level's music"),
                      self._button("Reverb…", self.edit_reverb, "Change the reverb that all songs share"), self.song_revert)
        self._buttons(layout, self._button("Export WAV…", self.export_wav, "Save the song as it plays here, with the chosen channels"),
                      self._button("Export MIDI…", self.export_midi, "Save the notes once through. Program numbers are the game's own "
                                   "instruments, not General MIDI. Import MIDI recognises the file."))
        return page

    def _instrument_page(self) -> QWidget:
        page, layout = self._page()
        self.keyboard = Keyboard(page)
        self.keyboard.pressed.connect(self._key_pressed)
        layout.addWidget(self.keyboard)
        self.instrument_fields = Fields(INSTRUMENT_FIELDS, page)
        self.instrument_fields.edited.connect(self._instrument_edited)
        layout.addWidget(self.instrument_fields)
        layout.addWidget(self._heading("Samples"))
        self.zones = QTreeWidget(page)
        self.zones.setAccessibleName("Instrument samples")
        self.zones.setHeaderLabels(["Keys", "Recorded at", "Length", "Loops"])
        self.zones.setRootIsDecorated(False)
        self.zones.setAlternatingRowColors(True)
        self.zones.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.zones.setToolTip("Double-click to play this sample at the key it was recorded at")
        self.zones.itemDoubleClicked.connect(self._play_zone)
        self.zones.setMinimumHeight(130)
        self.zones.currentItemChanged.connect(self._zone_chosen)
        layout.addWidget(self.zones, 1)
        self.zone_fields = Fields(ZONE_FIELDS, page)
        self.zone_fields.edited.connect(self._zone_edited)
        layout.addWidget(self.zone_fields)
        self.remove_zone = self._button("Remove", self.remove_sample, "Remove the selected sample")
        self._buttons(layout, self._button("Replace with WAV…", self.replace_sample, "Use your own recording for the selected sample"),
                      self._button("Add WAV…", self.add_sample, "Give the upper half of the selected sample's keys to a new recording"),
                      self.remove_zone)
        self.instrument_revert = self._button("Revert", self.revert, "Go back to the original instrument")
        self._buttons(layout, self._button("New instrument…", self.new_instrument, "Make an instrument from a WAV file in an unused slot"),
                      self._button("Export samples…", self.export_samples,
                                   "Save the instrument's samples as WAV files with their key and loop points"), self.instrument_revert)
        return page

    def _sound_label(self, number: int) -> str:
        return self.audio.sound_names[number - 1] if 0 < number <= len(self.audio.sounds) else "None" if not number else "does not exist"

    def _effect_page(self) -> QWidget:
        page, layout = self._page()
        self.effect_fields = Fields(EFFECT_FIELDS, page, describe=self._sound_label)
        self.effect_fields.edited.connect(self._effect_edited)
        layout.addWidget(self.effect_fields)
        self.open_sound = self._button("Open its sound", self._open_effect_sound, "Show the stored sound this effect plays")
        self.effect_revert = self._button("Revert", self.revert, "Go back to the original effect")
        self._buttons(layout, self._button("Replace with WAV…", self.replace_effect, "Use your own recording for this effect only. Other "
                                           "effects that share its sound keep the old one."),
                      self._button("New effect…", self.new_effect, "Add an effect ID that plays a WAV file"))
        self._buttons(layout, self.open_sound, self._button("Export WAV…", self.export_wav, "Save the effect as it plays here"),
                      self.effect_revert)
        layout.addStretch(1)
        return page

    def _sound_page(self) -> QWidget:
        page, layout = self._page()
        self.sound_fields = Fields(SOUND_FIELDS, page, describe=self._sound_label)
        self.sound_fields.edited.connect(self._sound_edited)
        layout.addWidget(self.sound_fields)
        self.sound_revert = self._button("Revert", self.revert, "Go back to the original sound")
        self._buttons(layout, self._button("Replace with WAV…", self.replace_sound, "Use your own recording everywhere this sound plays"),
                      self._button("New sound…", self.new_sound, "Add a stored sound from a WAV file"), self.sound_revert)
        self._buttons(layout, self._button("Export WAV…", self.export_wav, "Save the sound as it plays here"),
                      self._button("Export raw sample…", self.export_sample,
                                   "Save the stored sample without its volume, pitch and reverb, with its loop points"))
        layout.addStretch(1)
        return page

    def _engine_page(self) -> QWidget:
        page, layout = self._page()
        self.engine_table = EngineTable(page)
        self.engine_table.edited.connect(self._engine_edited)
        layout.addWidget(self.engine_table, 1)
        self.engine_revert = self._button("Revert", self.revert, "Go back to the original engine sounds")
        self._buttons(layout, self.engine_revert)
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
        """Rows are changed in place: an edit can be applied while Qt is still moving to another row."""
        item = self.rows[tab].get(index)
        if item is None:
            item = self.rows[tab][index] = NumberItem()
            item.setData(0, ID_ROLE, index)
            self.trees[tab].addTopLevelItem(item)
        self._seen.add((tab, index))
        changed = self._changed_entry(tab, index)
        font = item.font(0)
        font.setBold(changed)
        for column, value in enumerate(values):
            item.setText(column, str(value))
            item.setFont(column, font)
            if isinstance(value, (int, float)):
                item.setData(column, ID_ROLE + 1, value)
        item.setToolTip(0, "Changed in this project" if changed else "")
        return item

    def _changed_entry(self, tab: int, index: int) -> bool:
        now, before = self.audio, self.stock
        if tab == SONGS:
            return index >= len(before.songs) or (now.songs[index] is not before.songs[index] and now.songs[index] != before.songs[index]
                                                  or now.song_settings[index] != before.song_settings[index])
        old, new = ((before.music_bank.instruments, now.music_bank.instruments), (before.effects, now.effects),
                    (("", *before.sounds), ("", *now.sounds)), (before.engine_rows, now.engine_rows))[tab - 1]
        return index >= len(old) or (new[index] is not old[index] and new[index] != old[index])

    def _fill_lists(self) -> None:
        audio = self.audio
        for tree in self.trees:
            tree.setSortingEnabled(False)
        self._seen: set[tuple[int, int]] = set()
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
        for index, engine in enumerate(audio.engines):
            names = ", ".join(dict.fromkeys(self._sound_label(sound) for sound in engine.sounds if sound))
            self._row(ENGINES, index, (index, VEHICLES[engine.vehicle], CHARACTERS[engine.character], names or "None"))
        for tab, rows in enumerate(self.rows):
            for index in [index for index in rows if (tab, index) not in self._seen]:
                self.trees[tab].takeTopLevelItem(self.trees[tab].indexOfTopLevelItem(rows.pop(index)))
        for tree in self.trees:
            if tree.header().sortIndicatorSection() < 0 or not tree.property("sorted"):
                tree.setProperty("sorted", True)
                tree.sortItems(0, Qt.SortOrder.AscendingOrder)
            tree.setSortingEnabled(True)
        self._filter()

    def _load_infos(self) -> None:
        """Reads new songs in the background; the rest are remembered."""
        songs = tuple(song for song in dict.fromkeys(self.audio.songs) if song not in self.info_cache)
        if songs:
            self._start(lambda _: {song: sequence.song_info(song) for song in songs}, self._infos_ready)
        else:
            self._show_infos()

    def _infos_ready(self, task: AudioTask) -> None:
        if not isinstance(task.result, dict):
            self.status.setText("Some songs could not be read." if task.error else "")
            return
        self.info_cache.update(task.result)
        if all(song in self.info_cache for song in self.audio.songs):
            self._show_infos()

    def _show_infos(self) -> None:
        self.infos = tuple(self.info_cache[song] for song in self.audio.songs)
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
        noun = ("songs", "instruments", "sound effects", "sounds", "engines")[tab]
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
                self.tabs.setCurrentIndex(tab)  # Filters this list, so look at the row after it.
                if item.isHidden():
                    self.search.clear()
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
        for row in range(self.mix.count()):
            if tuple(self.mix.itemData(row)) == (level.channels, level.voices):
                self.mix.setCurrentIndex(row)
                break

    def _tab_changed(self, tab: int) -> None:
        self.pages.setCurrentIndex(tab)
        self._filter()
        self._selection_changed()

    def _selection_changed(self, *_: object) -> None:
        if self.sender() in self.trees and self.sender() is not self.trees[self.tabs.currentIndex()]:
            return
        if self._loading:
            return
        self.flush_edits()  # They belong to the entry selected before.
        self._cancel_render()
        self.player.stop()
        self.seek.setRange(0, 0)
        self.time.setText("0:00 / 0:00")
        self._show_selected()

    # Details

    def _show_selected(self) -> None:
        tab, index = self.current()
        self.play_button.setEnabled(index >= 0 and tab != ENGINES)
        if index < 0:
            self.title.clear()
            self.facts.clear()
            return
        (self._show_song, self._show_instrument, self._show_effect, self._show_sound, self._show_engine)[tab](index)

    def _show_song(self, index: int) -> None:
        audio, settings = self.audio, self.audio.song_settings[index]
        self.title.setText(f"{index} · {song_name(audio, index)}")
        self._shown_levels = list(self.levels())
        levels = [level for level in self._shown_levels if level.song == index]
        lines = []
        self.song_fields.show_values(index if index else None, {"volume": settings.volume, "tempo": settings.tempo, "reverb": settings.reverb})
        added = index >= len(self.stock.songs)
        self.song_revert.setText("Remove" if added else "Revert")
        self.song_revert.setToolTip("Remove this added song. Songs are removed from the end." if added else "Go back to the original song")
        self.song_revert.setEnabled(self._changed_entry(SONGS, index) and (not added or index == len(self.audio.songs) - 1))
        if index < len(self.infos):
            used = {channel for channel, _ in self.infos[index].programs}
            for level in levels:
                silent = [str(channel + 1) for channel in sorted(used) if not level.channels >> channel & 1]
                if silent and index in self.audio.renamed:
                    lines.append(f"{level.name} switches off channel{'s' if len(silent) > 1 else ''} {', '.join(silent)}. Use in a level turns them on.")
            if index == HUB_SONG and index in self.audio.renamed:
                lines.append("Central Area fades this song's channels as you drive. A new song ID avoids that.")
            info = self.infos[index]
            seconds = sequence.seconds(info, settings)
            start = sequence.seconds(info, settings, info.end - info.loop_length)
            lines.insert(0, f"{clock(seconds)} long, " + (f"repeats from {clock(start)}" if info.loops else "plays once")
                         + f", {info.notes:,} notes" if info.notes else "Silent")
        names = ", ".join(level.name for level in levels)
        lines.append(f"Levels: {names}" if names else "No level header uses this song")
        self.facts.setText("\n".join(lines))
        previous = self.mix.currentText() if self._shown_song == index and self.mix.count() > 1 else ""
        self._loading = True
        self.mix.clear()
        # What the game plays comes first, so it is what Play does unless something else is chosen.
        for mix, names_with_it in level_mixes(levels).items():
            others = f" and {len(names_with_it) - 1} more" if len(names_with_it) > 1 else ""
            self.mix.addItem(f"As in {names_with_it[0]}{others}", mix)
        self.mix.addItem("All channels, no level limits", (0xFFFF, synth.MUSIC_VOICES))
        self.mix.setVisible(bool(levels))
        self.mix_label.setVisible(bool(levels))
        self.mix.setCurrentIndex(max(self.mix.findText(previous), 0))
        self.passes.setEnabled(index >= len(self.infos) or self.infos[index].loops)
        self._loading = False
        self._shown_song = index
        self._show_channels()

    def _show_channels(self) -> None:
        self._loading = True
        self.channels.clear()
        mask = (self.mix.currentData() or (0xFFFF, 0))[0]
        if 0 <= self._shown_song < len(self.infos):
            for channel, programs in self.infos[self._shown_song].programs:
                item = QTreeWidgetItem([str(channel + 1), ", ".join(map(str, programs))])
                item.setData(0, ID_ROLE, channel)
                item.setData(1, ID_ROLE, programs[0])
                item.setCheckState(0, Qt.CheckState.Checked if mask >> channel & 1 else Qt.CheckState.Unchecked)
                self.channels.addTopLevelItem(item)
        self._loading = False

    def _show_instrument(self, index: int) -> None:
        instrument = self.audio.music_bank.instruments[index]
        assert instrument is not None
        self.title.setText(f"Instrument {index}")
        used = self.instrument_users.get(index, [])
        names = ", ".join(song_name(self.audio, song) for song in used[:6])
        more = f" and {len(used) - 6} more" if len(used) > 6 else ""
        self.facts.setText(f"Changes are heard in: {names}{more}" if used else "Not used by any song")
        self.instrument_fields.show_values(index, {key: getattr(instrument, key) for key in ("volume", "pan", "bend_range", "priority")})
        self.instrument_revert.setEnabled(self._changed_entry(INSTRUMENTS, index))
        zone_row = max(self.zones.indexOfTopLevelItem(self.zones.currentItem()), 0) if self._shown_instrument == index else 0
        self._shown_instrument = index
        self.zones.blockSignals(True)
        self.keyboard.set_available(frozenset(key for key in range(128) if instrument.sound_for(key, 110)))
        self.play_button.setEnabled(bool(self.keyboard.available))
        while self.zones.topLevelItemCount() > len(instrument.sounds):
            self.zones.takeTopLevelItem(self.zones.topLevelItemCount() - 1)
        for zone, sound in enumerate(instrument.sounds):
            keymap = sound.keymap
            texts = (f"{key_name(keymap.key_min)} to {key_name(keymap.key_max)}",
                                    key_name(keymap.key_base) + (f" {keymap.detune:+d} cents" if keymap.detune else ""),
                                    short_time(sound.wave.length / synth.RATE), "Yes" if sound.wave.loop else "No")
            item = self.zones.topLevelItem(zone)
            if item is None:
                item = QTreeWidgetItem()
                item.setData(0, ID_ROLE, zone)
                self.zones.addTopLevelItem(item)
            for column, text in enumerate(texts):
                item.setText(column, text)
        self.zones.setCurrentItem(self.zones.topLevelItem(min(zone_row, len(instrument.sounds) - 1)))
        self.zones.blockSignals(False)
        self.remove_zone.setEnabled(len(instrument.sounds) > 1)
        self._zone_chosen()

    @staticmethod
    def _times(sound: Sound) -> dict[str, int]:
        e = sound.envelope
        return {"attack": round(e.attack / 1000), "attack_volume": e.attack_volume, "decay": -1 if e.decay < 0 else round(e.decay / 1000),
                "decay_volume": e.decay_volume, "release": round(e.release / 1000), "volume": sound.volume, "pan": sound.pan}

    def _zone_chosen(self, *_: object) -> None:
        self.zone_fields.flush()  # Can put the samples in another order.
        index, item = self._shown_instrument, self.zones.currentItem()
        instrument = self.audio.music_bank.instruments[index] if 0 <= index < len(self.audio.music_bank.instruments) else None
        if item is None or instrument is None:
            self.zone_fields.show_values(None, {})
            return
        zone = item.data(0, ID_ROLE)
        sound = instrument.sounds[zone]
        k = sound.keymap
        self.zone_fields.show_values((index, zone), {**self._times(sound), "key_min": k.key_min, "key_max": k.key_max,
                                                     "key_base": k.key_base, "detune": k.detune})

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
        self.effect_fields.show_values(index, {key: getattr(row, key) for key in self.effect_fields.widgets})
        added = index >= len(self.stock.effects)
        self.effect_revert.setText("Remove" if added else "Revert")
        self.effect_revert.setEnabled(self._changed_entry(EFFECTS, index) and (not added or index == len(self.audio.effects) - 1))
        self.play_button.setEnabled(bool(row.sound))
        if not row.sound:
            self.facts.setText("This ID plays nothing.")
            return
        self.facts.setText(self._sound_facts(self.audio.sounds[row.sound - 1]))

    def _show_sound(self, number: int) -> None:
        sound = self.audio.sounds[number - 1]
        self.title.setText(f"{number} · {self.audio.sound_names[number - 1]}")
        self.sound_fields.show_values(number, {**self._times(sound), "semitones": sound.keymap.key_base - 60, "next_sound": sound.next_sound,
                                               "delay": round(sound.keymap.velocity_max * edit.DELAY_STEP)})
        added = number > len(self.stock.sounds)
        self.sound_revert.setText("Remove" if added else "Revert")
        self.sound_revert.setEnabled(self._changed_entry(SOUNDS, number) and (not added or number == len(self.audio.sounds)))
        uses = self.sound_users.get(number, [])
        more = f" and {len(uses) - 8} more" if len(uses) > 8 else ""
        self.facts.setText(self._sound_facts(sound) + "\n" + (f"Used by {', '.join(uses[:8])}{more}" if uses else "Not used by any table"))

    def _show_engine(self, index: int) -> None:
        engine = self.audio.engines[index]
        self.title.setText(f"{VEHICLES[engine.vehicle]} · {CHARACTERS[engine.character]}")
        self.facts.setText("Engine sounds change with speed between five points. Test these in the game; they cannot be played here.")
        self.engine_table.show_engine(index, self.audio.engine_rows[index], self.audio.sound_names)
        self.engine_revert.setEnabled(self._changed_entry(ENGINES, index))

    # Changes

    def flush_edits(self) -> None:
        """Applies values that were typed a moment ago."""
        for fields in (self.song_fields, self.instrument_fields, self.zone_fields, self.effect_fields, self.sound_fields):
            fields.flush()

    @property
    def importing(self) -> bool:
        """A sample is being compressed for an entry an undo could remove."""
        return self.encode_task is not None

    def _history(self, redo: bool) -> None:
        self.flush_edits()
        self.history_requested.emit(redo)

    def refresh(self) -> None:
        """Shows the session's audio again after an edit, undo or redo."""
        if self.session.audio_revision == self.revision:
            if self.current()[0] == SONGS and self.levels() != self._shown_levels:  # A level header was edited.
                self._show_selected()
            return
        self.revision = self.session.audio_revision
        self._cancel_render()
        self.player.stop()
        self._played = None
        self.audio = self.session.audio
        chosen = [item.data(0, ID_ROLE) if (item := tree.currentItem()) is not None else -1 for tree in self.trees]
        places = [tree.verticalScrollBar().value() for tree in self.trees]
        self._loading = True
        self._fill_lists()
        for tree, index, place in zip(self.trees, chosen, places):
            rows = [tree.topLevelItem(row) for row in range(tree.topLevelItemCount())]
            if rows:
                tree.setCurrentItem(next((item for item in rows if item.data(0, ID_ROLE) == index), rows[-1]))
            tree.verticalScrollBar().setValue(place)
        self._loading = False
        self.infos = ()
        self._load_infos()
        self._show_selected()

    def apply(self, make: Callable[[AudioData], AudioData], label: str) -> bool:
        """One undoable change to the current audio."""
        try:
            changed = self.session.set_audio(make(self.session.audio), label)
        except ValueError as error:
            refuse(self, "Audio not changed", error)
            self._show_selected()
            return False
        self.refresh()
        if changed:
            before, after = self.session.audio_memory()
            growth = after.total - before.total
            self.status.setText(f"{label}. Audio memory {growth / 1024:+.1f} KiB of {edit.MEMORY_LIMIT // 1024} KiB allowed.")
            self.data_changed.emit()
        return changed

    def _song_edited(self, index: int, changes: dict[str, int]) -> None:
        def make(audio: AudioData) -> AudioData:
            now = audio.song_settings[index]
            return edit.set_song_settings(audio, index, replace(now, volume=changes.get("volume", now.volume),
                                          tempo=changes.get("tempo", now.tempo), reverb=bool(changes.get("reverb", now.reverb))))
        self.apply(make, "Change song settings")

    def _instrument_edited(self, index: int, changes: dict[str, int]) -> None:
        def make(audio: AudioData) -> AudioData:
            instrument = audio.music_bank.instruments[index]
            assert instrument is not None
            return edit.set_instrument(audio, index, replace(instrument, **changes))  # type: ignore[arg-type]
        self.apply(make, "Change instrument")

    def _zone_edited(self, target: tuple[int, int], changes: dict[str, int]) -> None:
        index, zone = target

        def make(audio: AudioData) -> AudioData:
            instrument = audio.music_bank.instruments[index]
            assert instrument is not None
            return edit.set_instrument(audio, index, edit.set_zone(instrument, zone, edit.change_sound(instrument.sounds[zone], changes)))
        self.apply(make, "Change sample settings")

    def _effect_edited(self, index: int, changes: dict[str, int]) -> None:
        def make(audio: AudioData) -> AudioData:
            row = replace(audio.effects[index], **changes)
            if changes.get("sound") and not row.pitch and "pitch" not in changes:
                row = replace(row, pitch=100)  # An empty effect has no pitch, which a playing one needs.
            return edit.set_effect(audio, index, row)
        self.apply(make, "Change sound effect")

    def _sound_edited(self, number: int, changes: dict[str, int]) -> None:
        self.apply(lambda audio: edit.set_sound(audio, number, edit.change_sound(audio.sounds[number - 1], changes)), "Change sound")

    def _engine_edited(self, index: int, raw: bytes) -> None:
        self.apply(lambda audio: edit.set_engine(audio, index, raw), "Change engine sounds")

    def revert(self) -> None:
        """Back to the original entry, or removes an added one."""
        self.flush_edits()
        tab, index = self.current()
        stock = self.stock

        def make(audio: AudioData) -> AudioData:
            if tab == SONGS:
                return edit.revert_song(audio, stock, index) if index < len(stock.songs) else edit.drop_song(audio)
            if tab == INSTRUMENTS:
                return edit.set_instrument(audio, index, stock.music_bank.instruments[index])
            if tab == EFFECTS:
                return edit.set_effect(audio, index, stock.effects[index], stock.effect_names[index]) if index < len(
                    stock.effects) else edit.drop_effect(audio)
            if tab == SOUNDS:
                return edit.set_sound(audio, index, stock.sounds[index - 1], stock.sound_names[index - 1]) if index <= len(
                    stock.sounds) else edit.drop_sound(audio)
            return edit.set_engine(audio, index, stock.engine_rows[index])
        self.apply(make, "Revert audio")

    def _ask_open(self, title: str, kinds: str) -> Path | None:
        path, _ = QFileDialog.getOpenFileName(self, title, str(self.last_folder), kinds)
        if not path:
            return None
        self.last_folder = Path(path).parent
        return Path(path)

    def _import_wav(self, title: str, instrument: bool, use: Callable[[Wave, encode.Prepared, float, str], None]) -> None:
        """Asks for a WAV file and its settings, encodes it in the background, then calls `use`."""
        self.flush_edits()
        path = self._ask_open(title, "WAV audio (*.wav)")
        if path is None:
            return
        try:
            wav = encode.read_wav(path.read_bytes())
        except (OSError, ValueError) as error:
            refuse(self, "Cannot import this file", error)
            return
        dialog = SampleDialog(wav, path.name, self._play_samples, self, instrument=instrument)
        accepted = dialog.exec()
        prepared, key = dialog.prepared, dialog.recorded_key
        dialog.deleteLater()
        self.player.stop()
        if accepted and prepared is not None:
            self.encode(prepared, lambda wave: use(wave, prepared, key, path.stem))

    def encode(self, prepared: encode.Prepared, use: Callable[[Wave], None]) -> None:
        self.status.setText("Compressing the sample…")
        self.pages.setEnabled(False)
        self.progress.show()

        def done(task: AudioTask) -> None:
            wanted = self.encode_task is task
            if wanted:
                self.encode_task = None
            if self.encode_task is None:
                self.progress.setVisible(self.export_task is not None)
                self.pages.setEnabled(True)
            if not wanted:  # The window was closed meanwhile.
                return
            if isinstance(task.result, Wave):
                self.status.clear()
                use(task.result)
            else:
                self.status.setText("Import failed" if task.error else "")

        def work(task: AudioTask) -> object:
            try:
                return encode.make_wave(prepared, progress=task.progress.emit, cancelled=task.isInterruptionRequested)
            except InterruptedError:
                raise synth.Cancelled from None
        task = self.encode_task = self._start(work, done, when_cancelled=True)
        task.progress.connect(self._export_progress)

    def _cancel_encode(self) -> None:
        """Drops an import, also one that is finished but not stored yet."""
        if self.encode_task is not None:
            self.encode_task.requestInterruption()
            self.encode_task = None
            self.status.clear()

    def _play_samples(self, samples: np.ndarray) -> None:
        self._cancel_render()
        self._played = None
        self._begin(samples, 0.0)

    def _target_zone(self) -> tuple[int, int]:
        item = self.zones.currentItem()
        return self.current()[1], item.data(0, ID_ROLE) if item is not None else 0

    def replace_sample(self) -> None:
        index, zone = self._target_zone()

        def use(wave: Wave, made: encode.Prepared, key: float, name: str) -> None:
            def make(audio: AudioData) -> AudioData:
                instrument = audio.music_bank.instruments[index]
                assert instrument is not None
                sound = edit.instrument_sound(wave, made.rate, key, instrument.sounds[zone])
                return edit.set_instrument(audio, index, edit.set_zone(instrument, zone, sound))
            if self.apply(make, f"Replace sample of instrument {index}"):
                self.play()
        self._import_wav("Replace the sample", True, use)

    def add_sample(self) -> None:
        index, zone = self._target_zone()

        def use(wave: Wave, made: encode.Prepared, key: float, name: str) -> None:
            def make(audio: AudioData) -> AudioData:
                instrument = audio.music_bank.instruments[index]
                assert instrument is not None
                return edit.set_instrument(audio, index, edit.add_zone(instrument, zone, edit.instrument_sound(wave, made.rate, key))[0])
            if self.apply(make, f"Add sample to instrument {index}"):
                self.play()
        self._import_wav("Add a sample", True, use)

    def remove_sample(self) -> None:
        self.flush_edits()
        index, zone = self._target_zone()

        def make(audio: AudioData) -> AudioData:
            instrument = audio.music_bank.instruments[index]
            assert instrument is not None
            return edit.set_instrument(audio, index, replace(instrument, sounds=instrument.sounds[:zone] + instrument.sounds[zone + 1:]))
        self.apply(make, f"Remove sample from instrument {index}")

    def new_instrument(self) -> None:
        def use(wave: Wave, made: encode.Prepared, key: float, name: str) -> None:
            slot = edit.free_instrument(self.session.audio)
            if slot < 0:
                refuse(self, "No free instrument", ValueError("All 128 instruments are in use. Replace the samples of one instead."))
                return
            sound = edit.instrument_sound(wave, made.rate, key)
            if self.apply(lambda audio: edit.set_instrument(audio, slot, edit.new_instrument(sound)), f"New instrument {slot}"):
                self.select(INSTRUMENTS, slot)
                self.play()
        self._import_wav("New instrument", True, use)

    def replace_sound(self) -> None:
        number = self.current()[1]

        def use(wave: Wave, made: encode.Prepared, key: float, name: str) -> None:
            if self.apply(lambda audio: edit.set_sound(audio, number, edit.effect_sound(wave, made.rate, audio.sounds[number - 1])),
                          f"Replace sound {number}"):
                self.play()
        self._import_wav("Replace the sound", False, use)

    def new_sound(self) -> None:
        def use(wave: Wave, made: encode.Prepared, key: float, name: str) -> None:
            number = len(self.session.audio.sounds) + 1
            if self.apply(lambda audio: edit.set_sound(audio, number, edit.effect_sound(wave, made.rate), name), f"New sound {number}"):
                self.select(SOUNDS, number)
                self.play()
        self._import_wav("New sound", False, use)

    def replace_effect(self) -> None:
        index = self.current()[1]

        def use(wave: Wave, made: encode.Prepared, key: float, name: str) -> None:
            def make(audio: AudioData) -> AudioData:
                row = audio.effects[index]
                if edit.sound_users(audio).get(row.sound, 0) == 1:
                    return edit.set_sound(audio, row.sound, edit.effect_sound(wave, made.rate, audio.sounds[row.sound - 1]))
                number = len(audio.sounds) + 1
                audio = edit.set_sound(audio, number, edit.effect_sound(wave, made.rate), name)
                return edit.set_effect(audio, index, replace(row, sound=number, volume=row.volume or 127, pitch=row.pitch or 100))
            if self.apply(make, f"Replace sound effect {index}"):
                self.play()
        self._import_wav("Replace the sound effect", False, use)

    def new_effect(self) -> None:
        def use(wave: Wave, made: encode.Prepared, key: float, name: str) -> None:
            index = len(self.session.audio.effects)

            def make(audio: AudioData) -> AudioData:
                number = len(audio.sounds) + 1
                audio = edit.set_sound(audio, number, edit.effect_sound(wave, made.rate), name)
                return edit.set_effect(audio, index, edit.new_effect(number), name)
            if self.apply(make, f"New sound effect {index}"):
                self.select(EFFECTS, index)
                self.play()
        self._import_wav("New sound effect", False, use)

    def import_midi(self) -> None:
        self.flush_edits()
        path = self._ask_open("Import MIDI", "MIDI files (*.mid *.midi *.rmi)")
        if path is None:
            return
        try:
            song = midi.read_midi(path.read_bytes())
        except (OSError, ValueError) as error:
            refuse(self, "Cannot import this file", error)
            return
        audio, current = self.session.audio, self.current()[1]
        targets = [(f"{index} · {song_name(audio, index)} (replace)", index) for index in range(1, len(audio.songs))]
        if len(audio.songs) < edit.MAX_SONGS:
            targets.insert(0, (f"New song {len(audio.songs)}", len(audio.songs)))
        # Replacing is preselected only for a song that was imported before.
        target = current if current in audio.renamed else len(audio.songs)
        users = {program: len(used) for program, used in self.instrument_users.items()}
        dialog = MidiDialog(song, audio, path.stem, targets, target, users, self._listen_to, self)
        accepted = dialog.exec()
        self._cancel_render()
        self.player.stop()
        if accepted and dialog.converted is not None:
            made, index, settings, name = dialog.converted, dialog.target.currentData(), dialog.settings, dialog.name.text()
            if self.apply(lambda now: edit.set_song(now, index, made.song, settings, name), f"Import song {index}"):
                self.select(SONGS, index)
        dialog.deleteLater()

    def _listen_to(self, audio: AudioData, index: int) -> None:
        """Plays a song that is not part of the project yet."""
        self._cancel_render()
        self.player.stop()
        self._played = None

        def ready(task: AudioTask) -> None:
            if task is self.render_task:
                self.render_task = None
                if isinstance(task.result, np.ndarray):
                    self._begin(task.result, 0.0)
        self.render_task = self._start(lambda task: synth.render_song(audio, index, voices=midi.LEVEL_VOICES, waves=self.waves,
                                                                      cancelled=task.isInterruptionRequested), ready)

    def use_in_level(self) -> None:
        self.flush_edits()
        index = self.current()[1]
        levels = [level for level in self.levels() if level.index >= 0]
        row = ask_level(self, [level.name for level in levels], next((level.name for level in levels if level.song == index), ""))
        if row < 0:
            return
        try:
            self.session.set_level_song(levels[row].index, index)
        except ValueError as error:
            refuse(self, "Level not changed", error)
            return
        self._show_selected()
        self.status.setText(f"{levels[row].name} now plays song {index}")
        self.data_changed.emit()

    def edit_reverb(self) -> None:
        self.flush_edits()
        dialog = ReverbDialog(self.session.audio.music_reverb, self.stock.music_reverb, self)
        if dialog.exec():
            values = dialog.values
            self.apply(lambda audio: replace(audio, music_reverb=values), "Change reverb")
        dialog.deleteLater()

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
        self.flush_edits()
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

    def _start(self, work: Callable[[AudioTask], object], done: Callable[[AudioTask], None], *,
               when_cancelled: bool = False) -> AudioTask:
        """`done` runs in the GUI thread; after a cancelled task only with `when_cancelled`."""
        task = AudioTask(work, self)
        self.tasks.add(task)

        def finished() -> None:
            self.tasks.discard(task)
            if when_cancelled or not task.was_cancelled:
                done(task)
            task.deleteLater()
        # Only one slot may listen: deleting the task here would drop a second one that is still queued.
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
        self._cancel_encode()
        for task in list(self.tasks):
            task.requestInterruption()
        for task in list(self.tasks):
            task.wait()

    def reject(self) -> None:
        """Esc and the close box (QDialog.closeEvent) both end here. Calling close() instead would leave the window open."""
        self.flush_edits()
        self._cancel_render()
        self._cancel_encode()
        self.player.stop()
        super().reject()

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
        mixes: dict[int, tuple[int, int]] = {}
        for level in self.levels():
            mixes.setdefault(level.song, (level.channels, level.voices))  # The same as Play uses.

        def work(task: AudioTask) -> object:
            return export_all(audio, folder, mixes=mixes, progress=task.progress.emit, cancelled=task.isInterruptionRequested)
        self.progress.setValue(0)
        self.progress.show()
        self.export_button.setText("Cancel export")
        self.status.setText(f"Exporting to {folder}")
        task = self.export_task = self._start(work, lambda task: self._export_finished(task, folder), when_cancelled=True)
        task.progress.connect(self._export_progress)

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
