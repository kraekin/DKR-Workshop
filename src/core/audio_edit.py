"""Changes to the game's audio: replacing and adding parts, limits, and how projects store them. No Qt/OpenGL.

Every function returns a new AudioData; EditSession (session_audio.py) records them for undo.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
import math
import re
import struct
from typing import Any

from src.core.audio_bank import (ADPCM, ENGINE_BYTES, FOREVER, RAW16, SLOTS, AudioData, AudioError, Bank, EffectEntry, Envelope,
                                 Instrument, KeyMap, Sound, SongSettings, Wave)
from src.core.audio_sequence import song_info

MAX_SONGS = 255  # IDs are one byte, and the arrays end at 255.
MAX_INSTRUMENTS = 128  # A MIDI program is 0-127.
MAX_SOUNDS = 1023  # Sounds chain through a 10-bit link (sndp).
MAX_EFFECTS = 1023
MAX_WAVE = 4 * 1024 * 1024
# Main memory the audio may take beyond the original game (docs/FIXES_2026_12_PHASE15.md).
MEMORY_WARNING = 48 * 1024
MEMORY_LIMIT = 128 * 1024
GAME_RATE = 22050
DELAY_STEP = 33.333  # Milliseconds.


@dataclass(frozen=True)
class Memory:
    """Bytes of main memory the game keeps for audio data all the time (audio.c:audio_init)."""
    banks: int
    tables: int
    songs: int  # Two buffers as long as the longest song.

    @property
    def total(self) -> int:
        return self.banks + self.tables + self.songs


def memory(table: bytes, songs: tuple[bytes, ...]) -> Memory:
    words = struct.unpack_from(f">{SLOTS}I", table)
    longest = max(map(len, songs), default=0)
    return Memory(words[0] + words[2] - words[1], words[7] - words[5] + 12 * len(songs) + 4, 2 * (longest + (longest & 1)))


def _swap(items: tuple[Any, ...], index: int, value: Any) -> tuple[Any, ...]:
    """Replaces one item, or adds it at the end."""
    if not 0 <= index <= len(items):
        raise AudioError("That entry does not exist")
    return items[:index] + (value,) + items[index + 1:]


def rom_name(text: str) -> str:
    """Names are kept in the ROM as plain ASCII, and the game never reads them."""
    clean = re.sub(r"[^A-Za-z0-9 _\-.]+", "_", text).strip()[:31].rstrip()
    return clean or "Untitled"


def set_song(audio: AudioData, index: int, song: bytes, settings: SongSettings, name: str) -> AudioData:
    if index == 0:
        raise AudioError("Song 0 means no music and cannot be replaced")
    return replace(audio, songs=_swap(audio.songs, index, song), song_settings=_swap(audio.song_settings, index, settings),
                   song_names=_swap(audio.song_names, index, rom_name(name)), renamed=audio.renamed | {index})


def set_song_settings(audio: AudioData, index: int, settings: SongSettings) -> AudioData:
    return replace(audio, song_settings=_swap(audio.song_settings, index, settings))


def set_instrument(audio: AudioData, index: int, instrument: Instrument | None) -> AudioData:
    bank = audio.music_bank
    return replace(audio, music_bank=replace(bank, instruments=_swap(bank.instruments, index, instrument)))


def set_sound(audio: AudioData, number: int, sound: Sound, name: str | None = None) -> AudioData:
    """`number` counts from 1, as everywhere in the game; one past the last adds a sound."""
    holder = audio.effect_bank.instruments[0]
    assert holder is not None
    sounds = _swap(holder.sounds, number - 1, sound)
    names = audio.sound_names if name is None else _swap(audio.sound_names, number - 1, rom_name(name))
    return replace(audio, effect_bank=replace(audio.effect_bank, instruments=(replace(holder, sounds=sounds),)), sound_names=names)


def set_effect(audio: AudioData, index: int, entry: EffectEntry, name: str | None = None) -> AudioData:
    names = audio.effect_names if name is None else _swap(audio.effect_names, index, rom_name(name))
    return replace(audio, effects=_swap(audio.effects, index, entry), effect_names=names)


def set_engine(audio: AudioData, index: int, raw: bytes) -> AudioData:
    return replace(audio, engine_rows=_swap(audio.engine_rows, index, raw))


def tuning(key: float, rate: float) -> tuple[int, int]:
    """The key map's base key and detune for a recording of `key` stored at `rate` points per second."""
    value = key + 12 * math.log2(GAME_RATE / rate)
    base = min(max(math.floor(value + 0.5), 0), 127)
    return base, min(max(round((base - value) * 100), -128), 127)


