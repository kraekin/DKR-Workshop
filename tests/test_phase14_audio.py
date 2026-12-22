"""Phase 14: audio banks, samples, songs, MIDI/WAV export, the preview synthesizer and the Audio Browser."""
from __future__ import annotations

import io
from pathlib import Path
import struct
import time
import wave as wave_module

import numpy as np
import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from src.core import audio_sequence as seq
from src.core import audio_synth as synth
from src.core.audio_bank import (ADPCM, RAW16, AudioData, AudioError, Bank, EffectEntry, Envelope, Instrument, KeyMap,
                                 SongSettings, Sound, Wave, _BankReader, decode_wave, load_audio)
from src.core.audio_export import export_all, file_name, song_name
from src.core.editing import EditSession
from src.core.rom import AssetType, RomImage


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture(scope="module")
def audio(rom: RomImage) -> AudioData:
    return load_audio(rom)


def song_bytes(*tracks: bytes, division: int = 384) -> bytes:
    offsets, body = [], b""
    for track in tracks:
        offsets.append(seq.HEADER + len(body))
        body += track
    return struct.pack(">16I", *offsets, *[0] * (16 - len(tracks))) + struct.pack(">I", division) + body


TEMPO = b"\x00\xff\x51\x07\xa1\x20"  # 500,000 microseconds per beat.
END = b"\xff\x2f"


def tone_audio(*songs: bytes, loop: tuple[int, int, int] | None = (0, 100, 0xFFFFFFFF), tempo: int = 0) -> AudioData:
    """A made-up game with one 220.5 Hz sine instrument recorded at key 60."""
    points = np.round(np.sin(np.arange(100) / 100 * 2 * np.pi) * 16000).astype(">i2")
    tone = Wave(0, points.tobytes(), RAW16, (), loop)
    sound = Sound(Envelope(0, 0, 10000, 127, 127), KeyMap(0, 127, 0, 127, 60, 0), tone, 64, 127)
    effect = Sound(Envelope(0, 100000, 0, 127, 127), KeyMap(0, 0, 0, 0, 60, 0), tone, 64, 127)
    bank = Bank(22050, (Instrument(127, 64, 5, 200, (sound,)),))
    return AudioData(bank, Bank(22050, (Instrument(127, 64, 5, 200, (effect,)),)), tuple(songs),
                     tuple(SongSettings(127, tempo, False) for _ in songs), (EffectEntry(1, 127, 0, 200, 1500, 1),), (),
                     synth.EFFECT_REVERB, tuple("tune" for _ in songs), ("beep",), ("BEEP",))


def pitch_of(samples: np.ndarray) -> float:
    mono = samples.astype(float).sum(axis=1)[2000:18384]
    spectrum = np.abs(np.fft.rfft(mono * np.hanning(len(mono)), 1 << 18))
    return float(np.argmax(spectrum) * synth.RATE / (1 << 18))


# Songs


def test_song_events_running_status_copies_and_escapes() -> None:
    first = b"\x00\x90\x3c\x64\x81\x40" + b"\x60\x40\x64\x30"  # A note of 192 ticks, then one by running status.
    # 0xFE high low length: copy the second note (4 bytes, starting 4 before this).
    song = song_bytes(TEMPO + first + b"\xfe\x00\x04\x04" + b"\x00\xb0\x07\xfe\xfe" + b"\x10" + END)
    events = list(seq.events(song))
    notes = [(e.tick, e.a, e.b, e.length) for e in events if e.kind == seq.NOTE]
    assert notes == [(0, 60, 100, 192), (96, 64, 100, 48), (192, 64, 100, 48)]
    assert [(e.a, e.b) for e in events if e.kind == seq.CONTROL] == [(7, 0xFE)]
    assert events[-1].kind == seq.TRACK_END and events[-1].tick == 208


