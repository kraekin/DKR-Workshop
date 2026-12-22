"""Parts of the Audio Browser that change audio: value fields and the WAV, MIDI, engine and reverb windows."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
import math
import struct

import numpy as np
from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from src.core import audio_edit as edit
from src.core import audio_encode as encode
from src.core import audio_midi as midi
from src.core.audio_bank import AudioData, AudioError, SongSettings
from src.core.audio_synth import RATE

KEY_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
MUTED = "color: #94a3b8;"
Play = Callable[[np.ndarray], None]

GM_NAMES = (
    "Grand piano", "Bright piano", "Electric grand", "Honky-tonk", "Electric piano 1", "Electric piano 2", "Harpsichord", "Clavinet",
    "Celesta", "Glockenspiel", "Music box", "Vibraphone", "Marimba", "Xylophone", "Tubular bells", "Dulcimer",
    "Drawbar organ", "Percussive organ", "Rock organ", "Church organ", "Reed organ", "Accordion", "Harmonica", "Bandoneon",
    "Nylon guitar", "Steel guitar", "Jazz guitar", "Clean guitar", "Muted guitar", "Overdriven guitar", "Distorted guitar",
    "Guitar harmonics", "Acoustic bass", "Fingered bass", "Picked bass", "Fretless bass", "Slap bass 1", "Slap bass 2",
    "Synth bass 1", "Synth bass 2", "Violin", "Viola", "Cello", "Contrabass", "Tremolo strings", "Pizzicato strings", "Harp",
    "Timpani", "Strings 1", "Strings 2", "Synth strings 1", "Synth strings 2", "Choir aahs", "Voice oohs", "Synth voice",
    "Orchestra hit", "Trumpet", "Trombone", "Tuba", "Muted trumpet", "French horn", "Brass section", "Synth brass 1",
    "Synth brass 2", "Soprano sax", "Alto sax", "Tenor sax", "Baritone sax", "Oboe", "English horn", "Bassoon", "Clarinet",
    "Piccolo", "Flute", "Recorder", "Pan flute", "Blown bottle", "Shakuhachi", "Whistle", "Ocarina",
    "Square lead", "Saw lead", "Calliope lead", "Chiff lead", "Charang lead", "Voice lead", "Fifths lead", "Bass and lead",
    "New age pad", "Warm pad", "Polysynth pad", "Choir pad", "Bowed pad", "Metallic pad", "Halo pad", "Sweep pad",
    "Rain", "Soundtrack", "Crystal", "Atmosphere", "Brightness", "Goblins", "Echoes", "Sci-fi", "Sitar", "Banjo", "Shamisen",
    "Koto", "Kalimba", "Bagpipe", "Fiddle", "Shanai", "Tinkle bell", "Agogo", "Steel drums", "Woodblock", "Taiko", "Melodic tom",
    "Synth drum", "Reverse cymbal", "Fret noise", "Breath noise", "Seashore", "Bird", "Telephone", "Helicopter", "Applause", "Gunshot")


def key_name(key: int) -> str:
    return f"{KEY_NAMES[key % 12]}{key // 12 - 1}"


class ChoiceSpin(QSpinBox):
    """A number with a description. Typing a number works; so does a key name where `keys` is set."""

    def __init__(self, describe: Callable[[int], str], parent: QWidget | None = None, *, keys: bool = False) -> None:
        super().__init__(parent)
        self.describe, self.keys = describe, keys

    def textFromValue(self, value: int) -> str:
        text = self.describe(value)
        return f"{text} ({value})" if self.keys else f"{value} · {text}" if text else str(value)

    def _parse(self, text: str) -> int | None:
        text = text.strip()
        note = re.fullmatch(r"([A-Ga-g])([#b]?)(-?\d+)(?:\s*\(\d+\))?", text) if self.keys else None
        if note:
            base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[note[1].upper()]
            return base + {"#": 1, "b": -1, "": 0}[note[2]] + 12 * (int(note[3]) + 1)
        number = re.match(r"-?\d+", text)
        return int(number[0]) if number else None

    def valueFromText(self, text: str) -> int:
        value = self._parse(text)
        return self.value() if value is None else min(max(value, self.minimum()), self.maximum())

    def validate(self, text: str, position: int) -> object:
        value = self._parse(text)
        good = value is not None and self.minimum() <= value <= self.maximum()
        return QValidator.State.Acceptable if good else QValidator.State.Intermediate, text, position


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    low: int = 0
    high: int = 127
    suffix: str = ""
    tip: str = ""
    kind: str = "number"  # number, note, check or named.
    special: str = ""  # Shown instead of the lowest number.


class Fields(QWidget):
    """Values of the selected entry. A change is reported once typing or clicking pauses, as one undo step."""
    edited = Signal(object, dict)  # The entry the values belong to, and only what changed.

    def __init__(self, fields: tuple[Field, ...], parent: QWidget | None = None, *, columns: int = 2,
                 describe: Callable[[int], str] | None = None) -> None:
        super().__init__(parent)
        self.fields = fields
        self.target: object = None
        self.shown: dict[str, int] = {}
        self.widgets: dict[str, QSpinBox | QCheckBox] = {}
        self._loading = False
        self._waiting = False  # The timer is already inactive while its own timeout runs, so it can't tell.
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(450)
        self.timer.timeout.connect(self.flush)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        for number, field in enumerate(fields):
            widget: QSpinBox | QCheckBox
            if field.kind == "check":
                widget = QCheckBox(self)
                widget.toggled.connect(self._changed)
            else:
                widget = ChoiceSpin(key_name if field.kind == "note" else describe or (lambda _: ""), self,
                                    keys=field.kind == "note") if field.kind in ("note", "named") else QSpinBox(self)
                widget.setRange(field.low, field.high)
                widget.setSuffix(field.suffix)
                widget.setKeyboardTracking(False)
                widget.setMinimumWidth(96)
                if field.special:
                    widget.setSpecialValueText(field.special)
                widget.valueChanged.connect(self._changed)
            label = QLabel(field.label, self)
            label.setBuddy(widget)
            widget.setAccessibleName(field.label)
            widget.setToolTip(field.tip)
            label.setToolTip(field.tip)
            self.widgets[field.key] = widget
            row, column = divmod(number, columns)
            grid.addWidget(label, row, column * 2)
            grid.addWidget(widget, row, column * 2 + 1)
        for column in range(columns):
            grid.setColumnStretch(column * 2 + 1, 1)
        self.setEnabled(False)

    def _read(self) -> dict[str, int]:
        return {key: int(widget.isChecked()) if isinstance(widget, QCheckBox) else widget.value()
                for key, widget in self.widgets.items()}

    def show_values(self, target: object, values: dict[str, int]) -> None:
        self.flush()
        self._loading = True
        for key, widget in self.widgets.items():
            if isinstance(widget, QCheckBox):
                widget.setChecked(bool(values.get(key, 0)))
            else:
                widget.setValue(values.get(key, 0))
        self._loading = False
        self.target = target
        self.shown = self._read()  # Values outside a field's range are kept until that field is edited.
        self.setEnabled(target is not None)

    def _changed(self, *_: object) -> None:
        if not self._loading:
            self._waiting = True
            self.timer.start()

    def flush(self) -> None:
        """Reports waiting changes now, with a number still being typed."""
        if not self._loading:
            for widget in self.widgets.values():
                if isinstance(widget, QSpinBox) and widget.hasFocus():
                    widget.interpretText()
        if not self._waiting:
            return
        self._waiting = False
        self.timer.stop()
        now = self._read()
        changes = {key: value for key, value in now.items() if value != self.shown.get(key)}
        self.shown = now
        if changes and self.target is not None:
            self.edited.emit(self.target, changes)


def _root(dialog: QDialog, title: str, width: int) -> QVBoxLayout:
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(width)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(16, 16, 16, 16)
    layout.setSpacing(12)
    return layout


def _muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(MUTED)
    label.setWordWrap(True)
    return label


class SampleDialog(QDialog):
    """Settings for a WAV file before it becomes a sample. `prepared` holds the result after OK."""

    def __init__(self, wav: encode.WavFile, name: str, play: Play, parent: QWidget | None = None, *, instrument: bool) -> None:
        super().__init__(parent)
        self.wav, self.play_samples, self.instrument = wav, play, instrument
        self.prepared: encode.Prepared | None = None
        root = _root(self, f"Import {name}", 460)
        root.addWidget(_muted(f"{wav.seconds:.2f} seconds, {wav.rate:,} Hz"
                              + (", with loop points" if wav.loop else "") + ". Stereo files are mixed to mono."))
        form = QFormLayout()
        form.setSpacing(8)
        self.quality = QComboBox(self)
        for text, rate in (("Full, 22,050 Hz", 22050), ("High, 16,000 Hz", 16000), ("Medium, 11,025 Hz", 11025), ("Low, 8,000 Hz", 8000)):
            self.quality.addItem(text, rate)
        self.quality.setToolTip("Lower quality takes less ROM space"
                                + (". It also lets the instrument play higher notes." if instrument else ""))
        form.addRow("Quality", self.quality)
        self.key = ChoiceSpin(key_name, self, keys=True)
        self.key.setRange(0, 127)
        self.key.setValue(min(max(round(wav.key), 0), 127) if wav.key is not None else 60)
        self.key.setToolTip("The note that is heard in the recording. C5 (72) is one octave above C4 (60).")
        self.cents = QSpinBox(self)
        self.cents.setRange(-50, 50)
        self.cents.setSuffix(" cents")
        self.cents.setValue(round((wav.key - self.key.value()) * 100) if wav.key is not None else 0)
        self.cents.setToolTip("How far the recording is above or below that note")
        if instrument:
            form.addRow("Recorded note", self.key)
            form.addRow("Fine tuning", self.cents)
        else:
            self.key.hide()
            self.cents.hide()
        self.loop = QCheckBox("Repeat a part until the sound stops", self)
        self.loop.setChecked(wav.loop is not None)
        start, end = wav.loop or (0, len(wav.samples))
        self.start, self.end = QSpinBox(self), QSpinBox(self)
        self.start.setRange(0, len(wav.samples) - 1)
        self.end.setRange(1, len(wav.samples))
        self.start.setValue(start)
        self.end.setValue(end)
        for spin in (self.start, self.end):
            spin.setEnabled(self.loop.isChecked())
            spin.setSuffix(" samples")
            spin.setSingleStep(max(wav.rate // 1000, 1))
            self.loop.toggled.connect(spin.setEnabled)
        form.addRow("Loop", self.loop)
        form.addRow("Loop start", self.start)
        form.addRow("Loop end", self.end)
        self.normalize = QCheckBox("Raise to full volume", self)
        self.normalize.setChecked(True)
        form.addRow("Volume", self.normalize)
        root.addLayout(form)
        self.message = _muted()
        root.addWidget(self.message)
        row = QHBoxLayout()
        listen = QPushButton("Listen", self)
        listen.setAutoDefault(False)
        listen.setToolTip("Play the recording with these settings" + (", repeating the loop for a few seconds"))
        listen.clicked.connect(self._listen)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Import")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        row.addWidget(listen)
        row.addStretch(1)
        row.addWidget(self.buttons)
        root.addLayout(row)
        self.quality.currentIndexChanged.connect(self._update)
        for signal in (self.start.valueChanged, self.end.valueChanged, self.loop.toggled, self.key.valueChanged, self.cents.valueChanged):
            signal.connect(self._update)
        self._update()

    @property
    def recorded_key(self) -> float:
        return self.key.value() + self.cents.value() / 100

    def _update(self, *_: object) -> None:
        rate = self.quality.currentData()
        length = self.end.value() if self.loop.isChecked() else len(self.wav.samples)
        size = length * rate / self.wav.rate / 16 * 9
        high = ""
        if self.key.isVisibleTo(self):  # A sample plays at most one octave above its stored speed.
            top = math.floor(self.recorded_key + 12 + 12 * math.log2(encode.GAME_RATE / rate) + 0.01)
            high = f" It stays in tune up to {key_name(min(top, 127))}; lower quality reaches higher."
        bad = self.loop.isChecked() and (self.end.value() - self.start.value()) * rate / self.wav.rate < encode.MIN_LOOP
        self.message.setText("The loop is too short or ends before it starts." if bad else
                             f"Takes about {size / 1024:.1f} KiB of ROM space. The sample is read from the ROM as it plays, "
                             "so its length does not use up game memory." + high)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not bad)

    def prepare(self) -> encode.Prepared:
        return encode.prepare(self.wav, self.quality.currentData(), normalize=self.normalize.isChecked(),
                              loop=(self.start.value(), self.end.value()) if self.loop.isChecked() else None)

    def _listen(self) -> None:
        try:
            made = self.prepare()
        except ValueError as error:
            self.message.setText(str(error))
            return
        samples = made.samples
        if made.loop is not None:
            start, end = made.loop
            samples = np.concatenate([samples[:end], np.resize(samples[start:end], round(made.rate * 3))])
        positions = np.arange(0, len(samples) - 1, made.rate / RATE)
        self.play_samples(np.interp(positions, np.arange(len(samples)), samples).astype(np.int16))

    def accept(self) -> None:
        try:
            self.prepared = self.prepare()
        except ValueError as error:
            self.message.setText(str(error))
            return
        super().accept()


DRUMS = {35: "Kick 2", 36: "Kick", 37: "Side stick", 38: "Snare", 39: "Clap", 40: "Snare 2", 41: "Low floor tom", 42: "Closed hi-hat",
         43: "High floor tom", 44: "Pedal hi-hat", 45: "Low tom", 46: "Open hi-hat", 47: "Low mid tom", 48: "High mid tom", 49: "Crash",
         50: "High tom", 51: "Ride", 52: "China cymbal", 53: "Ride bell", 54: "Tambourine", 55: "Splash", 56: "Cowbell", 57: "Crash 2",
         58: "Vibraslap", 59: "Ride 2", 60: "High bongo", 61: "Low bongo", 62: "Muted conga", 63: "Open conga", 64: "Low conga",
         65: "High timbale", 66: "Low timbale", 67: "High agogo", 68: "Low agogo", 69: "Cabasa", 70: "Maracas", 71: "Short whistle",
         72: "Long whistle", 73: "Short guiro", 74: "Long guiro", 75: "Claves", 76: "High woodblock", 77: "Low woodblock",
         78: "Muted cuica", 79: "Open cuica", 80: "Muted triangle", 81: "Open triangle"}


class MidiDialog(QDialog):
    """Chooses the game instrument for every part of a MIDI file. `converted` holds the result after OK."""

    def __init__(self, song: midi.MidiFile, audio: AudioData, name: str, targets: list[tuple[str, int]], target: int,
                 users: dict[int, int], listen: Callable[[AudioData, int], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.song, self.audio, self.listen = song, audio, listen
        self.converted: midi.Converted | None = None
        self.drums: dict[int, dict[int, int]] = {}
        root = _root(self, "Import MIDI", 860)
        self.resize(940, 640)
        form = QFormLayout()
        form.setSpacing(8)
        self.target = QComboBox(self)
        for text, index in targets:
            self.target.addItem(text, index)
        self.target.setCurrentIndex(max(self.target.findData(target), 0))
        self.name = QLineEdit(edit.rom_name(song.title if song.title and not song.native else name), self)
        self.name.setMaxLength(31)
        form.addRow("Save as", self.target)
        form.addRow("Name", self.name)
        self.loop = QComboBox(self)
        if song.markers:
            self.loop.addItem("Between the file's loop points", "markers")
        self.loop.addItem("Whole song", "whole")
        self.loop.addItem("From a bar", "bar")
        self.loop.addItem("Play once", "once")
        if song.native and not song.markers:
            self.loop.setCurrentIndex(self.loop.findData("once"))
        bars = -(-song.end // song.bar)
        self.first, self.last = QSpinBox(self), QSpinBox(self)
        self.first.setRange(1, max(bars, 1))
        self.last.setRange(1, max(bars, 1))
        self.last.setValue(bars)
        self.first.setPrefix("bar ")
        self.last.setPrefix("to bar ")
        row = QHBoxLayout()
        row.setSpacing(8)
        for widget in (self.loop, self.first, self.last):
            row.addWidget(widget)
        row.addStretch(1)
        form.addRow("Repeat", row)
        self.volume = QSpinBox(self)
        self.volume.setRange(0, 127)
        self.volume.setValue(115)
        self.volume.setToolTip("Stock songs use 60 to 127")
        self.reverb = QCheckBox("On", self)
        self.reverb.setChecked(True)
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(self.volume)
        row.addWidget(QLabel("Reverb", self))
        row.addWidget(self.reverb)
        row.addStretch(1)
        form.addRow("Song volume", row)
        root.addLayout(form)
        self.parts = QTableWidget(len(song.parts), 7, self)
        self.parts.setAccessibleName("Parts")
        self.parts.setHorizontalHeaderLabels(["Channel", "Part", "Notes", "Range", "Game instrument", "Transpose", "Volume"])
        self.instruments: list[QComboBox] = []
        self.shifts: list[QSpinBox] = []
        self.volumes: list[QSpinBox] = []
        for index, part in enumerate(song.parts):
            choice = midi.suggest(part, audio.music_bank, song.native)
            drum = part.channel == midi.DRUM_CHANNEL and not song.native
            if drum:
                self.drums[index] = dict(choice.keys)
            kind = "Drums" if drum else f"Instrument {part.program}" if song.native else GM_NAMES[part.program]
            label = f"{part.name} ({kind})" if part.name and part.name != kind else kind
            for column, text in enumerate((str(part.channel + 1), label, f"{part.notes:,}", f"{key_name(part.low)} to {key_name(part.high)}")):
                self.parts.setItem(index, column, QTableWidgetItem(text))
            combo = QComboBox(self)
            combo.setAccessibleName(f"Instrument for {label}")
            combo.addItem("Leave out", -1)
            for number, instrument in enumerate(audio.music_bank.instruments):
                if midi.usable(instrument) or number == choice.instrument:
                    count = users.get(number, 0)
                    combo.addItem(f"{number}" + (" · drum kit" if number == midi.DRUM_KIT else "")
                                  + (f" · in {count} song{'s' if count != 1 else ''}" if count else " · unused"), number)
            combo.setCurrentIndex(max(combo.findData(choice.instrument), 0))
            shift = QSpinBox(self)
            shift.setRange(-48, 48)
            shift.setSingleStep(12)
            shift.setToolTip("Semitones up or down; 12 is one octave")
            loud = QSpinBox(self)
            loud.setRange(0, 200)
            loud.setValue(100)
            loud.setSuffix("%")
            for column, widget in ((4, combo), (5, shift), (6, loud)):
                self.parts.setCellWidget(index, column, widget)
            self.instruments.append(combo)
            self.shifts.append(shift)
            self.volumes.append(loud)
            combo.currentIndexChanged.connect(self._later)
            shift.valueChanged.connect(self._later)
            loud.valueChanged.connect(self._later)
        self._table(self.parts, 1)
        self.parts.setColumnWidth(4, 210)
        self.parts.itemSelectionChanged.connect(self._show_drums)
        root.addWidget(self.parts, 3)
        self.drum_label = _muted("Drum notes: which key of the game's drum kit plays each one")
        self.drum_table = QTableWidget(0, 2, self)
        self.drum_table.setAccessibleName("Drum notes")
        self.drum_table.setHorizontalHeaderLabels(["Drum in the file", "Key in the game's kit"])
        self._table(self.drum_table, 0)
        root.addWidget(self.drum_label)
        root.addWidget(self.drum_table, 2)
        self.message = _muted()
        root.addWidget(self.message)
        row = QHBoxLayout()
        for text, tip, solo in (("Listen", "Play the song as the game will", False),
                                ("Listen to this part", "Play only the selected row", True)):
            button = QPushButton(text, self)
            button.setAutoDefault(False)
            button.setToolTip(tip)
            button.clicked.connect(lambda _=False, solo=solo: self._listen(solo))
            row.addWidget(button)
        row.addStretch(1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Import")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        row.addWidget(self.buttons)
        root.addLayout(row)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.update_result)
        self.loop.currentIndexChanged.connect(self._later)
        self.first.valueChanged.connect(self._later)
        self.last.valueChanged.connect(self._later)
        self.parts.selectRow(next(iter(self.drums), 0))
        self._show_drums()
        self.update_result()

    @staticmethod
    def _table(table: QTableWidget, stretch: int) -> None:
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(34)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for column in range(table.columnCount()):
            table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch if column == stretch
                                                          else QHeaderView.ResizeMode.Interactive if column == 4
                                                          else QHeaderView.ResizeMode.ResizeToContents)

    def _show_drums(self) -> None:
        row = self.parts.currentRow()
        shown = row in self.drums
        self.drum_label.setVisible(shown)
        self.drum_table.setVisible(shown)
        self.drum_table.setRowCount(0)
        if not shown:
            return
        for key in self.song.parts[row].keys:
            at = self.drum_table.rowCount()
            self.drum_table.insertRow(at)
            self.drum_table.setItem(at, 0, QTableWidgetItem(f"{DRUMS.get(key, key_name(key))} ({key})"))
            spin = ChoiceSpin(lambda value: DRUMS.get(value, key_name(value)), self.drum_table)
            spin.setRange(0, 127)
            spin.setValue(self.drums[row].get(key, key))
            spin.setMinimumWidth(200)
            spin.setAccessibleName(f"Kit key for drum note {key}")
            spin.valueChanged.connect(lambda value, row=row, key=key: self._drum_changed(row, key, value))
            self.drum_table.setCellWidget(at, 1, spin)

    def _drum_changed(self, row: int, key: int, value: int) -> None:
        self.drums[row][key] = value
        self._later()

    def _later(self, *_: object) -> None:
        self.timer.start()

    def choices(self, only: int = -1) -> dict[tuple[int, int], midi.PartChoice]:
        return {(part.channel, part.program): midi.PartChoice(
            self.instruments[i].currentData() if only in (-1, i) else -1, self.shifts[i].value(), self.volumes[i].value(),
            self.drums.get(i, {})) for i, part in enumerate(self.song.parts)}

    def loop_ticks(self) -> tuple[int, int] | None:
        kind = self.loop.currentData()
        if kind == "once":
            return None
        if kind == "markers":
            return self.song.markers
        first, last = (self.first.value(), self.last.value()) if kind == "bar" else (1, self.last.maximum())
        return (first - 1) * self.song.bar, last * self.song.bar

    @property
    def settings(self) -> SongSettings:
        return SongSettings(self.volume.value(), self.converted.tempo if self.converted else 0, self.reverb.isChecked())

    def result_audio(self, converted: midi.Converted) -> tuple[AudioData, int]:
        index = self.target.currentData()
        settings = SongSettings(self.volume.value(), converted.tempo, self.reverb.isChecked())
        return edit.set_song(self.audio, index, converted.song, settings, self.name.text()), index

    def update_result(self) -> None:
        self.timer.stop()
        bar = self.loop.currentData() == "bar"
        self.first.setVisible(bar)
        self.last.setVisible(bar)
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        try:
            made = self.converted = midi.convert(self.song, self.choices(), self.audio.music_bank, self.loop_ticks())
        except AudioError as error:
            self.converted = None
            ok.setEnabled(False)
            self.message.setText(str(error))
            return
        ok.setEnabled(True)
        longest = max(map(len, self.audio.songs))
        lines = [f"{made.notes:,} notes, {len(made.song):,} bytes, {made.tempo} BPM"]
        if len(made.song) > longest:
            lines.append(f"This will be the longest song, so the game sets aside {2 * (len(made.song) - longest):,} more bytes of memory for music.")
        if made.dropped:
            lines.append(f"{made.dropped:,} notes are left out: the chosen instruments have no sound on those keys.")
        if made.high:
            lines.append(f"{made.high:,} notes are too high for their samples, which play at most one octave up, and will sound flat.")
        if made.voices > midi.LEVEL_VOICES:
            lines.append(f"Up to {made.voices} notes sound at once. Most levels play {midi.LEVEL_VOICES}, so some will be cut short.")
        self.message.setText("\n".join(lines))

    def _listen(self, solo: bool) -> None:
        try:
            made = midi.convert(self.song, self.choices(self.parts.currentRow() if solo else -1), self.audio.music_bank, self.loop_ticks())
        except AudioError as error:
            self.message.setText(str(error))
            return
        self.listen(*self.result_audio(made))

    def accept(self) -> None:
        self.update_result()
        if self.converted is not None:
            super().accept()


# (offset, format, label, lowest, highest, divisor) from audio_vehicle.h VehicleSoundAsset.
def _engine_rows() -> list[tuple[int, str, str, float]]:
    rows: list[tuple[int, str, str, float]] = [
        (0x00, ">H", "Engine sound 1", 1), (0x02, ">H", "Engine sound 2", 1), (0x36, ">B", "Idle sound", 1),
        (0x37, ">B", "Idle volume, highest", 1), (0x38, ">B", "Idle pitch, highest", 100), (0x39, ">B", "Idle pitch, lowest", 100),
        (0x4A, ">B", "Hovercraft and plane pitch", 100)]
    for sound in range(2):
        for point in range(5):
            where = f"Sound {sound + 1}, point {point + 1}"
            rows += [(0x04 + sound * 5 + point, ">B", f"{where}: speed for pitch", 1),
                     (0x18 + sound * 10 + point * 2, ">H", f"{where}: pitch", 10000),
                     (0x0E + sound * 5 + point, ">B", f"{where}: speed for volume", 1),
                     (0x2C + sound * 5 + point, ">B", f"{where}: volume", 1)]
    rows += [(offset, ">h", label, 10000) for offset, label in (
        (0x3C, "Pitch from sideways speed"), (0x3E, "Thrust pitch rise"), (0x40, "Thrust pitch fall"), (0x42, "Pitch from rolling"),
        (0x44, "Pitch from climbing"), (0x46, "Thrust pitch, highest"), (0x48, "Thrust pitch from speed"))]
    return rows


ENGINE_ROWS = _engine_rows()


class EngineTable(QTableWidget):
    """Every value of one vehicle's engine sounds. Pitch 1 is the sample's own speed."""
    edited = Signal(int, bytes)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(len(ENGINE_ROWS), 2, parent)
        self.setAccessibleName("Engine values")
        self.setHorizontalHeaderLabels(["Setting", "Value"])
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.verticalHeader().hide()
        self.setAlternatingRowColors(True)
        self.setToolTip("Double-click a value to change it")
        self.index, self.raw, self.names = -1, b"", ()
        self._loading = False
        # Filled in place later: an edit shows the new values while Qt still holds the edited cell.
        for row in range(len(ENGINE_ROWS)):
            setting = QTableWidgetItem()
            setting.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.setItem(row, 0, setting)
            self.setItem(row, 1, QTableWidgetItem())
        self.itemChanged.connect(self._item_changed)

    def show_engine(self, index: int, raw: bytes, names: tuple[str, ...]) -> None:
        self._loading = True
        self.index, self.raw, self.names = index, raw, names
        for row, (offset, kind, label, scale) in enumerate(ENGINE_ROWS):
            value = struct.unpack_from(kind, raw, offset)[0]
            name = ""
            if row < 3:  # The sounds.
                name = f" ({names[value - 1] if 0 < value <= len(names) else 'none'})"
            self.item(row, 0).setText(label + name)
            self.item(row, 1).setText(f"{value / scale:g}" if scale != 1 else str(value))
        self._loading = False

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != 1:
            return
        offset, kind, _, scale = ENGINE_ROWS[item.row()]
        raw = bytearray(self.raw)
        try:
            struct.pack_into(kind, raw, offset, round(float(item.text().replace(",", ".")) * scale))
        except (ValueError, struct.error, OverflowError):
            self.show_engine(self.index, self.raw, self.names)
            return
        if bytes(raw) != self.raw:
            self.edited.emit(self.index, bytes(raw))


class ReverbDialog(QDialog):
    """The five delays that make up the music's reverb. `values` holds the result after OK."""
    COLUMNS = ("Starts after", "Ends after", "Feedback", "Feedforward", "Loudness")

    def __init__(self, values: tuple[int, ...], stock: tuple[int, ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.values, self.stock = values, stock
        root = _root(self, "Music reverb", 720)
        root.addWidget(_muted("Five delays, one after another, applied to every song and sound that uses reverb. Times are in "
                              f"milliseconds, up to {values[1] / RATE * 1000:.0f}. Strengths are in percent; feedback near 100 rings for long."))
        rows = (len(values) - 2) // 8
        self.table = QTableWidget(rows, len(self.COLUMNS), self)
        self.table.setAccessibleName("Reverb delays")
        self.table.setHorizontalHeaderLabels(list(self.COLUMNS))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setMinimumHeight(rows * 34 + 40)
        self.spins: list[tuple[int, QDoubleSpinBox, float]] = []
        for row in range(rows):
            for column in range(len(self.COLUMNS)):
                spin = QDoubleSpinBox(self)
                spin.setDecimals(2)
                spin.setRange(0 if column < 2 else -100, values[1] / RATE * 1000 if column < 2 else 100)
                spin.setSuffix(" ms" if column < 2 else "%")
                spin.setAccessibleName(f"Delay {row + 1} {self.COLUMNS[column]}")
                self.table.setCellWidget(row, column, spin)
                self.spins.append((2 + row * 8 + column, spin, 0.0))
        root.addWidget(self.table, 1)
        self.message = _muted()
        root.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
                                   | QDialogButtonBox.StandardButton.RestoreDefaults, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).setText("Original values")
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(lambda: self._show(self.stock))
        root.addWidget(buttons)
        self._show(values)

    def _show(self, values: tuple[int, ...]) -> None:
        self.base = values
        self.spins = [(at, spin, self._put(spin, values[at], (at - 2) % 8 < 2)) for at, spin, _ in self.spins]

    @staticmethod
    def _put(spin: QDoubleSpinBox, value: int, time: bool) -> float:
        spin.setValue(value / RATE * 1000 if time else value / 327.67)
        return spin.value()

    def accept(self) -> None:
        out = list(self.base)
        for at, spin, shown in self.spins:
            if spin.value() != shown:
                time = (at - 2) % 8 < 2
                # Delays are whole blocks of 8 samples.
                out[at] = round(spin.value() * RATE / 8000) * 8 if time else min(max(round(spin.value() * 327.67), -32768), 32767)
        try:
            edit.validate_reverb(tuple(out), self.stock)
        except AudioError as error:
            self.message.setText(str(error))
            return
        self.values = tuple(out)
        super().accept()


def ask_level(parent: QWidget, names: list[str], current: str) -> int:
    """Row of the chosen level, or -1."""
    dialog = QDialog(parent)
    root = _root(dialog, "Use song in a level", 420)
    form = QFormLayout()
    combo = QComboBox(dialog)
    combo.addItems(names)
    combo.setCurrentText(current)
    form.addRow("Level", combo)
    root.addLayout(form)
    root.addWidget(_muted("Sets the level's music and switches on all 16 music channels."))
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dialog)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    root.addWidget(buttons)
    chosen = combo.currentIndex() if dialog.exec() == QDialog.DialogCode.Accepted else -1
    dialog.deleteLater()
    return chosen


def refuse(parent: QWidget, title: str, error: Exception) -> None:
    QMessageBox.warning(parent, title, str(error))