def instrument_sound(wave: Wave, rate: float, key: float, old: Sound | None = None) -> Sound:
    """A sample for an instrument; `old` keeps its keys, volume and fades."""
    base, detune = tuning(key, rate)
    if old is not None:
        return replace(old, wave=wave, keymap=replace(old.keymap, key_base=base, detune=detune))
    # Most stock instruments start at once, hold, and fade out in 3 ms.
    return Sound(Envelope(0, -1, 3000, 127, 127), KeyMap(0, 127, 0, 127, base, detune), wave, 64, 127)


def effect_sound(wave: Wave, rate: float, old: Sound | None = None) -> Sound:
    """A sound for effects. Like the stock ones, it ends with its sample, or repeats until stopped when it loops."""
    cents = 1200 * math.log2(rate / GAME_RATE)
    semitones = round(cents / 100)
    detune = round(cents - semitones * 100)
    # The game divides the decay by the pitch (audiosfx.c:408), so it is stored as if the sample played at full rate.
    decay = -1 if wave.loop else round(wave.length / GAME_RATE * 1_000_000)
    if old is None:
        return Sound(Envelope(0, decay, 1000, 127, 127), KeyMap(0, 0, 0, 0, 60 + semitones, detune), wave, 64, 127)
    keymap = replace(old.keymap, key_base=60 + semitones, detune=old.keymap.detune if old.slides else detune)
    return replace(old, wave=wave, envelope=replace(old.envelope, decay=decay), keymap=keymap)


def sorted_zones(instrument: Instrument) -> Instrument:
    """The game finds a key by binary search, so samples have to be in key order."""
    return replace(instrument, sounds=tuple(sorted(instrument.sounds, key=lambda s: (s.keymap.key_min, s.keymap.velocity_min))))


def add_zone(instrument: Instrument, zone: int, sound: Sound) -> tuple[Instrument, int]:
    """Gives the upper half of a sample's keys to a new sample. Returns the instrument and the new sample's row."""
    old = instrument.sounds[zone]
    low, high = old.keymap.key_min, old.keymap.key_max
    if high <= low:
        raise AudioError("That sample covers one key, so it cannot be split. Choose a sample with more keys.")
    middle = (low + high) // 2
    shares = [i for i, s in enumerate(instrument.sounds) if (s.keymap.key_min, s.keymap.key_max) == (low, high)]
    sounds = [replace(s, keymap=replace(s.keymap, key_max=middle)) if i in shares else s for i, s in enumerate(instrument.sounds)]
    new = replace(sound, keymap=replace(sound.keymap, velocity_min=0, velocity_max=127, key_min=middle + 1, key_max=high))
    sounds.insert(shares[-1] + 1, new)
    return replace(instrument, sounds=tuple(sounds)), shares[-1] + 1


def overlap(instrument: Instrument) -> int | None:
    """The first key two samples both claim at the same loudness."""
    zones = [s.keymap for s in instrument.sounds]
    for i, a in enumerate(zones):
        for b in zones[i + 1:]:
            if max(a.key_min, b.key_min) <= min(a.key_max, b.key_max) and max(a.velocity_min, b.velocity_min) <= min(
                    a.velocity_max, b.velocity_max):
                return max(a.key_min, b.key_min)
    return None


def set_zone(instrument: Instrument, zone: int, sound: Sound) -> Instrument:
    moved = sound.keymap != instrument.sounds[zone].keymap
    out = replace(instrument, sounds=_swap(instrument.sounds, zone, sound))
    if moved:
        out = sorted_zones(out)
        clash = overlap(out)
        if clash is not None and overlap(instrument) is None:
            raise AudioError(f"Key {clash} already belongs to another sample. Change that sample's keys first.")
    return out