def test_counted_and_endless_loops() -> None:
    note = b"\x00\x90\x3c\x64\x10\x60"
    start = b"\x00\xff\x2e\x00\xff"
    body = note + b"\xff\x2d"
    counted = song_bytes(start + body + b"\x02\x02" + struct.pack(">I", len(body) + 6) + b"\x00" + END)
    assert [e.tick for e in seq.events(counted) if e.kind == seq.NOTE] == [0, 96, 192]
    assert not seq.song_info(counted).loops
    endless = song_bytes(start + body + b"\xff\xff" + struct.pack(">I", len(body) + 6) + b"\x00" + END)
    info = seq.song_info(endless)
    assert info.loops and info.loop_length == info.end == 96 and info.notes == 1
    assert [e.tick for e in seq.events(endless, passes=3) if e.kind == seq.NOTE] == [0, 96, 192]


@pytest.mark.parametrize("track", [
    b"\x00\x90\x3c", b"\x00\x3c\x40\x10", b"\x00\xf0\x00", b"\x00\xff\x77", b"\x00\xfe\xff\x00\x04", b"\xff\xff\xff\xff\xff\xff",
    b"\x00\xff\x2d\xff\xff\x00\xff\xff\xff",
])
def test_damaged_songs_raise_audio_errors(track: bytes) -> None:
    with pytest.raises(AudioError):
        list(seq.events(song_bytes(track)))
    with pytest.raises(AudioError):
        list(seq.events(b"\0" * 20))


def read_midi(data: bytes) -> tuple[int, list[list[tuple[int, bytes]]]]:
    """An independent, strict reader of standard MIDI files."""
    magic, size, form, count, division = struct.unpack(">4sI3H", data[:14])
    assert (magic, size, form) == (b"MThd", 6, 1)
    at, tracks = 14, []
    for _ in range(count):
        magic, size = struct.unpack(">4sI", data[at:at + 8])
        assert magic == b"MTrk"
        body, at = data[at + 8:at + 8 + size], at + 8 + size
        assert len(body) == size
        i, tick, events = 0, 0, []

        def number() -> int:
            nonlocal i
            value = 0
            while True:
                value = value << 7 | body[i] & 127
                i += 1
                if body[i - 1] < 128:
                    return value
        while i < size:
            tick += number()
            begin = i
            if body[i] == 0xFF:
                i += 2
                length = number()
                i += length
            else:
                assert 0x80 <= body[i] < 0xF0
                length = 2 if body[i] & 0xF0 in (0xC0, 0xD0) else 3
                assert all(value < 128 for value in body[i + 1:i + length])
                i += length
            events.append((tick, body[begin:i]))
        assert events[-1][1] == b"\xff\x2f\x00" and i == size
        tracks.append(events)
    assert at == len(data)
    return division, tracks


def test_midi_export_of_a_small_song() -> None:
    song = song_bytes(TEMPO + b"\x00\xc0\x00\x00\x90\x3c\x64\x60\x60\x90\x3c\x50\x60\x60" + END)
    data = tone_audio(song)
    division, tracks = read_midi(seq.to_midi(song, data.song_settings[0], data.music_bank, "Tune"))
    assert division == 384 and len(tracks) == 2
    assert tracks[0][0] == (0, b"\xff\x03\x04Tune") and (0, b"\xff\x51\x03\x07\xa1\x20") in tracks[0]
    played = [(tick, event[0], event[1]) for tick, event in tracks[1] if event[0] in (0x90, 0x80)]
    # The first note ends before the same key starts again on that tick.
    assert played == [(0, 0x90, 60), (96, 0x80, 60), (96, 0x90, 60), (192, 0x80, 60)]


