"""Writes an edited AudioData back into sections 38 and 39. No Qt/OpenGL.

Parts that did not change keep their stored bytes. A changed bank is laid out again: its own samples stay
in order (unused ones are dropped), new samples follow, and equal envelopes, key maps, books and loops are
stored once. `build_sections` reads its result back and refuses any difference.
"""
from __future__ import annotations

from collections.abc import Hashable
import struct

from src.core.audio_bank import (ADPCM, BANK_MAGIC, SLOTS, SONGS_MAGIC, AudioData, AudioError, Bank, Instrument, Sound, Wave,
                                 load_audio_sections)


def _pad(data: bytes, size: int = 16) -> bytes:
    return data + bytes(-len(data) % size)


def _waves(bank: Bank) -> list[Wave]:
    return [sound.wave for instrument in bank.instruments if instrument for sound in instrument.sounds]


class _BankWriter:
    """An ALBankFile and its sample data (bnkf.c turns the offsets into pointers when the game loads it)."""

    def __init__(self, number: int) -> None:
        self.number = number
        self.bank = bytearray()
        self.places: dict[Hashable, int] = {}
        self.wave_bases: dict[Wave, int] = {}

    def put(self, key: Hashable, data: bytes, align: int = 4) -> int:
        """Stores data once per key."""
        if key not in self.places:
            self.bank += bytes(-len(self.bank) % align)
            self.places[key] = len(self.bank)
            self.bank += data
        return self.places[key]

    def samples(self, waves: list[Wave], stock: bytes, stock_waves: list[Wave]) -> bytes:
        own = sorted({w.offset: w for w in waves if w.bank == self.number}.values(), key=lambda w: w.offset)
        new = [w for w in dict.fromkeys(waves) if w.bank != self.number]
        out = bytearray()
        if len(own) == len({w.offset for w in stock_waves}):
            out += stock  # Every stored sample is still used.
            self.wave_bases.update((w, w.offset) for w in own)
        else:
            for wave in own:
                out += bytes(-len(out) % 8)
                self.wave_bases[wave] = len(out)
                out += wave.data
        for wave in new:
            if wave not in self.wave_bases:
                out += bytes(-len(out) % 16)
                self.wave_bases[wave] = len(out)
                out += wave.data
        return bytes(out)

    def wave(self, wave: Wave) -> int:
        if wave.kind == ADPCM:
            loop = 0
            if wave.loop is not None:
                loop = self.put(("loop", wave.loop, wave.state), struct.pack(">3I16h", *wave.loop, *wave.state))
            values = [value for row in wave.book for value in row]
            # The signal processor loads the book directly, so it has to be 8-byte aligned.
            book = self.put(("book", wave.book), struct.pack(f">2i{len(values)}h", 2, len(wave.book), *values), 8)
            tail = struct.pack(">2I", loop, book)
        else:
            loop = self.put(("raw loop", wave.loop), struct.pack(">3I", *wave.loop)) if wave.loop is not None else 0
            tail = struct.pack(">2I", loop, 0)
        return self.put(("wave", wave), struct.pack(">Ii2B2x", self.wave_bases[wave], len(wave.data), wave.kind, 0) + tail)

    def sound(self, sound: Sound) -> int:
        e, k = sound.envelope, sound.keymap
        envelope = self.put(e, struct.pack(">3i2B2x", e.attack, e.decay, e.release, e.attack_volume, e.decay_volume))
        keymap = self.put(k, struct.pack(">5Bb2x", k.velocity_min, k.velocity_max, k.key_min, k.key_max, k.key_base, k.detune))
        wave = self.wave(sound.wave)
        return self.put(sound, struct.pack(">3I3Bx", envelope, keymap, wave, sound.pan, sound.volume, 0))

    def instrument(self, instrument: Instrument) -> int:
        offsets = [self.sound(sound) for sound in instrument.sounds]
        return self.put(instrument, struct.pack(">12B2h", instrument.volume, instrument.pan, instrument.priority, 0,
                                                *instrument.oscillators, instrument.bend_range, len(offsets))
                        + struct.pack(f">{len(offsets)}I", *offsets))

    def build(self, bank: Bank, stock: Bank, stock_samples: bytes) -> tuple[bytes, bytes]:
        samples = _pad(self.samples(_waves(bank), stock_samples, _waves(stock)))
        self.bank += struct.pack(">2hI", BANK_MAGIC, 1, 8)
        count = len(bank.instruments)
        table = len(self.bank) + 12
        self.bank += struct.pack(">hBBiI", count, 0, 0, bank.sample_rate, 0) + bytes(4 * count)
        for index, instrument in enumerate(bank.instruments):
            if instrument is not None:
                offset = self.instrument(instrument)
                struct.pack_into(">I", self.bank, table + 4 * index, offset)
        return _pad(bytes(self.bank)), samples


