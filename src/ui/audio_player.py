"""Plays 16-bit stereo samples through the default audio device."""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices

from src.core.audio_synth import RATE

FRAME = 4  # Bytes per stereo sample.


class AudioPlayer(QObject):
    moved = Signal(float)  # Seconds into the sound.
    stopped = Signal()  # Reached the end, or was stopped.
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.samples = np.zeros((0, 2), np.int16)
        self.volume = 0.8
        self._sink: QAudioSink | None = None
        self._buffer: QBuffer | None = None
        self._start = 0
        # Polled: PySide cannot convert QAudioSink.stateChanged's argument.
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._poll)

    @property
    def playing(self) -> bool:
        return self._sink is not None

    @property
    def duration(self) -> float:
        return len(self.samples) / RATE

    @property
    def position(self) -> float:
        if self._sink is None:
            return 0.0
        return min(self._start / RATE + self._sink.processedUSecs() / 1e6, self.duration)

    def set_volume(self, volume: float) -> None:
        self.volume = volume
        if self._sink is not None:
            self._sink.setVolume(self._gain())

    def _gain(self) -> float:
        # Loudness is heard on a curve, so a linear slider would do little until its lower end.
        return self.volume ** 2

    def play(self, samples: np.ndarray, seconds: float = 0.0) -> None:
        self._close()
        self.samples = samples
        self._start = min(max(round(seconds * RATE), 0), len(samples))
        if self._start >= len(samples):
            self.stopped.emit()
            return
        layout = QAudioFormat()
        layout.setSampleRate(RATE)
        layout.setChannelCount(2)
        layout.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            self._fail("No audio output device was found.")
            return
        self._buffer = QBuffer(self)
        self._buffer.setData(QByteArray(samples[self._start:].astype("<i2").tobytes()))
        self._buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        self._sink = QAudioSink(device, layout, self)
        self._sink.setVolume(self._gain())
        self._sink.start(self._buffer)
        if self._sink.error().name in ('OpenError', 'FatalError'):  # By name: Qt has moved this enum between classes.
            self._fail("The audio output device could not be opened.")
            return
        self._timer.start()

    def stop(self) -> None:
        if self._sink is not None:
            self._close()
            self.stopped.emit()

    def _fail(self, message: str) -> None:
        self._close()
        self.stopped.emit()
        self.failed.emit(message)

    def _poll(self) -> None:
        if self._sink is None:
            return
        self.moved.emit(self.position)
        state = self._sink.state().name
        if state == 'IdleState' and self._buffer is not None and self._buffer.atEnd():
            self.stop()
        elif state == 'StoppedState':
            self._fail("The audio output device stopped working.")

    def _close(self) -> None:
        self._timer.stop()
        if self._sink is not None:
            self._sink.stop()
            self._sink.deleteLater()
            self._sink = None
        if self._buffer is not None:
            self._buffer.close()
            self._buffer.deleteLater()
            self._buffer = None