def change_sound(sound: Sound, changes: Mapping[str, int]) -> Sound:
    """Applies edited values by name; times are in milliseconds."""
    e, k, volume, pan = sound.envelope, sound.keymap, sound.volume, sound.pan
    for key, value in changes.items():
        if key == "volume":
            volume = value
        elif key == "pan":
            pan = value
        elif key == "attack":
            e = replace(e, attack=value * 1000)
        elif key == "release":
            e = replace(e, release=value * 1000)
        elif key == "decay":
            e = replace(e, decay=-1 if value < 0 else value * 1000)
        elif key == "attack_volume":
            e = replace(e, attack_volume=value)
        elif key == "decay_volume":
            e = replace(e, decay_volume=value)
        elif key == "next_sound":  # A 10-bit number split over two bytes (audiosfx.c).
            k = replace(k, velocity_min=value & 0xFF, key_min=k.key_min & 0x3F | (value >> 8) << 6)
        elif key == "delay":
            k = replace(k, velocity_max=round(value / DELAY_STEP))
        elif key == "semitones":
            k = replace(k, key_base=value + 60)
        elif key == "key_min":
            k = replace(k, key_min=value)
        elif key == "key_max":
            k = replace(k, key_max=value)
        elif key == "key_base":
            k = replace(k, key_base=value)
        elif key == "detune":
            k = replace(k, detune=value)
        else:
            raise AudioError(f"Unknown value {key}")
    return Sound(e, k, sound.wave, pan, volume)


def new_instrument(sound: Sound) -> Instrument:
    return Instrument(127, 64, 5, 200, (sound,))


def new_effect(sound: int) -> EffectEntry:
    return EffectEntry(sound, 127, 0, 100, 1500, 64)


def free_instrument(audio: AudioData) -> int:
    """The first unused slot no song plays, or -1."""
    used = {program for song in audio.songs for _, programs in song_info(song).programs for program in programs}
    return next((i for i, x in enumerate(audio.music_bank.instruments) if placeholder(x) and i not in used), -1)


def placeholder(instrument: Instrument | None) -> bool:
    """An unused slot: its sample answers to key 0 only."""
    return instrument is None or all(s.keymap.key_max == 0 for s in instrument.sounds)


def _within(value: object, low: int, high: int, what: str) -> None:
    if type(value) is not int or not low <= value <= high:
        raise AudioError(f"{what}: expected {low} to {high}")


def _check_wave(wave: Wave, where: str) -> None:
    if wave.bank >= 0:
        return  # The ROM's own sample.
    if wave.kind not in (ADPCM, RAW16) or not 0 < len(wave.data) <= MAX_WAVE:
        raise AudioError(f"{where}: invalid sample")
    if wave.kind == ADPCM:
        if len(wave.data) % 9 or not 1 <= len(wave.book) <= 8 or any(
                len(row) != 16 or any(not -32768 <= v <= 32767 for v in row) for row in wave.book):
            raise AudioError(f"{where}: invalid sample")
        if any(value & 15 >= len(wave.book) or value >> 4 > 12 for value in wave.data[::9]):
            raise AudioError(f"{where}: invalid sample")
    elif len(wave.data) % 2:
        raise AudioError(f"{where}: invalid sample")
    if wave.loop is not None:
        start, end, count = wave.loop
        if not 0 <= start < end <= wave.length or end - start < 16 or count != FOREVER:
            raise AudioError(f"{where}: invalid loop")
        if wave.kind == ADPCM and (len(wave.state) != 16 or any(not -32768 <= v <= 32767 for v in wave.state)):
            raise AudioError(f"{where}: invalid loop state")


def _check_sound(sound: Sound, where: str) -> None:
    e, k = sound.envelope, sound.keymap
    for value, what in ((e.attack, "fade in"), (e.release, "fade out")):
        _within(value, 0, 60_000_000, f"{where} {what}")
    _within(e.decay, -1, 2_000_000_000, f"{where} hold")
    for value, what in ((e.attack_volume, "start volume"), (e.decay_volume, "end volume"), (sound.pan, "pan"), (sound.volume, "volume")):
        _within(value, 0, 127, f"{where} {what}")
    for value in (k.velocity_min, k.velocity_max, k.key_min, k.key_max, k.key_base):
        _within(value, 0, 255, f"{where} key map")
    _within(k.detune, -128, 127, f"{where} tuning")
    _check_wave(sound.wave, where)


