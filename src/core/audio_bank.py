"""Sound banks, sound tables and names in the AUDIO section. No Qt/OpenGL. audio_build.py writes them.

Section 38 holds 13 offsets into section 39 (audio.c:audio_init, audio_vehicle.c, audiomgr.c):
0 end of the music bank (it starts at 0) and start of its samples, 1 sound bank, 2 its samples,
3 sound names, 4 songs, 5 song settings, 6 sound effect table, 7 engine sounds, 8 music reverb,
9 sound effect names, 10 song names. Banks are libultra ALBankFiles (include/PR/libaudio.h).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import struct

import numpy as np

from src.core.rom import AssetError, AssetType, RomImage

BANK_MAGIC = 0x4231  # 'B1'
SONGS_MAGIC = 0x5331  # 'S1'
SLOTS = 13
ENGINE_BYTES = 0x4C
ADPCM, RAW16 = 0, 1
FOREVER = 0xFFFFFFFF


class AudioError(AssetError):
    """Audio data that does not have the expected layout."""


@dataclass(frozen=True)
class Wave:
    """One stored sample. Waves are equal when they sound the same, wherever they are stored."""
    offset: int = field(compare=False)  # Into the bank's sample data.
    data: bytes = field(repr=False)
    kind: int = ADPCM
    book: tuple[tuple[int, ...], ...] = field(default=(), repr=False)  # Per predictor: order x 8 coefficients.
    loop: tuple[int, int, int] | None = None  # Start, end (exclusive), count.
    state: tuple[int, ...] = field(default=(), repr=False)  # ADPCM loops: the 16 decoded samples they resume from.
    bank: int = field(default=-1, compare=False)  # The ROM's own samples: 0 music, 1 effects.

    @property
    def length(self) -> int:
        return len(self.data) // 9 * 16 if self.kind == ADPCM else len(self.data) // 2


@dataclass(frozen=True)
class Envelope:
    attack: int  # Microseconds.
    decay: int  # Microseconds; -1 holds until the sound is stopped.
    release: int
    attack_volume: int
    decay_volume: int


@dataclass(frozen=True)
class KeyMap:
    velocity_min: int
    velocity_max: int
    key_min: int
    key_max: int
    key_base: int
    detune: int


@dataclass(frozen=True)
class Sound:
    """A sample with its envelope and key range.

    The sound-effect bank reuses the key map for its own settings (audiosfx.c).
    """
    envelope: Envelope
    keymap: KeyMap
    wave: Wave
    pan: int
    volume: int

    @property
    def next_sound(self) -> int:
        """Sound-effect bank: the 1-based sound played along with this one, or 0."""
        return self.keymap.velocity_min + (self.keymap.key_min & 0xC0) * 4

    @property
    def delay(self) -> int:
        """Sound-effect bank: microseconds before the sound starts (or repeats)."""
        return self.keymap.velocity_max * 33333

    @property
    def repeats(self) -> bool:
        return bool(self.keymap.key_max & 0x10)

    @property
    def slides(self) -> bool:
        return bool(self.keymap.key_max & 0x20)

    @property
    def effect_mix(self) -> int:
        return (self.keymap.key_max & 0xF) * 8

    @property
    def effect_cents(self) -> int:
        """Sound-effect bank: fixed pitch change."""
        return self.keymap.key_base * 100 - 6000 + (0 if self.slides else self.keymap.detune)


@dataclass(frozen=True)
class Instrument:
    volume: int
    pan: int
    priority: int
    bend_range: int  # Cents.
    sounds: tuple[Sound, ...]
    oscillators: tuple[int, ...] = (0,) * 8  # Tremolo and vibrato settings, which the game ignores.

    def sound_for(self, key: int, velocity: int) -> Sound | None:
        """The game's own binary search (seqplayer.c), which can miss a key in an unsorted list."""
        low, high = 1, len(self.sounds)
        while high >= low:
            middle = (low + high) // 2
            sound = self.sounds[middle - 1]
            k = sound.keymap
            if k.key_min <= key <= k.key_max and k.velocity_min <= velocity <= k.velocity_max:
                return sound
            if key < k.key_min or (velocity < k.velocity_min and key <= k.key_max):
                high = middle - 1
            else:
                low = middle + 1
        return None


@dataclass(frozen=True)
class Bank:
    sample_rate: int
    instruments: tuple[Instrument | None, ...]


@dataclass(frozen=True)
class SongSettings:
    volume: int
    tempo: int  # Beats per minute, unless the song sets its own; 0 leaves it.
    reverb: bool


@dataclass(frozen=True)
class EffectEntry:
    """One row of the sound effect table (audio.h:SoundData)."""
    sound: int  # 1-based sound in the bank; 0 is silent.
    volume: int
    min_volume: int
    pitch: int  # Percent.
    range: int
    priority: int
    unknown5: int = 0
    unknown9: int = 0