def test_every_song_reads_and_exports(audio: AudioData) -> None:
    assert len(audio.songs) == 66 and audio.song_names[10] == "kart_1b" and song_name(audio, 10) == "Ancient Lake"
    assert song_name(audio, 27) == "ominous1"
    for index, song in enumerate(audio.songs):
        info = seq.song_info(song)
        division, tracks = read_midi(seq.to_midi(song, audio.song_settings[index], audio.music_bank, "x"))
        starts = sum(event[0] & 0xF0 == 0x90 for track in tracks for _, event in track)
        ends = sum(event[0] & 0xF0 == 0x80 for track in tracks for _, event in track)
        assert division == 384 and starts == ends == info.notes
        markers = [event for _, event in tracks[0] if event[:2] == b"\xff\x06"]
        assert len(markers) == (2 if info.loops else 0)
    assert seq.seconds(seq.song_info(audio.songs[10]), audio.song_settings[10]) == pytest.approx(93.3, abs=0.1)


# Samples


def test_adpcm_against_a_plain_decoder() -> None:
    generator = np.random.default_rng(1)
    book = tuple(tuple(int(v) for v in generator.integers(-1500, 1500, 16)) for _ in range(4))
    data = b"".join(bytes([int(generator.integers(0, 13)) << 4 | int(generator.integers(0, 4))])
                    + generator.integers(0, 256, 8, np.uint8).tobytes() for _ in range(40))
    expected: list[int] = []
    last = [0, 0]
    for frame in range(40):
        head, *raw = data[frame * 9:frame * 9 + 9]
        nibbles = [n - 16 if n > 7 else n for byte in raw for n in (byte >> 4, byte & 15)]
        first, second = book[head & 15][:8], book[head & 15][8:]
        for part in (nibbles[:8], nibbles[8:]):
            steps = [value << (head >> 4) for value in part]
            out = []
            for i in range(8):
                total = last[0] * first[i] + last[1] * second[i] + (steps[i] << 11)
                total += sum(steps[j] * second[i - 1 - j] for j in range(i))
                out.append(max(-32768, min(32767, total >> 11)))
            expected += out
            last = out[6:]
    assert decode_wave(Wave(0, data, ADPCM, book)).tolist() == expected


def test_samples_match_the_decoder_states_stored_for_loops(rom: RomImage) -> None:
    """The ROM stores the 16 decoded samples a loop resumes from, which checks the decoder against the original."""
    table = struct.unpack_from(">5I", rom.section(AssetType.AUDIO_TABLE))
    data = rom.section(AssetType.AUDIO)
    exact, close = 0, 0
    for bank, samples in ((data[:table[0]], data[table[0]:table[1]]), (data[table[1]:table[2]], data[table[2]:table[3]])):
        reader = _BankReader(bank, samples)
        reader.read()
        for offset, wave in reader.waves.items():
            if wave.kind != ADPCM or wave.loop is None:
                continue
            state = struct.unpack_from(">16h", bank, struct.unpack_from(">I", bank, offset + 12)[0] + 12)
            begin = wave.loop[0] // 16 * 16
            decoded = decode_wave(wave)[begin:begin + 16].tolist()
            exact += decoded == list(state)
            close += max(abs(a - b) for a, b in zip(decoded, state)) < 300
    # Three of the stored states are slightly off in the ROM itself; the rest agree to the last bit.
    assert (exact, close) == (145, 148)


def test_wav_files_open_and_keep_loops() -> None:
    samples = np.array([[1, -2], [300, 4], [-5, 32767]], np.int16)
    data = synth.wav_bytes(samples, key=61, detune=-50, loop=(1, 3))
    with wave_module.open(io.BytesIO(data)) as reader:
        assert (reader.getnchannels(), reader.getsampwidth(), reader.getframerate()) == (2, 2, 22050)
        assert reader.readframes(3) == samples.astype("<i2").tobytes()
    at = data.index(b"smpl") + 8
    values = struct.unpack_from("<9I", data, at)
    assert values[3:5] == (61, 1 << 31) and values[7] == 1  # Unity is half a semitone above key 61.
    assert struct.unpack_from("<6I", data, at + 36)[2:4] == (1, 2)
    assert struct.unpack_from("<I", data, 4)[0] == len(data) - 8


# Banks