def validate(audio: AudioData, stock: AudioData) -> None:
    """Everything the game reads without checking. Parts that are still the ROM's own are not looked at again."""
    if not len(stock.songs) <= len(audio.songs) <= MAX_SONGS or len(audio.song_settings) != len(audio.songs) or (
            len(audio.song_names) != len(audio.songs)):
        raise AudioError(f"The game can hold {MAX_SONGS} songs")
    for index, song in enumerate(audio.songs):
        if index >= len(stock.songs) or song != stock.songs[index]:
            if not song_info(song).notes:
                raise AudioError(f"Song {index} has no notes")
    for index, settings in enumerate(audio.song_settings):
        _within(settings.volume, 0, 127, f"Song {index} volume")
        _within(settings.tempo, 0, 255, f"Song {index} tempo")
    bank = audio.music_bank
    if not len(stock.music_bank.instruments) <= len(bank.instruments) <= MAX_INSTRUMENTS or bank.sample_rate != stock.music_bank.sample_rate:
        raise AudioError(f"The game can hold {MAX_INSTRUMENTS} instruments")
    for index, instrument in enumerate(bank.instruments):
        original = stock.music_bank.instruments[index] if index < len(stock.music_bank.instruments) else None
        if instrument is original or instrument == original:
            continue
        where = f"Instrument {index}"
        if instrument is None or not 1 <= len(instrument.sounds) <= 128 or len(instrument.oscillators) != 8:
            raise AudioError(f"{where} needs at least one sample")
        for value, what in ((instrument.volume, "volume"), (instrument.pan, "pan"), (instrument.priority, "priority")):
            _within(value, 0, 127, f"{where} {what}")
        _within(instrument.bend_range, 0, 2400, f"{where} bend range")
        for sound in instrument.sounds:
            _check_sound(sound, where)
            if original is None or sound not in original.sounds:
                k = sound.keymap
                if k.key_min > k.key_max or k.key_max > 127 or k.key_base > 127 or k.velocity_min > k.velocity_max:
                    raise AudioError(f"{where}: a sample's lowest key is above its highest")
    if len(audio.effect_bank.instruments) != 1 or audio.effect_bank.instruments[0] is None:
        raise AudioError("The sound effect bank must hold one list of sounds")
    if not len(stock.sounds) <= len(audio.sounds) <= MAX_SOUNDS or len(audio.sound_names) != len(audio.sounds):
        raise AudioError(f"The game can hold {MAX_SOUNDS} sounds")
    for number, sound in enumerate(audio.sounds, 1):
        if number <= len(stock.sounds) and (sound is stock.sounds[number - 1] or sound == stock.sounds[number - 1]):
            continue
        _check_sound(sound, f"Sound {number}")
        seen, link = {number}, sound.next_sound
        while link:
            if link > len(audio.sounds) or link in seen:
                raise AudioError(f"Sound {number} starts a sound that does not exist or itself")
            seen.add(link)
            link = audio.sounds[link - 1].next_sound
    if not len(stock.effects) <= len(audio.effects) <= MAX_EFFECTS or len(audio.effect_names) != len(audio.effects):
        raise AudioError(f"The game can hold {MAX_EFFECTS} sound effects")
    for index, row in enumerate(audio.effects):
        where = f"Sound effect {index}"
        _within(row.sound, 0, len(audio.sounds), f"{where} sound")
        for value, what in ((row.volume, "volume"), (row.min_volume, "minimum volume"), (row.pitch, "pitch"), (row.unknown5, "byte 5"),
                            (row.priority, "priority"), (row.unknown9, "byte 9")):
            _within(value, 0, 255, f"{where} {what}")
        _within(row.range, 0, 65535, f"{where} range")
        if row.sound:
            # sndp_handle_event stores decay time / speed in 32 bits; a larger result stops the game (audiosfx.c:408).
            sound = audio.sounds[row.sound - 1]
            speed = 2 ** (sound.effect_cents / 1200) * row.pitch / 100
            if not row.pitch or sound.envelope.decay / speed >= 2 ** 31:
                raise AudioError(f"{where} would crash the game: its pitch of {row.pitch}% is too low")
    if len(audio.engine_rows) != len(stock.engine_rows) or any(len(raw) != ENGINE_BYTES for raw in audio.engine_rows):
        raise AudioError("The engine sound table must keep its size")
    if any(sound > len(audio.sounds) for engine in audio.engines for sound in engine.sounds):
        raise AudioError("An engine uses a sound that does not exist")
    if audio.music_reverb != stock.music_reverb:
        validate_reverb(audio.music_reverb, stock.music_reverb)