@dataclass(frozen=True)
class EngineSound:
    """Engine sounds of one character in one vehicle (audio_vehicle.h:VehicleSoundAsset)."""
    vehicle: int
    character: int
    sounds: tuple[int, int]  # 1-based sounds in the bank; 0 is none.


@dataclass(frozen=True)
class AudioData:
    music_bank: Bank
    effect_bank: Bank
    songs: tuple[bytes, ...] = field(repr=False)
    song_settings: tuple[SongSettings, ...] = field(repr=False)
    effects: tuple[EffectEntry, ...] = field(repr=False)
    engine_rows: tuple[bytes, ...] = field(repr=False)
    music_reverb: tuple[int, ...] = field(repr=False)
    song_names: tuple[str, ...] = field(repr=False)
    sound_names: tuple[str, ...] = field(repr=False)
    effect_names: tuple[str, ...] = field(repr=False)
    renamed: frozenset[int] = field(default=frozenset(), compare=False)  # Songs that are no longer the ROM's.

    @property
    def engines(self) -> tuple[EngineSound, ...]:
        return tuple(EngineSound(i // 10, i % 10, struct.unpack_from(">2H", raw)) for i, raw in enumerate(self.engine_rows))

    @property
    def sounds(self) -> tuple[Sound, ...]:
        """The sound-effect bank's sounds; the game counts them from 1."""
        instrument = self.effect_bank.instruments[0]
        assert instrument is not None
        return instrument.sounds


def _unpack(layout: str, data: bytes, offset: int) -> tuple[int, ...]:
    if offset < 0 or offset + struct.calcsize(layout) > len(data):
        raise AudioError(f"Audio data ends early (offset 0x{offset:X})")
    return struct.unpack_from(layout, data, offset)


class _BankReader:
    def __init__(self, bank: bytes, samples: bytes, number: int = -1) -> None:
        self.bank, self.samples, self.number = bank, samples, number
        self.waves: dict[int, Wave] = {}
        self.sounds: dict[int, Sound] = {}

    def read(self) -> Bank:
        magic, count = _unpack(">2h", self.bank, 0)
        if magic != BANK_MAGIC or count != 1:
            raise AudioError("Not a sound bank with one instrument set")
        offset = _unpack(">I", self.bank, 4)[0]
        instruments, _, _, rate, percussion = _unpack(">hBBiI", self.bank, offset)
        if percussion or not 0 < instruments <= 256 or not 4000 <= rate <= 48000:
            raise AudioError("Unsupported sound bank header")
        starts = _unpack(f">{instruments}I", self.bank, offset + 12)
        return Bank(rate, tuple(self.instrument(start) if start else None for start in starts))

    def instrument(self, offset: int) -> Instrument:
        values = _unpack(">12B2h", self.bank, offset)
        count = values[13]
        if not 0 < count <= 4096:
            raise AudioError("Invalid instrument sound count")
        starts = _unpack(f">{count}I", self.bank, offset + 16)
        return Instrument(values[0], values[1], values[2], values[12], tuple(self.sound(start) for start in starts),
                          tuple(values[4:12]))

    def sound(self, offset: int) -> Sound:
        if offset not in self.sounds:
            envelope, keymap, wave, pan, volume, _ = _unpack(">3I3B", self.bank, offset)
            self.sounds[offset] = Sound(Envelope(*_unpack(">3i2B", self.bank, envelope)),
                                        KeyMap(*_unpack(">5Bb", self.bank, keymap)), self.wave(wave), pan, volume)
        return self.sounds[offset]

    def wave(self, offset: int) -> Wave:
        if offset in self.waves:
            return self.waves[offset]
        base, length, kind, _ = _unpack(">Ii2B", self.bank, offset)
        if length <= 0 or base + length > len(self.samples) or kind not in (ADPCM, RAW16):
            raise AudioError(f"Invalid sample at 0x{offset:X}")
        loop_offset = _unpack(">I", self.bank, offset + 12)[0]
        loop = _unpack(">3I", self.bank, loop_offset) if loop_offset else None
        book: tuple[tuple[int, ...], ...] = ()
        if kind == ADPCM:
            book_offset = _unpack(">I", self.bank, offset + 16)[0]
            order, predictors = _unpack(">2i", self.bank, book_offset)
            if order != 2 or not 0 < predictors <= 16:
                raise AudioError("Unsupported sample codebook")
            values = _unpack(f">{16 * predictors}h", self.bank, book_offset + 8)
            book = tuple(values[i * 16:i * 16 + 16] for i in range(predictors))
        state = _unpack(">16h", self.bank, loop_offset + 12) if kind == ADPCM and loop and loop[2] else ()
        wave = Wave(base, self.samples[base:base + length], kind, book, loop if loop and loop[2] else None, state, self.number)
        if wave.loop and not wave.loop[0] < wave.loop[1] <= wave.length:
            raise AudioError(f"Invalid sample loop at 0x{offset:X}")
        self.waves[offset] = wave
        return wave


def _names(data: bytes, count: int) -> tuple[str, ...]:
    names = [part.decode("ascii", "replace").strip() for part in data.split(b"\0")[:count]]
    return tuple(names + [""] * (count - len(names)))


def load_audio(rom: RomImage) -> AudioData:
    return load_audio_sections(rom.section(AssetType.AUDIO_TABLE), rom.section(AssetType.AUDIO))


def load_audio_sections(table_raw: bytes, data: bytes) -> AudioData:
    table = _unpack(f">{SLOTS}I", table_raw, 0)
    ends = table[1:] + (len(data),)
    if any(start > end for start, end in zip(table, ends)) or ends[-1] > len(data):
        raise AudioError("The audio table is out of order")

    def slot(index: int) -> bytes:
        return data[table[index]:ends[index]]

    music = _BankReader(data[:table[0]], slot(0), 0).read()
    effects = _BankReader(slot(1), slot(2), 1).read()
    if len(effects.instruments) != 1 or effects.instruments[0] is None:
        raise AudioError("The sound-effect bank needs exactly one instrument")
    songs = slot(4)
    magic, count = _unpack(">2h", songs, 0)
    if magic != SONGS_MAGIC or not 0 < count <= 256:
        raise AudioError("Not a song file")
    sequences = []
    for offset, length in (_unpack(">2I", songs, 4 + i * 8) for i in range(count)):
        if offset + length > len(songs):
            raise AudioError("A song is outside the song file")
        sequences.append(songs[offset:offset + length])
    settings = tuple(SongSettings(v, t, bool(r)) for v, t, r in struct.iter_unpack(">3B", slot(5)[:len(slot(5)) // 3 * 3]))
    if len(settings) < count:
        raise AudioError("The song settings table is too short")
    raw_effects = slot(6)
    raw_effects = raw_effects[:len(raw_effects) // 10 * 10]  # The game divides too; the rest is padding.
    table_rows = tuple(EffectEntry(s, v, m, p, r, q, u5, u9)
                       for s, v, m, p, u5, r, q, u9 in struct.iter_unpack(">H4BH2B", raw_effects))
    sound_count = len(effects.instruments[0].sounds)
    if any(row.sound > sound_count for row in table_rows):
        raise AudioError("The sound effect table refers to a missing sound")
    engines = tuple(slot(7)[i:i + ENGINE_BYTES] for i in range(0, len(slot(7)) // ENGINE_BYTES * ENGINE_BYTES, ENGINE_BYTES))
    reverb = slot(8)[:8 + 32 * min(max(_unpack(">i", slot(8), 0)[0], 0), 16)]
    return AudioData(music, effects, tuple(sequences), settings[:count], table_rows, engines,
                     struct.unpack(f">{len(reverb) // 4}i", reverb[:len(reverb) // 4 * 4]),
                     _names(slot(10), count), tuple(n.removesuffix("_snd") for n in _names(slot(3)[4:], sound_count)),
                     _names(slot(9), len(table_rows)))


def decode_wave(wave: Wave) -> np.ndarray:
    """The sample as int16. ADPCM: 9-byte frames of a scale/predictor byte and 16 signed 4-bit steps.

    Every group of 8 outputs is a linear function of the two samples before it and its own
    8 steps, so each group is one integer matrix product, as on the N64's signal processor.
    """
    if wave.kind == RAW16:
        return np.frombuffer(wave.data[:len(wave.data) // 2 * 2], dtype=">i2").astype(np.int16)
    frames = np.frombuffer(wave.data[:len(wave.data) // 9 * 9], dtype=np.uint8).reshape(-1, 9)
    if not len(frames):
        return np.zeros(0, np.int16)
    scale, predictor = frames[:, 0] >> 4, frames[:, 0] & 15
    if predictor.max() >= len(wave.book):
        raise AudioError("A sample uses a missing predictor")
    steps = np.empty((len(frames), 16), np.int64)
    steps[:, 0::2], steps[:, 1::2] = frames[:, 1:] >> 4, frames[:, 1:] & 15
    steps = ((steps ^ 8) - 8) << np.minimum(scale, 12)[:, None]
    from_steps, first, second = [], [], []
    for coefficients in wave.book:
        matrix = np.zeros((8, 8), np.int64)
        for row in range(8):
            matrix[row, row] = 2048
            matrix[row, :row] = coefficients[8:8 + row][::-1]
        from_steps.append(matrix)
        first.append(coefficients[:8])
        second.append(coefficients[8:])
    groups = steps.reshape(-1, 8)
    which = np.repeat(predictor, 2)
    sums = np.einsum("nij,nj->ni", np.array(from_steps)[which], groups).tolist()
    output: list[int] = []
    older = newer = 0
    for total, index in zip(sums, which.tolist()):
        block = [(t + older * a + newer * b) >> 11 for t, a, b in zip(total, first[index], second[index])]
        block = [-32768 if v < -32768 else 32767 if v > 32767 else v for v in block]
        older, newer = block[6], block[7]
        output += block
    return np.array(output, np.int16)