def test_bank_contents(audio: AudioData) -> None:
    assert len(audio.music_bank.instruments) == 128 and len(audio.sounds) == 784 and len(audio.effects) == 640
    assert audio.effect_names[1] == "SKID_DUST" and audio.sound_names[0] == "speed_boost"
    assert len(audio.engines) == 30 and audio.engines[0].sounds[0] == 114
    assert audio.music_reverb[:2] == (5, 0x1860)


def test_damaged_audio_is_refused(rom: RomImage) -> None:
    table, data = rom.section(AssetType.AUDIO_TABLE), rom.section(AssetType.AUDIO)

    class Broken:
        def __init__(self, table: bytes, data: bytes) -> None:
            self.sections = {AssetType.AUDIO_TABLE: table, AssetType.AUDIO: data}

        def section(self, section: AssetType) -> bytes:
            return self.sections[section]
    first = struct.unpack_from(">I", table, 16)[0]
    for broken in (Broken(table[:20], data), Broken(table, data[:1000]), Broken(b"\xff" * 64, data), Broken(table, b"\0" * len(data)),
                   Broken(table, data[:first + 4] + b"\xff" * 8 + data[first + 12:])):
        with pytest.raises(AudioError):
            load_audio(broken)  # type: ignore[arg-type]
    generator = np.random.default_rng(2)
    bank = bytearray(data[:struct.unpack_from(">I", table)[0]])
    for _ in range(40):
        damaged = bytearray(bank)
        for at in generator.integers(0, len(bank), 200):
            damaged[at] = int(generator.integers(0, 256))
        try:
            _BankReader(bytes(damaged), data[len(bank):0xB9C28]).read()
        except AudioError:
            pass


# Synthesizer


def test_note_pitch_volume_and_length() -> None:
    song = song_bytes(TEMPO + b"\x00\xc0\x00\x00\x90\x3c\x7f\x86\x00\x86\x00" + END)  # Key 60 for 768 ticks = 1 s.
    out = synth.render_song(tone_audio(song), 0)
    assert pitch_of(out) == pytest.approx(220.5, abs=0.5)
    level = np.abs(out[2000:20000].astype(int)).max()
    # Velocity, instrument, sample and song volume are full; the middle pan is cos(45 degrees).
    assert level == pytest.approx(16000 * 0.707 * (127 * 127 * 127 >> 6) * (127 * 127 * 256 * 127 >> 14 & 0xFFFFFFFF) / 2 ** 15 / 32768
                                  , rel=0.02)
    assert np.abs(out[round(1.02 * synth.RATE):].astype(int)).max() == 0
    octave = song_bytes(TEMPO + b"\x00\xc0\x00\x00\xe0\x00\x40\x00\x90\x48\x7f\x86\x00\x86\x00" + END)
    assert pitch_of(synth.render_song(tone_audio(octave), 0)) == pytest.approx(441, abs=1)
    bent = song_bytes(TEMPO + b"\x00\xc0\x00\x00\xe0\x00\x00\x00\x90\x3c\x7f\x86\x00\x86\x00" + END)
    assert pitch_of(synth.render_song(tone_audio(bent), 0)) == pytest.approx(220.5 * 2 ** (-2 / 12), abs=0.5)