def validate_reverb(values: tuple[int, ...], stock: tuple[int, ...]) -> None:
    """The delay line keeps its length, so reverb always takes the same memory."""
    if len(values) != len(stock) or values[:2] != stock[:2]:
        raise AudioError("The reverb must keep its size")
    for at in range(2, len(values), 8):
        start, end, *gains = values[at:at + 8]
        if not 0 <= start < end <= values[1] or (end - start) % 8 or start % 8:
            raise AudioError("Reverb delays must be multiples of 8 inside the delay line")
        for gain in gains[:3]:
            _within(gain, -32768, 32767, "Reverb strength")
        if values[at + 5:at + 8] != stock[at + 5:at + 8]:
            raise AudioError("Reverb modulation and filters cannot be edited")


def differences(stock: AudioData, audio: AudioData) -> tuple[str, ...]:
    """What changed, for the export report."""
    rows: list[str] = []

    def changed(old: tuple[Any, ...], new: tuple[Any, ...]) -> list[int]:
        return [i for i, value in enumerate(new) if i >= len(old) or value is not old[i] and value != old[i]]
    for index in changed(stock.songs, audio.songs):
        info = song_info(audio.songs[index])
        size = f"{len(audio.songs[index]):,} B, {info.notes:,} notes"
        rows.append(f"Song {index} ({audio.song_names[index]}): " + (f"{len(stock.songs[index]):,} B → {size}"
                                                                    if index < len(stock.songs) else f"new, {size}"))
    for index in changed(stock.song_settings, audio.song_settings):
        s = audio.song_settings[index]
        rows.append(f"Song {index} settings: volume {s.volume}, tempo {s.tempo}, reverb {'on' if s.reverb else 'off'}")
    for index in changed(stock.music_bank.instruments, audio.music_bank.instruments):
        instrument = audio.music_bank.instruments[index]
        rows.append(f"Instrument {index}: {len(instrument.sounds) if instrument else 0} sample(s)")
    for index in changed(stock.sounds, audio.sounds):
        rows.append(f"Sound {index + 1} ({audio.sound_names[index]}): {len(audio.sounds[index].wave.data):,} B sample")
    for index in changed(stock.effects, audio.effects):
        rows.append(f"Sound effect {index} ({audio.effect_names[index]}): sound {audio.effects[index].sound}")
    rows.extend(f"Engine sounds: vehicle {index // 10}, character {index % 10}" for index in changed(stock.engine_rows, audio.engine_rows))
    if stock.music_reverb != audio.music_reverb:
        rows.append("Music reverb changed")
    return tuple(rows)


# Projects -----------------------------------------------------------------------------
# Only changes are stored. The ROM's own samples are named by bank and offset, so no game audio is copied.

class _Waves:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.known: dict[Wave, int] = {}

    def put(self, wave: Wave) -> Any:
        if wave.bank >= 0:
            return [wave.bank, wave.offset]
        if wave not in self.known:
            self.known[wave] = len(self.rows)
            self.rows.append({"kind": wave.kind, "data": wave.data.hex(), "book": [list(row) for row in wave.book],
                              "loop": list(wave.loop) if wave.loop else None, "state": list(wave.state)})
        return self.known[wave]


def _sound_row(sound: Sound, waves: _Waves) -> dict[str, Any]:
    e, k = sound.envelope, sound.keymap
    return {"envelope": [e.attack, e.decay, e.release, e.attack_volume, e.decay_volume],
            "keys": [k.velocity_min, k.velocity_max, k.key_min, k.key_max, k.key_base, k.detune],
            "wave": waves.put(sound.wave), "pan": sound.pan, "volume": sound.volume}


def _changes(old: tuple[Any, ...], new: tuple[Any, ...]) -> list[tuple[int, Any]]:
    return [(i, value) for i, value in enumerate(new) if i >= len(old) or value is not old[i] and value != old[i]]


