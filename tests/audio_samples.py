"""Made-up WAV and MIDI files for the audio tests."""
from __future__ import annotations

import io
import struct
import wave

import numpy as np


def tone_wav(hertz: float = 440.0, seconds: float = 0.25, rate: int = 22050, *, channels: int = 1, width: int = 2,
             loop: tuple[int, int] | None = None, key: int = 69) -> bytes:
    count = round(seconds * rate)
    values = np.sin(np.arange(count) / rate * hertz * 2 * np.pi) * 0.8
    if width == 1:
        points = np.round(values * 127 + 128).astype(np.uint8)
    elif width == 3:
        points = np.round(values * 8388607).astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3]
    else:
        points = np.round(values * (2 ** (8 * width - 1) - 1)).astype(f"<i{width}")
    if channels > 1:
        points = np.repeat(points, channels, axis=0)
    stream = io.BytesIO()
    with wave.open(stream, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(points.tobytes())
    data = stream.getvalue()
    if loop is not None:  # A sampler chunk; its end is the last point played.
        chunk = struct.pack("<9I", 0, 0, 0, key, 0, 0, 0, 1, 0) + struct.pack("<6I", 0, 0, loop[0], loop[1] - 1, 0, 0)
        data += b"smpl" + struct.pack("<I", len(chunk)) + chunk
        data = data[:4] + struct.pack("<I", len(data) - 8) + data[8:]
    return data


def number(value: int) -> bytes:
    out = [value & 0x7F]
    while value := value >> 7:
        out.append(value & 0x7F | 0x80)
    return bytes(reversed(out))


def midi_track(events: list[tuple[int, bytes]]) -> bytes:
    now, body = 0, b""
    for tick, raw in sorted(events, key=lambda event: event[0]):
        body += number(tick - now) + raw
        now = tick
    body += b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(body)) + body


def midi_file(*tracks: list[tuple[int, bytes]], division: int = 480, kind: int = 1) -> bytes:
    return b"MThd" + struct.pack(">IHHH", 6, kind, len(tracks), division) + b"".join(map(midi_track, tracks))


def note(tick: int, length: int, key: int, channel: int = 0, velocity: int = 100) -> list[tuple[int, bytes]]:
    return [(tick, bytes((0x90 | channel, key, velocity))), (tick + length, bytes((0x80 | channel, key, 0)))]


def short_song(bars: int = 4) -> bytes:
    """A lead, a bass and drums at 140 BPM."""
    lead: list[tuple[int, bytes]] = [(0, bytes((0xC0, 80)))]
    bass: list[tuple[int, bytes]] = [(0, bytes((0xC1, 33)))]
    drums: list[tuple[int, bytes]] = []
    scale = (72, 76, 79, 84, 81, 79, 76, 74)
    for bar in range(bars):
        start = bar * 1920
        for step in range(8):
            lead += note(start + step * 240, 200, scale[(step + bar) % 8])
            drums += note(start + step * 240, 60, 42, 9, 80)
        for beat in range(4):
            bass += note(start + beat * 480, 400, (36, 41, 43, 36)[bar % 4], 1)
            drums += note(start + beat * 480, 60, 38 if beat & 1 else 36, 9)
    return midi_file([(0, b"\xff\x51\x03" + (60_000_000 // 140).to_bytes(3, "big"))], lead, bass, drums)