def test_looping_songs_repeat_and_fade() -> None:
    body = b"\x00\x90\x3c\x64\x83\x00\x86\x00\xff\x2d"
    song = song_bytes(TEMPO + b"\x00\xff\x2e\x00\xff" + body + b"\xff\xff" + struct.pack(">I", len(body) + 6) + b"\x00" + END)
    data = tone_audio(song)
    once, twice = synth.render_song(data, 0), synth.render_song(data, 0, passes=2)
    assert len(once) == round((1 + synth.FADE_SECONDS) * synth.RATE)
    assert len(twice) - len(once) == synth.RATE
    np.testing.assert_array_equal(once[:synth.RATE], twice[:synth.RATE])
    assert np.abs(once[-synth.RATE // 10:].astype(int)).max() < np.abs(once[:synth.RATE].astype(int)).max() / 20


def test_muted_channels_voice_limit_and_cancelling() -> None:
    def track(channel: int, key: int) -> bytes:
        return bytes((0, 0xC0 | channel, 0, 0, 0x90 | channel, key, 100)) + b"\x86\x00\x86\x00" + END
    data = tone_audio(song_bytes(TEMPO + track(0, 60), track(1, 72)))
    both = synth.render_song(data, 0).astype(int)
    first = synth.render_song(data, 0, muted=frozenset({1})).astype(int)
    second = synth.render_song(data, 0, muted=frozenset({0})).astype(int)
    assert np.abs(first + second - both).max() <= 2 and first.any() and second.any()
    assert not synth.render_song(data, 0, muted=frozenset({0, 1})).any()
    chord = b"".join(bytes((0, 0x90, 60 + i, 100)) + b"\x86\x00" for i in range(12))
    many = tone_audio(song_bytes(TEMPO + chord + b"\x86\x00" + END))
    # The game checks the limit before counting the new voice, so a limit of 4 lets 5 play.
    assert np.array_equal(synth.render_song(many, 0, voices=11), synth.render_song(many, 0, voices=24))
    assert not np.array_equal(synth.render_song(many, 0, voices=4), synth.render_song(many, 0, voices=24))
    with pytest.raises(synth.Cancelled):
        synth.render_song(data, 0, cancelled=lambda: True)


def test_reverb_against_a_ring_buffer_model() -> None:
    signal = np.zeros(6000, np.float32)
    signal[0], signal[700] = 1000, -400
    params = (2, 1600, 0, 320, 9830, -9830, 0, 0, 0, 0, 160, 960, 3276, 0, 16384, 0, 0, 0x5000)
    line, out, state = np.zeros(1600), np.zeros(6080), 0.0
    for at in range(0, 6080, 160):  # reverb.c: every section reads, mixes and writes 160 samples at a time.
        now = np.arange(at, at + 160)
        line[now % 1600] = np.append(signal, np.zeros(80))[now] if at + 160 <= 6080 else 0
        for i in range(2):
            into, output, feedback, forward, gain, _, _, low = params[2 + i * 8:10 + i * 8]
            one, two = line[(now - into) % 1600].copy(), line[(now - output) % 1600].copy()
            two += forward / 32768 * one
            one += feedback / 32768 * two
            line[(now - into) % 1600] = one
            if low:
                for n in range(160):
                    state = two[n] = two[n] * (1 - low / 32768) + state * low / 32768
            line[(now - output) % 1600] = two
            out[now] += gain / 32768 * two
    np.testing.assert_allclose(synth.apply_reverb(signal, params), out[:6000], atol=1e-2)
    assert np.abs(out).max() > 10
    with pytest.raises(AudioError):
        synth.apply_reverb(signal, (1, 1600, 0, 32, 0, 0, 0, 0, 0, 0))


def test_effect_pitch_and_length() -> None:
    data = tone_audio(b"")
    assert pitch_of(np.tile(synth.render_effect(data, 0)[200:800], (40, 1))) == pytest.approx(441, abs=8)  # Table pitch 200%.
    assert 0.05 < len(synth.render_effect(data, 0)) / synth.RATE < 0.08
    with pytest.raises(AudioError):
        synth.render_sound(data, 2)


def test_every_effect_sound_and_instrument_renders(audio: AudioData) -> None:
    waves = synth.Waves()
    for index, row in enumerate(audio.effects):
        out = synth.render_effect(audio, index, waves=waves)
        assert bool(len(out)) == bool(row.sound)
        assert not row.sound or not row.volume or out.any(), index
    for number in range(1, 785, 3):
        assert len(synth.render_sound(audio, number, waves=waves)) < 32 * synth.RATE
    silent = 0
    for index, instrument in enumerate(audio.music_bank.instruments):
        assert instrument is not None
        key = next((key for key in range(128) if instrument.sound_for(key, 110)), None)
        silent += key is None
        assert key is None or len(synth.render_note(audio, index, key, waves=waves))
    assert silent == 28  # Placeholders no key can reach.


def test_real_instruments_are_in_tune(audio: AudioData) -> None:
    # Instrument 17 has a sample per octave. It mixes octaves, so its strongest partial
    # is a multiple of half the key's pitch.
    for key in (45, 57, 69, 81):
        pitch = pitch_of(synth.render_note(audio, 17, key, hold=1.2))
        ratio = pitch / (220 * 2 ** ((key - 69) / 12))
        assert round(ratio) >= 1 and ratio / round(ratio) == pytest.approx(1, abs=0.02), (key, pitch)


def test_song_render_is_complete(audio: AudioData) -> None:
    out = synth.render_song(audio, 2)
    assert out.shape[1] == 2 and out.dtype == np.int16
    assert 3 < len(out) / synth.RATE < 6 and np.abs(out.astype(int)).max() > 5000
    assert len(synth.render_song(audio, 0)) == round(synth.RATE * (seq.seconds(seq.song_info(audio.songs[0]), audio.song_settings[0]) + 5)) \
        or not synth.render_song(audio, 0).any()


# Export and the window


def test_file_names_are_safe() -> None:
    assert file_name(3, 'a/b:c*"d"', ".wav") == "003 a_b_c_d.wav"
    assert file_name(3, "...", ".wav") == "003.wav"


def test_export_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    song = song_bytes(TEMPO + b"\x00\x90\x3c\x7f\x60\x60" + END)
    steps: list[tuple[int, int]] = []
    count = export_all(tone_audio(song), tmp_path / "out", progress=lambda *step: steps.append(step))
    files = sorted(str(path.relative_to(tmp_path / "out")).replace("\\", "/") for path in (tmp_path / "out").rglob("*.*"))
    assert count == len(files) == 5 and steps == [(i, 5) for i in range(5)]
    assert files[1:] == ["Songs MIDI/000 tune.mid", "Songs WAV/000 tune.wav", "Sound effects/000 BEEP.wav", "Sound samples/001 beep.wav"]
    # Songs that levels play come out as the first level plays them.
    asked: list[object] = []
    real = synth.render_song
    monkeypatch.setattr(synth, "render_song", lambda *a, **k: (asked.append((k["muted"], k["voices"])), real(*a, **k))[1])
    export_all(tone_audio(song), tmp_path / "mixed", mixes={0: (0xFFFD, 18)})
    export_all(tone_audio(song), tmp_path / "plain", mixes={5: (0, 1)})
    assert asked == [(frozenset({1}), 18), (frozenset(), synth.MUSIC_VOICES)]
    with pytest.raises(synth.Cancelled):
        export_all(tone_audio(song), tmp_path / "none", cancelled=lambda: True)
    assert not (tmp_path / "none").exists()


def wait_until(ready: object, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:  # type: ignore[operator]
        loop = QEventLoop()
        QTimer.singleShot(10, loop.quit)
        loop.exec()
    assert ready()  # type: ignore[operator]


def test_audio_browser(rom: RomImage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.ui import audio_browser as ab
    from src.ui.audio_player import AudioPlayer
    app = QApplication.instance() or QApplication([])
    played: list[tuple[int, float]] = []

    def play(self: AudioPlayer, samples: np.ndarray, seconds: float = 0.0) -> None:
        self.samples = samples
        played.append((len(samples), seconds))
    monkeypatch.setattr(AudioPlayer, "play", play)
    levels = [ab.LevelMusic("Test (5)", 2, 0b101, 18), ab.LevelMusic("Other (6)", 2, 0xFFFF, 24)]
    window = ab.AudioBrowser(EditSession(rom), lambda: levels)
    try:
        wait_until(lambda: not window.tasks)
        assert [tree.topLevelItemCount() for tree in window.trees] == [66, 128, 640, 784, 30]
        window.show_level("Test (5)")
        assert window.current() == (ab.SONGS, 2) and window.mix.currentText() == "As in Test (5)"
        request = window.request()
        assert request[3] == 18 and request[2] and all(channel not in (0, 2) for channel in request[2])  # type: ignore[union-attr]
        window.play()
        wait_until(lambda: window.render_task is None and played)
        assert played[-1][0] > synth.RATE
        # A song opens as its first level plays it; songs without a level have nothing to choose.
        window.select(ab.SONGS, 3)
        assert window.mix.isHidden() and window.request()[3] == synth.MUSIC_VOICES
        window.select(ab.SONGS, 2)
        assert not window.mix.isHidden() and window.request() == request
        window.mix.setCurrentIndex(window.mix.count() - 1)
        assert window.request()[2:4] == (frozenset(), synth.MUSIC_VOICES)
        window.select(ab.EFFECTS, 1)
        window.play()
        assert len(played) == 2
        window.search.setText("skid")
        shown = [window.trees[ab.EFFECTS].topLevelItem(i) for i in range(640) if not window.trees[ab.EFFECTS].topLevelItem(i).isHidden()]
        assert shown and all("skid" in (item.text(1) + item.text(2)).lower() for item in shown)
        window.search.clear()
        window.select(ab.INSTRUMENTS, 17)
        keyboard = window.keyboard
        keyboard.resize(600, 90)
        for key in (24, 25, 60, 61, 107):
            rect = keyboard.key_rect(key)
            assert keyboard.key_at(rect.center().x(), rect.bottom() - 2) == key
        keyboard.pressed.emit(60)
        assert len(played) == 3
        # Exports go through the file dialogs.
        monkeypatch.setattr(ab.QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "song"), ""))
        window.select(ab.SONGS, 2)
        window.export_midi()
        window.export_wav()
        wait_until(lambda: not window.tasks)
        assert (tmp_path / "song.mid").read_bytes()[:4] == b"MThd" and (tmp_path / "song.wav").read_bytes()[:4] == b"RIFF"
        monkeypatch.setattr(ab.QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path))
        window.select(ab.INSTRUMENTS, 17)
        window.export_samples()
        window.export_samples()
        assert len(list((tmp_path / "DKR instrument 17").iterdir())) == len(list((tmp_path / "DKR instrument 17 2").iterdir())) == 6
        # Leaving a song while it is being prepared drops it.
        window.select(ab.SONGS, 10)
        window.play()
        window.select(ab.SONGS, 11)
        assert window.render_task is None and window.play_button.text() == "Play"
        count = len(played)
        wait_until(lambda: not window.tasks)
        assert len(played) == count
        window.export_everything(tmp_path / "all")
        window._export_all_clicked()
        wait_until(lambda: window.export_task is None and not window.tasks)
        assert "cancelled" in window.status.text() and window.export_button.isEnabled()
    finally:
        window.shutdown()
        window.deleteLater()
        app.processEvents()


def test_main_window_opens_level_music(rom: RomImage, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.ui.audio_browser import AudioBrowser
    from src.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    requests: list[tuple[object, ...]] = []
    monkeypatch.setattr(AudioBrowser, "play", lambda self, seconds=0.0: requests.append(self.request()))
    window = MainWindow()
    try:
        assert not window.audio_browser_action.isEnabled()
        assert window.load_rom(next(Path.cwd().glob("*.z64")), show_errors=False)
        window.level_panel.select_level(5)
        assert window.audio_browser_action.isEnabled() and window.object_inspector.level_settings.music.isEnabled()
        window.object_inspector.level_settings.music.click()
        assert requests[-1][:2] == (0, 10)
        window._apply_level_setting(5, "music", 11)  # The project's edited song, not the ROM's.
        window.object_inspector.level_settings.music.click()
        assert requests[-1][:2] == (0, 11)
        first = window.audio_browser
        assert window.edit_session is not None and first is not None
        window.edit_session.undo()
    finally:
        if window.audio_browser is not None:
            window.audio_browser.shutdown()
        window.deleteLater()
        app.processEvents()