def document(stock: AudioData, audio: AudioData) -> dict[str, Any]:
    waves = _Waves()
    out: dict[str, Any] = {
        "songs": [[i, song.hex()] for i, song in _changes(stock.songs, audio.songs)],
        "song_settings": [[i, s.volume, s.tempo, int(s.reverb)] for i, s in _changes(stock.song_settings, audio.song_settings)],
        "instruments": [[i, {"values": [x.volume, x.pan, x.priority, x.bend_range], "oscillators": list(x.oscillators),
                             "sounds": [_sound_row(s, waves) for s in x.sounds]}]
                        for i, x in _changes(stock.music_bank.instruments, audio.music_bank.instruments)],
        "sounds": [[i, _sound_row(s, waves)] for i, s in _changes(stock.sounds, audio.sounds)],
        "effects": [[i, r.sound, r.volume, r.min_volume, r.pitch, r.range, r.priority, r.unknown5, r.unknown9]
                    for i, r in _changes(stock.effects, audio.effects)],
        "engines": [[i, raw.hex()] for i, raw in _changes(stock.engine_rows, audio.engine_rows)],
        "song_names": [[i, n] for i, n in _changes(stock.song_names, audio.song_names)],
        "sound_names": [[i, n] for i, n in _changes(stock.sound_names, audio.sound_names)],
        "effect_names": [[i, n] for i, n in _changes(stock.effect_names, audio.effect_names)],
        "reverb": list(audio.music_reverb) if audio.music_reverb != stock.music_reverb else []}
    out["waves"] = waves.rows
    return {key: value for key, value in out.items() if value}


def _integers(value: object, count: int | None, low: int = -2 ** 31, high: int = 2 ** 32 - 1) -> list[int]:
    if not isinstance(value, list) or (count is not None and len(value) != count) or len(value) > 4096 or any(
            type(v) is not int or not low <= v <= high for v in value):
        raise AudioError("Invalid audio values in the project")
    return value


def _bytes(value: object, limit: int = MAX_WAVE) -> bytes:
    if not isinstance(value, str) or len(value) > 2 * limit:
        raise AudioError("Invalid audio data in the project")
    try:
        return bytes.fromhex(value)
    except ValueError as error:
        raise AudioError("Invalid audio data in the project") from error


def _apply(old: tuple[Any, ...], rows: object, limit: int, read: Any) -> tuple[Any, ...]:
    """Rows are [index, …] in increasing order; new entries follow the stock ones without gaps."""
    if not isinstance(rows, list) or len(rows) > limit:
        raise AudioError("Invalid audio list in the project")
    out, last = list(old), -1
    for row in rows:
        if not isinstance(row, list) or len(row) < 2 or type(row[0]) is not int or not last < row[0] <= len(out) or row[0] >= limit:
            raise AudioError("Invalid audio entry in the project")
        last = row[0]
        value = read(row[1:])
        out[last:last + 1] = [value]
    return tuple(out)


