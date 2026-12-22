"""Turns WAV files into the game's samples: reading, resampling and ADPCM encoding. No Qt/OpenGL."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math
import struct

import numpy as np

from src.core.audio_bank import ADPCM, FOREVER, AudioError, Wave

GAME_RATE = 22050
MAX_SECONDS = 60
MAX_FILE = 256 * 1024 * 1024
MIN_LOOP = 32  # Stock loops are at least 42 samples long.
LOOP_TAIL = 16  # Stock samples continue at least this far past a loop's end.
PREDICTORS = 4


@dataclass(frozen=True)
class WavFile:
    samples: np.ndarray  # Mono, -1 to 1.
    rate: int
    loop: tuple[int, int] | None  # Start, end (exclusive).
    key: float | None  # The key the recording sounds at, if the file says.

    @property
    def seconds(self) -> float:
        return len(self.samples) / self.rate


def read_wav(data: bytes) -> WavFile:
    """8-32 bit PCM or 32/64-bit float; several channels are mixed to one."""
    if len(data) > MAX_FILE:
        raise AudioError("The WAV file is larger than 256 MB")
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise AudioError("Not a WAV file")
    chunks: dict[bytes, bytes] = {}
    at = 12
    while at + 8 <= len(data):
        size = struct.unpack_from("<I", data, at + 4)[0]
        chunks.setdefault(data[at:at + 4], data[at + 8:at + 8 + size])
        at += 8 + size + (size & 1)
    layout, raw = chunks.get(b"fmt ", b""), chunks.get(b"data", b"")
    if len(layout) < 16:
        raise AudioError("The WAV file has no format information")
    kind, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", layout)
    if kind == 0xFFFE and len(layout) >= 26:
        kind = struct.unpack_from("<H", layout, 24)[0]
    if not 1 <= channels <= 32 or not 1000 <= rate <= 384000:
        raise AudioError("Unsupported WAV channels or sample rate")
    width = bits // 8
    if (kind, bits) not in ((1, 8), (1, 16), (1, 24), (1, 32), (3, 32), (3, 64)):
        raise AudioError("Unsupported WAV format. Save it as 16-bit PCM and try again.")
    raw = raw[:len(raw) // (width * channels) * width * channels]
    if kind == 3:
        values = np.frombuffer(raw, f"<f{width}").astype(np.float64)
        if not np.isfinite(values).all():
            raise AudioError("The WAV file contains invalid samples")
    elif bits == 8:
        values = (np.frombuffer(raw, np.uint8).astype(np.float64) - 128) / 128
    elif bits == 24:
        parts = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int64)
        whole = parts[:, 0] | parts[:, 1] << 8 | parts[:, 2] << 16
        values = (whole - ((whole & 0x800000) << 1)) / 8388608
    else:
        values = np.frombuffer(raw, f"<i{width}").astype(np.float64) / 2 ** (bits - 1)
    samples = values.reshape(-1, channels).mean(axis=1)
    if len(samples) < 16:
        raise AudioError("The WAV file has no sound in it")
    if len(samples) / rate > MAX_SECONDS:
        raise AudioError(f"The recording is {len(samples) / rate:.0f} seconds long; the limit is {MAX_SECONDS}")
    loop, key = None, None
    sampler = chunks.get(b"smpl", b"")
    if len(sampler) >= 36:
        note, fraction, _, _, loops = struct.unpack_from("<5I", sampler, 12)
        key = min(note, 127) + fraction / 2 ** 32
        if loops and len(sampler) >= 60:
            start, end = struct.unpack_from("<2I", sampler, 44)
            if start < end < len(samples):
                loop = start, end + 1
    return WavFile(samples, rate, loop, key)


def resample(samples: np.ndarray, count: int) -> np.ndarray:
    """Band-limited change to `count` samples, treating the sound as one turn of a loop."""
    if count == len(samples):
        return samples
    spectrum = np.fft.rfft(samples)
    out = np.zeros(count // 2 + 1, complex)
    kept = min(len(out), len(spectrum))
    out[:kept] = spectrum[:kept]
    if count < len(samples) and count % 2 == 0:
        out[-1] = out[-1].real * 2  # The new highest frequency stands for both its halves.
    elif count > len(samples) and len(samples) % 2 == 0:
        out[len(samples) // 2] /= 2
    return np.fft.irfft(out, count) * count / len(samples)


@dataclass(frozen=True)
class Prepared:
    """Samples ready to encode."""
    samples: np.ndarray  # int16.
    loop: tuple[int, int] | None
    rate: float  # Points per second of the original recording's speed.


def prepare(wav: WavFile, rate: int = GAME_RATE, *, loop: tuple[int, int] | None = None, normalize: bool = True) -> Prepared:
    """`loop` is in the file's own samples. The exact rate can differ slightly so a loop keeps a whole length."""
    samples = wav.samples
    ratio = rate / wav.rate
    if loop is not None:
        start, end = loop
        if not 0 <= start < end <= len(samples):
            raise AudioError("The loop is outside the recording")
        length = max(round((end - start) * ratio), 1)
        if length < MIN_LOOP:
            raise AudioError(f"The loop is too short; it needs at least {math.ceil(MIN_LOOP / ratio)} samples of this file")
        ratio = length / (end - start)  # The loop's pitch decides the exact rate.
        # Resampling treats the whole buffer as a loop, so pad with the sound's own continuation.
        turns = samples[start:end]
        margin = 512
        after = np.resize(turns, margin + math.ceil(64 / ratio))
        source = np.concatenate([samples[:end], after])
        new_start = round(start * ratio)
        # Shift so that the loop start falls on a whole sample.
        out = _at(source, (np.arange(new_start + length + LOOP_TAIL + 16) - new_start) / ratio + start, min(ratio, 1))
        # One turn repeats exactly.
        out[new_start + length:] = np.resize(out[new_start:new_start + length], len(out) - new_start - length)
        new_loop = new_start, new_start + length
    else:
        if rate == wav.rate:
            out = samples.copy()
        else:
            padded = np.concatenate([samples, np.zeros(max(len(samples) // 8, 256))])
            out = resample(padded, max(round(len(padded) * ratio), 1))[:max(math.ceil(len(samples) * ratio), 16)]
        new_loop = None
    peak = float(np.abs(out).max())
    if peak == 0:
        raise AudioError("The recording is silent")
    scale = 32000 / 32768 / peak if normalize or peak > 1 else 1.0
    return Prepared(np.clip(np.rint(out * scale * 32768), -32768, 32767).astype(np.int16), new_loop, wav.rate * ratio)


def _at(samples: np.ndarray, positions: np.ndarray, cutoff: float) -> np.ndarray:
    """Windowed-sinc interpolation at any positions."""
    reach = math.ceil(24 / cutoff)
    padded = np.concatenate([np.zeros(reach), samples, np.zeros(reach + 1)])
    out = np.empty(len(positions))
    offsets = np.arange(-reach + 1, reach + 1)
    for begin in range(0, len(positions), 4096):
        part = positions[begin:begin + 4096]
        whole = np.floor(part).astype(np.int64)
        distance = offsets[None] - (part - whole)[:, None]
        weights = np.sinc(distance * cutoff) * cutoff * (0.5 + 0.5 * np.cos(np.pi * np.clip(distance / reach, -1, 1)))
        index = np.clip(whole[:, None] + offsets[None] + reach, 0, len(padded) - 1)
        out[begin:begin + 4096] = (padded[index] * weights).sum(axis=1)
    return out


def _design(samples: np.ndarray, count: int) -> list[tuple[float, float]]:
    """Predictor pairs (for the older and newer sample) that suit the sound best, by k-means on the frames."""
    x = np.concatenate([np.zeros(2), samples.astype(np.float64)])
    frames = len(samples) // 16
    now = x[2:2 + frames * 16].reshape(frames, 16)
    one = x[1:1 + frames * 16].reshape(frames, 16)
    two = x[:frames * 16].reshape(frames, 16)
    products = np.stack([(a * b).sum(axis=1) for a, b in ((now, now), (now, one), (now, two), (one, one), (one, two), (two, two))], axis=1)
    products = products[products[:, 0] > 16 * 16]
    if not len(products):
        return [(0.0, 0.0)]
    products = products / products[:, :1]

    def solve(rows: np.ndarray) -> tuple[float, float]:
        _, r1, r2, r11, r12, r22 = rows.sum(axis=0)
        r11, r22 = r11 * 1.0001 + 1e-9, r22 * 1.0001 + 1e-9
        det = r11 * r22 - r12 * r12
        newer, older = (r1 * r22 - r2 * r12) / det, (r2 * r11 - r1 * r12) / det
        # Keep the filter stable, or one wrong sample would grow into noise.
        older = min(max(older, -0.98), 0.98)
        limit = (1 - older) * 0.995
        return older, min(max(newer, -limit), limit)

    def cost(pair: tuple[float, float]) -> np.ndarray:
        older, newer = pair
        r0, r1, r2, r11, r12, r22 = products.T
        return r0 - 2 * newer * r1 - 2 * older * r2 + newer * newer * r11 + 2 * newer * older * r12 + older * older * r22

    pairs = [solve(products)]
    while True:
        for _ in range(12):
            nearest = np.argmin([cost(pair) for pair in pairs], axis=0)
            pairs = [solve(products[nearest == i]) if (nearest == i).any() else pair for i, pair in enumerate(pairs)]
        if len(pairs) * 2 > count:
            return pairs
        pairs = [(older * f, newer * f) for older, newer in pairs for f in (1.0, 0.9)]


def _book(pairs: list[tuple[float, float]]) -> tuple[tuple[int, ...], ...]:
    """Each predictor's effect on the next eight samples, in 1/2048 units."""
    rows = []
    for older, newer in pairs:
        columns = []
        for before in ((1.0, 0.0), (0.0, 1.0)):
            a, b = before
            column = []
            for _ in range(8):
                a, b = b, older * a + newer * b
                column.append(min(max(round(b * 2048), -32768), 32767))
            columns += column
        rows.append(tuple(columns))
    return tuple(rows)


def encode_adpcm(samples: np.ndarray, *, progress: Callable[[int, int], None] | None = None,
                 cancelled: Callable[[], bool] | None = None) -> tuple[bytes, tuple[tuple[int, ...], ...], np.ndarray]:
    """9-byte frames, the codebook, and what the game will decode."""
    samples = np.concatenate([samples, np.zeros(-len(samples) % 16, np.int16)])
    book = _book(_design(samples, PREDICTORS))
    count = len(book)
    first = np.array([row[:8] for row in book], np.int64)[:, None]
    second = np.array([row[8:] for row in book], np.int64)[:, None]
    # Every predictor is tried with every step size, on the samples the game will really have decoded.
    shifts = np.arange(13)[None]
    size = (count, 13)
    target = samples.astype(np.int64) << 11
    out = np.empty(len(samples), np.int16)
    data = bytearray()
    older = newer = 0
    total = len(samples) // 16
    for frame in range(total):
        if frame % 512 == 0:
            if cancelled is not None and cancelled():
                raise InterruptedError
            if progress is not None:
                progress(frame, total)
        a = np.full(size, older)
        b = np.full(size, newer)
        nibbles = np.empty((*size, 16), np.int64)
        decoded = np.empty((*size, 16), np.int64)
        for half in (0, 8):
            guess = a[..., None] * first + b[..., None] * second
            for i in range(8):
                at = half + i
                left = target[frame * 16 + at] - guess[..., i]
                step = np.clip((left + (1 << (10 + shifts))) >> (11 + shifts), -8, 7)
                nibbles[..., at] = step
                value = step << shifts
                decoded[..., at] = np.clip((guess[..., i] + (value << 11)) >> 11, -32768, 32767)
                if i < 7:
                    guess[..., i + 1:] += value[..., None] * second[..., :7 - i]
            a, b = decoded[..., half + 6], decoded[..., half + 7]
        error = ((decoded - samples[frame * 16:frame * 16 + 16]) ** 2).sum(axis=2)
        best = int(np.argmin(error))
        predictor, shift = divmod(best, 13)
        row = nibbles[predictor, shift] & 15
        data.append(shift << 4 | predictor)
        data += bytes((row[0::2] << 4 | row[1::2]).astype(np.uint8))
        out[frame * 16:frame * 16 + 16] = decoded[predictor, shift]
        older, newer = int(a[predictor, shift]), int(b[predictor, shift])
    return bytes(data), book, out


def make_wave(prepared: Prepared, *, progress: Callable[[int, int], None] | None = None,
              cancelled: Callable[[], bool] | None = None) -> Wave:
    data, book, decoded = encode_adpcm(prepared.samples, progress=progress, cancelled=cancelled)
    if prepared.loop is None:
        return Wave(0, data, ADPCM, book)
    start, end = prepared.loop
    state = decoded[start // 16 * 16:start // 16 * 16 + 16]
    return Wave(0, data, ADPCM, book, (start, end, FOREVER), tuple(int(v) for v in state))