def _names(names: tuple[str, ...], suffix: bytes = b"\0") -> bytes:
    return b"".join(name.encode("ascii", "replace") + suffix for name in names)


def _songs(songs: tuple[bytes, ...]) -> bytes:
    head = len(_pad(bytes(4 + 8 * len(songs))))
    table, body = struct.pack(">2h", SONGS_MAGIC, len(songs)), b""
    for song in songs:
        table += struct.pack(">2I", head + len(body), len(song))
        body += _pad(song)
    return _pad(table) + body


def build_sections(table: bytes, data: bytes, stock: AudioData, audio: AudioData) -> tuple[bytes, bytes]:
    """The two sections for `audio`, starting from the stored sections `stock` was read from."""
    if audio == stock:
        return table, data
    words = list(struct.unpack_from(f">{SLOTS}I", table))
    ends = words[1:] + [len(data)]
    parts = [data[:words[0]]] + [data[start:end] for start, end in zip(words, ends)]
    if audio.music_bank != stock.music_bank:
        parts[0], parts[1] = _BankWriter(0).build(audio.music_bank, stock.music_bank, parts[1])
    if audio.effect_bank != stock.effect_bank:
        parts[2], parts[3] = _BankWriter(1).build(audio.effect_bank, stock.effect_bank, parts[3])
    if audio.sound_names != stock.sound_names:
        parts[4] = struct.pack(">I", len(audio.sound_names)) + _names(audio.sound_names, b"_snd\n\0")
    if audio.songs != stock.songs:
        parts[5] = _songs(audio.songs)
    if audio.song_settings != stock.song_settings:
        parts[6] = b"".join(struct.pack(">3B", s.volume, s.tempo, s.reverb) for s in audio.song_settings)
    if audio.effects != stock.effects:
        parts[7] = b"".join(struct.pack(">H4BH2B", e.sound, e.volume, e.min_volume, e.pitch, e.unknown5, e.range, e.priority, e.unknown9)
                            for e in audio.effects)
    if audio.engine_rows != stock.engine_rows:
        parts[8] = b"".join(audio.engine_rows)
    if audio.music_reverb != stock.music_reverb:
        parts[9] = struct.pack(f">{len(audio.music_reverb)}i", *audio.music_reverb)
    if audio.effect_names != stock.effect_names:
        parts[10] = _names(audio.effect_names)
    if audio.song_names != stock.song_names:
        parts[11] = _names(audio.song_names)
    offsets, output = [], bytearray()
    for index, part in enumerate(parts):
        if index:
            offsets.append(len(output))
        # The game counts the sound effects from the size, so padding must stay shorter than a 10-byte row.
        output += _pad(part, 8 if index == 7 else 16)
    new_table = struct.pack(f">{SLOTS}I", *offsets) + table[4 * SLOTS:]
    if load_audio_sections(new_table, bytes(output)) != audio:
        raise AudioError("The rebuilt audio does not read back the same")
    return new_table, bytes(output)