def from_document(stock: AudioData, value: object) -> AudioData:
    known = {"songs", "song_settings", "instruments", "sounds", "effects", "engines", "song_names", "sound_names", "effect_names",
             "reverb", "waves"}
    if not isinstance(value, dict) or not value or not set(value) <= known:
        raise AudioError("Invalid audio edits in the project")
    own = {(s.wave.bank, s.wave.offset): s.wave for bank in (stock.music_bank, stock.effect_bank)
           for x in bank.instruments if x for s in x.sounds}
    rows = value.get("waves", [])
    if not isinstance(rows, list) or len(rows) > 4096:
        raise AudioError("Invalid audio samples in the project")
    added: list[Wave] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("book"), list) or len(row["book"]) > 8:
            raise AudioError("Invalid audio sample in the project")
        loop = row.get("loop")
        added.append(Wave(0, _bytes(row.get("data")), _integers([row.get("kind")], 1)[0],
                          tuple(tuple(_integers(line, 16)) for line in row["book"]),
                          None if loop is None else tuple(_integers(loop, 3)),  # type: ignore[arg-type]
                          tuple(_integers(row.get("state"), None))))

    def sound(row: Any) -> Sound:
        if not isinstance(row, dict):
            raise AudioError("Invalid audio sound in the project")
        ref = row.get("wave")
        if type(ref) is int and 0 <= ref < len(added):
            wave = added[ref]
        else:
            found = own.get(tuple(_integers(ref, 2)))  # type: ignore[arg-type]
            if found is None:
                raise AudioError("A project sound uses a sample the ROM does not have")
            wave = found
        pan, volume = _integers([row.get("pan"), row.get("volume")], 2)
        return Sound(Envelope(*_integers(row.get("envelope"), 5)), KeyMap(*_integers(row.get("keys"), 6)), wave, pan, volume)

    def instrument(row: Any) -> Instrument:
        body = row[0]
        if not isinstance(body, dict) or not isinstance(body.get("sounds"), list) or len(body["sounds"]) > 128:
            raise AudioError("Invalid instrument in the project")
        volume, pan, priority, bend = _integers(body.get("values"), 4)
        return Instrument(volume, pan, priority, bend, tuple(sound(s) for s in body["sounds"]),
                          tuple(_integers(body.get("oscillators"), 8, 0, 255)))

    def effect(row: Any) -> EffectEntry:
        return EffectEntry(*_integers(row, 8, 0, 65535))

    def settings(row: Any) -> SongSettings:
        volume, tempo, reverb = _integers(row, 3, 0, 255)
        return SongSettings(volume, tempo, bool(reverb))

    def name(row: Any) -> str:
        if not isinstance(row[0], str) or rom_name(row[0]) != row[0]:
            raise AudioError("Invalid audio name in the project")
        return row[0]
    holder = stock.effect_bank.instruments[0]
    assert holder is not None

    def part(key: str, old: tuple[Any, ...], limit: int, read: Any) -> tuple[Any, ...]:
        return _apply(old, value.get(key, []), limit, read)
    sounds = part("sounds", holder.sounds, MAX_SOUNDS, lambda row: sound(row[0]))
    audio = AudioData(
        replace(stock.music_bank, instruments=part("instruments", stock.music_bank.instruments, MAX_INSTRUMENTS, instrument)),
        Bank(stock.effect_bank.sample_rate, (replace(holder, sounds=sounds),)),
        part("songs", stock.songs, MAX_SONGS, lambda row: _bytes(row[0], 0xFFFF)),
        part("song_settings", stock.song_settings, MAX_SONGS, settings),
        part("effects", stock.effects, MAX_EFFECTS, effect),
        part("engines", stock.engine_rows, len(stock.engine_rows), lambda row: _bytes(row[0], ENGINE_BYTES)),
        tuple(_integers(value["reverb"], len(stock.music_reverb))) if "reverb" in value else stock.music_reverb,
        part("song_names", stock.song_names, MAX_SONGS, name), part("sound_names", stock.sound_names, MAX_SOUNDS, name),
        part("effect_names", stock.effect_names, MAX_EFFECTS, name))
    audio = replace(audio, renamed=frozenset(i for i, _ in _changes(stock.songs, audio.songs)))
    validate(audio, stock)
    return audio


def new_bytes(before: AudioData, after: AudioData) -> int:
    """About how much memory an undo step holds beyond the audio before it."""
    old = {id(song) for song in before.songs}
    waves = {id(s.wave) for bank in (before.music_bank, before.effect_bank) for x in bank.instruments if x for s in x.sounds}
    return 65536 + sum(len(song) for song in after.songs if id(song) not in old) + sum(
        len(wave.data) for wave in {id(s.wave): s.wave for bank in (after.music_bank, after.effect_bank)
                                    for x in bank.instruments if x for s in x.sounds}.values() if id(wave) not in waves)


def revert_song(audio: AudioData, stock: AudioData, index: int) -> AudioData:
    return replace(audio, songs=_swap(audio.songs, index, stock.songs[index]),
                   song_settings=_swap(audio.song_settings, index, stock.song_settings[index]),
                   song_names=_swap(audio.song_names, index, stock.song_names[index]), renamed=audio.renamed - {index})


def drop_song(audio: AudioData) -> AudioData:
    return replace(audio, songs=audio.songs[:-1], song_settings=audio.song_settings[:-1], song_names=audio.song_names[:-1],
                   renamed=audio.renamed - {len(audio.songs) - 1})


def drop_sound(audio: AudioData) -> AudioData:
    """Removes the last sound; anything still using it makes validate() refuse."""
    holder = audio.effect_bank.instruments[0]
    assert holder is not None
    return replace(audio, effect_bank=replace(audio.effect_bank, instruments=(replace(holder, sounds=holder.sounds[:-1]),)),
                   sound_names=audio.sound_names[:-1])


def drop_effect(audio: AudioData) -> AudioData:
    return replace(audio, effects=audio.effects[:-1], effect_names=audio.effect_names[:-1])


def sound_users(audio: AudioData) -> Mapping[int, int]:
    """How many effects, engines and other sounds use each sound number."""
    users: dict[int, int] = {}
    for number in [*(row.sound for row in audio.effects), *(s for engine in audio.engines for s in engine.sounds),
                   *(sound.next_sound for sound in audio.sounds)]:
        if number:
            users[number] = users.get(number, 0) + 1
    return users
