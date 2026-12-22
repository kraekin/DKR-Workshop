"""Phase 15: WAV and MIDI import, and editing of banks, songs, sound effects, engines and reverb."""
from __future__ import annotations

from collections.abc import Iterator
import copy
from dataclasses import replace
import json
from pathlib import Path
import random
import struct

import numpy as np
import pytest

from src.core import audio_edit as edit
from src.core import audio_encode as encode
from src.core import audio_midi as midi
from src.core import audio_sequence as seq
from src.core import audio_synth as synth
from src.core.audio_bank import ADPCM, AudioData, AudioError, Envelope, SongSettings, Sound, decode_wave, load_audio_sections
from src.core.audio_build import build_sections
from src.core.editing import EditError, EditSession
from src.core.rom import LUT_END, LUT_START, AssetSpan, AssetType, RomImage, parse_asset_lut
from tests.audio_samples import midi_file, note, short_song, tone_wav


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


@pytest.fixture(scope="module")
def stock(rom: RomImage) -> AudioData:
    return EditSession(rom).stock_audio


@pytest.fixture(scope="module")
def tone() -> encode.Wave:
    return encode.make_wave(encode.prepare(encode.read_wav(tone_wav(loop=(500, 5000))), 22050, loop=(500, 5000)))


def exported(session: EditSession) -> AudioData:
    """The audio read back from a built ROM."""
    data = session.build_rom()
    spans = parse_asset_lut(data, LUT_START, LUT_END)
    return load_audio_sections(cut(data, spans[AssetType.AUDIO_TABLE]), cut(data, spans[AssetType.AUDIO]))


def cut(data: bytes, span: AssetSpan) -> bytes:
    return data[span.start:span.end]


def everything(audio: AudioData, tone: encode.Wave) -> AudioData:
    """One change of every kind."""
    made = midi.read_midi(short_song())
    song = midi.convert(made, {(p.channel, p.program): midi.suggest(p, audio.music_bank) for p in made.parts}, audio.music_bank,
                        (0, made.end))
    audio = edit.set_song(audio, len(audio.songs), song.song, SongSettings(100, song.tempo, True), "Mine")
    audio = edit.set_song_settings(audio, 3, SongSettings(50, 0, False))
    audio = edit.set_instrument(audio, edit.free_instrument(audio), edit.new_instrument(edit.instrument_sound(tone, 22050, 69)))
    first = audio.music_bank.instruments[6]
    assert first is not None
    audio = edit.set_instrument(audio, 6, replace(first, volume=90, pan=20, bend_range=1200))
    count = len(audio.sounds) + 1
    audio = edit.set_sound(audio, count, edit.effect_sound(tone, 22050), "bell")
    audio = edit.set_sound(audio, 5, edit.change_sound(audio.sounds[4], {"volume": 40, "next_sound": count, "delay": 100}))
    audio = edit.set_effect(audio, len(audio.effects), edit.new_effect(count), "BELL")
    audio = edit.set_effect(audio, 7, replace(audio.effects[7], range=9000, min_volume=9))
    engine = bytearray(audio.engine_rows[2])
    struct.pack_into(">H", engine, 0, count)
    audio = edit.set_engine(audio, 2, bytes(engine))
    return replace(audio, music_reverb=audio.music_reverb[:4] + (5000,) + audio.music_reverb[5:])


# Writing


def test_unedited_audio_is_untouched(session: EditSession, rom: RomImage) -> None:
    table, data = rom.section(AssetType.AUDIO_TABLE), rom.section(AssetType.AUDIO)
    assert build_sections(table, data, session.stock_audio, session.stock_audio) == (table, data)
    assert session.build_rom() == rom.data and not session.audio_edited
    assert not session.set_audio(session.stock_audio, "nothing")
    assert "audio" not in session.project_document()


def test_every_part_is_written_and_read_back(session: EditSession, rom: RomImage, tone: encode.Wave) -> None:
    stock = session.stock_audio
    wanted = everything(stock, tone)
    assert session.set_audio(wanted, "everything")
    result = exported(session)
    for name in ("music_bank", "effect_bank", "songs", "song_settings", "effects", "engine_rows", "music_reverb", "song_names",
                 "sound_names", "effect_names"):
        assert getattr(result, name) == getattr(wanted, name), name
    # The table's end marker and every other section stay as they were.
    table = session.audio_sections()[0]
    assert table[52:] == rom.section(AssetType.AUDIO_TABLE)[52:]
    built = session.build_rom()
    for index, span in enumerate(parse_asset_lut(built, LUT_START, LUT_END)):
        if index not in (AssetType.AUDIO_TABLE, AssetType.AUDIO):
            assert cut(built, span) == rom.section(AssetType(index)), index
    assert built[0x40:LUT_START] == rom.data[0x40:LUT_START]  # The game program.
    report = session.export_report().to_text()
    assert "Audio" in report and "Memory kept for audio" in report


def test_unknown_bytes_and_unused_parts_are_kept(session: EditSession) -> None:
    stock = session.stock_audio
    assert session.set_audio(edit.set_song_settings(stock, 3, SongSettings(1, 2, True)), "one")
    result = exported(session)
    assert [row.unknown5 for row in result.effects] == [row.unknown5 for row in stock.effects]
    assert result.music_bank == stock.music_bank and result.songs == stock.songs
    assert [i.oscillators for i in result.music_bank.instruments if i] == [i.oscillators for i in stock.music_bank.instruments if i]


# Session


def test_undo_redo_and_project(session: EditSession, rom: RomImage, tone: encode.Wave, tmp_path: Path) -> None:
    wanted = everything(session.stock_audio, tone)
    session.set_audio(wanted, "everything")
    session.set_level_song(5, 66)
    header = session.current_asset(AssetType.LEVEL_HEADERS, 5)
    assert header[0x52] == 66 and header[0x54:0x56] == b"\xff\xff"
    edited = session.build_rom()
    assert session.songs_in_use()[66] == [5]
    with pytest.raises(EditError, match="still the music"):
        session.set_audio(edit.drop_song(session.audio), "drop")
    path = tmp_path / "audio.dkrproj"
    session.save_project(path)
    loaded = EditSession.load_project(path)
    assert loaded.audio == session.audio and loaded.audio.renamed == {66} and not loaded.dirty
    assert loaded.build_rom() == edited
    session.undo()
    assert session.audio_edited
    session.undo()
    assert not session.audio_edited and session.build_rom() == rom.data
    session.redo()
    session.redo()
    assert session.build_rom() == edited


def test_damaged_projects_are_refused(session: EditSession, tone: encode.Wave, tmp_path: Path) -> None:
    session.set_audio(everything(session.stock_audio, tone), "everything")
    path = tmp_path / "audio.dkrproj"
    session.save_project(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["version"] == 21

    def refused(change: object) -> None:
        damaged = copy.deepcopy(document)
        change(damaged)  # type: ignore[operator]
        path.write_text(json.dumps(damaged), encoding="utf-8")
        with pytest.raises(ValueError):
            EditSession.load_project(path)

    refused(lambda d: d.update(version=20))
    refused(lambda d: d.update(audio=[]))
    refused(lambda d: d.update(audio={"unknown": 1}))
    # Every value of the wrong type or far out of range.
    for key in document["audio"]:
        refused(lambda d, key=key: d["audio"].update({key: "nonsense"}))
        refused(lambda d, key=key: d["audio"].update({key: [[-1, None]]}))


def test_document_never_accepts_random_damage(stock: AudioData, tone: encode.Wave) -> None:
    """Whatever a project holds, it is refused cleanly or gives audio that passes the checks."""
    source = json.dumps(edit.document(stock, everything(stock, tone)))
    chance = random.Random(15)

    def damage(value: object) -> object:
        if isinstance(value, dict) and value:
            key = chance.choice(list(value))
            return {**value, key: damage(value[key])}
        if isinstance(value, list) and value and chance.random() < 0.9:
            at = chance.randrange(len(value))
            return value[:at] + [damage(value[at])] + value[at + 1:]
        return chance.choice((None, -1, 70000, 2 ** 40, 1.5, "zz", [], {}, True))
    for _ in range(150):
        try:
            audio = edit.from_document(stock, damage(json.loads(source)))
            edit.validate(audio, stock)
        except ValueError:
            continue


def test_limits(session: EditSession, stock: AudioData, tone: encode.Wave) -> None:
    song = stock.songs[3]
    settings = stock.song_settings[3]
    with pytest.raises(AudioError, match="Song 0"):
        edit.set_song(stock, 0, song, settings, "x")
    with pytest.raises(AudioError):
        edit.set_song(stock, 99, song, settings, "x")
    full = stock
    while len(full.songs) < 255:
        full = edit.set_song(full, len(full.songs), song, settings, "x")
    edit.validate(full, stock)
    first = stock.music_bank.instruments[6]
    assert first is not None
    bad = [edit.set_song(full, 255, song, settings, "x"), edit.set_instrument(stock, 128, first), edit.set_instrument(stock, 6, None),
           edit.set_instrument(stock, 6, replace(first, volume=128)), edit.set_instrument(stock, 6, replace(first, sounds=())),
           edit.set_effect(stock, 3, replace(stock.effects[3], sound=785)), edit.set_song_settings(stock, 3, replace(settings, volume=200)),
           edit.set_sound(stock, 5, edit.change_sound(stock.sounds[4], {"next_sound": 5})),
           edit.set_sound(stock, 5, edit.change_sound(stock.sounds[4], {"next_sound": 1000})),
           edit.set_sound(stock, 5, replace(stock.sounds[4], envelope=Envelope(-5, 0, 0, 1, 1))),
           edit.set_engine(stock, 1, b"\xff" * 0x4C), edit.set_engine(stock, 1, b""),
           edit.set_song(stock, 66, b"\x00" * 68, settings, "silent"),
           replace(stock, music_reverb=stock.music_reverb[:-1]), replace(stock, songs=stock.songs[:-1])]
    for audio in bad:
        with pytest.raises(ValueError):
            session.set_audio(audio, "bad")
    assert not session.audio_edited and not session.can_undo


def test_memory_growth_is_limited(session: EditSession) -> None:
    stock = session.stock_audio
    longest = max(stock.songs, key=len)
    first = stock.music_bank.instruments[6]
    assert first is not None
    before, _ = session.audio_memory()
    assert before.total == 141_988
    # Each pair of buffers is as long as the longest song.
    tempo = b"\x00\xff\x51\x07\xa1\x20"
    notes = b"".join(bytes((0x00, 0x90 | i % 8, 60 + i % 5, 100, 0x20 + i % 7)) for i in range(18_000))
    end = b"\x00\xff\x2f"
    big = struct.pack(">17I", 68, *[0] * 15, 384) + tempo + notes + end
    assert len(big) > len(longest) + edit.MEMORY_LIMIT // 2
    session.set_audio(edit.set_song(stock, 66, big, stock.song_settings[3], "Big"), "big")
    errors, _ = session.audio_problems()
    assert errors and "longest song" in errors[0]
    with pytest.raises(EditError):
        session.build_rom()


# Samples


@pytest.mark.parametrize("options", [{}, {"width": 1}, {"width": 3}, {"width": 4}, {"channels": 2}, {"rate": 44100}, {"rate": 8000}])
def test_wav_formats(options: dict[str, int]) -> None:
    wav = encode.read_wav(tone_wav(**options))  # type: ignore[arg-type]
    assert wav.rate == options.get("rate", 22050) and abs(wav.seconds - 0.25) < 0.001
    assert 0.75 < np.abs(wav.samples).max() < 0.85


def test_wav_loop_and_key() -> None:
    wav = encode.read_wav(tone_wav(loop=(500, 5000), key=57))
    assert wav.loop == (500, 5000) and wav.key == 57


def test_damaged_wav_files_are_refused() -> None:
    good = tone_wav(loop=(500, 5000))
    for data in (b"", b"RIFF", good[:20], b"OggS" + good[4:], good[:36], tone_wav(seconds=61, rate=4000), good.replace(b"\x01\x00\x01\x00", b"\x07\x00\x01\x00", 1)):
        with pytest.raises(AudioError):
            encode.read_wav(data)
    chance = random.Random(1)
    for _ in range(300):
        data = bytearray(good[:chance.randrange(12, 200)] if chance.random() < 0.3 else good)
        for _ in range(4):
            data[chance.randrange(4, min(len(data), 60))] = chance.randrange(256)
        try:
            encode.prepare(encode.read_wav(bytes(data)), 22050)
        except AudioError:
            pass
    with pytest.raises(AudioError, match="loop"):
        encode.prepare(encode.read_wav(good), 22050, loop=(5000, 999999))
    with pytest.raises(AudioError, match="silent"):
        encode.prepare(encode.WavFile(np.zeros(4000), 22050, None, None), 22050)


@pytest.mark.parametrize("loop", [None, (500, 5000), (0, 1000), (37, 5501)])
def test_compressed_samples_stay_close(loop: tuple[int, int] | None) -> None:
    wav = encode.read_wav(tone_wav())
    prepared = encode.prepare(wav, 22050, loop=loop)
    wave = encode.make_wave(prepared)
    assert wave.kind == ADPCM and len(wave.data) < len(prepared.samples) * 0.6
    points = decode_wave(wave).astype(float)
    count = min(len(points), len(prepared.samples))
    error = points[:count] - prepared.samples[:count]
    assert 10 * np.log10(np.mean(prepared.samples[:count].astype(float) ** 2) / np.mean(error ** 2)) > 25
    assert (wave.loop is None) == (loop is None)
    if wave.loop is not None:
        assert len(wave.state) == 16 and wave.loop[1] <= count


def test_encoding_can_be_cancelled() -> None:
    with pytest.raises(InterruptedError):
        encode.make_wave(encode.prepare(encode.read_wav(tone_wav()), 22050), cancelled=lambda: True)


def pitch(samples: np.ndarray) -> float:
    mono = samples.astype(float).sum(axis=1) if samples.ndim > 1 else samples.astype(float)
    mono = mono[1000:9000]
    return float(np.argmax(np.abs(np.fft.rfft(mono * np.hanning(len(mono)), 1 << 18))) * synth.RATE / (1 << 18))


@pytest.mark.parametrize("rate", [22050, 16000, 11025])
def test_imported_sounds_play_at_the_right_pitch(stock: AudioData, rate: int) -> None:
    prepared = encode.prepare(encode.read_wav(tone_wav(440, 1.0, 44100)), rate)
    wave = encode.make_wave(prepared)
    audio = edit.set_sound(stock, 785, edit.effect_sound(wave, prepared.rate), "tone")
    audio = edit.set_effect(audio, 640, edit.new_effect(785), "TONE")
    assert abs(pitch(synth.render_effect(audio, 640)) - 440) < 3
    slot = edit.free_instrument(audio)
    audio = edit.set_instrument(audio, slot, edit.new_instrument(edit.instrument_sound(wave, prepared.rate, 69)))
    assert edit.free_instrument(audio) not in (slot, -1)
    song = midi.convert(midi.read_midi(midi_file([*note(0, 960, 64)])), {(0, 0): midi.PartChoice(slot, 0, 100, {})}, audio.music_bank, None)
    audio = edit.set_song(audio, 66, song.song, SongSettings(127, song.tempo, False), "tone")
    assert abs(pitch(synth.render_song(audio, 66)) - 440 * 2 ** (-5 / 12)) < 3


def test_sample_ranges(stock: AudioData, tone: encode.Wave) -> None:
    one = edit.new_instrument(edit.instrument_sound(tone, 22050, 60))
    two, row = edit.add_zone(one, 0, edit.instrument_sound(tone, 22050, 72))
    assert row == 1 and [(s.keymap.key_min, s.keymap.key_max) for s in two.sounds] == [(0, 63), (64, 127)] and edit.overlap(two) is None
    with pytest.raises(AudioError, match="another sample"):
        edit.set_zone(two, 0, edit.change_sound(two.sounds[0], {"key_max": 70}))
    moved = edit.set_zone(edit.set_zone(two, 0, edit.change_sound(two.sounds[0], {"key_max": 10})), 1,
                          edit.change_sound(two.sounds[1], {"key_min": 20, "key_max": 30}))
    swapped = edit.set_zone(moved, 0, edit.change_sound(moved.sounds[0], {"key_min": 40, "key_max": 50}))
    assert [s.keymap.key_min for s in swapped.sounds] == [20, 40]
    single = edit.set_zone(two, 0, edit.change_sound(two.sounds[0], {"key_max": 0}))
    with pytest.raises(AudioError, match="one key"):
        edit.add_zone(single, 0, two.sounds[0])
    for index, instrument in enumerate(stock.music_bank.instruments):
        # One stock instrument has a sample no key can reach.
        if instrument is not None and all(s.keymap.key_min <= s.keymap.key_max for s in instrument.sounds):
            assert edit.sorted_zones(instrument) == instrument, index


def test_sound_values_keep_shared_bits(stock: AudioData) -> None:
    for sound in stock.sounds:
        k = sound.keymap
        same = edit.change_sound(sound, {"next_sound": sound.next_sound, "delay": round(k.velocity_max * edit.DELAY_STEP),
                                         "semitones": k.key_base - 60, "volume": sound.volume, "pan": sound.pan})
        assert same == sound
    changed = edit.change_sound(stock.sounds[4], {"next_sound": 700})
    assert changed.next_sound == 700 and changed.slides == stock.sounds[4].slides
    assert isinstance(changed, Sound)
    with pytest.raises(AudioError):
        edit.change_sound(changed, {"colour": 1})


# MIDI


def note_list(song: bytes) -> list[tuple[int, int, int, int, int]]:
    return [(e.tick, e.channel, e.a, e.b, e.length) for e in seq.events(song) if e.kind == seq.NOTE]


def starts_and_ends(song: bytes) -> tuple[list[tuple[int, ...]], list[tuple[int, ...]]]:
    """MIDI cannot say which of two overlapping notes on one key ends first, so lengths are compared as ends."""
    notes = note_list(song)
    return sorted(n[:4] for n in notes), sorted((n[1], n[2], n[0] + n[4]) for n in notes)


@pytest.mark.parametrize("group", range(4))
def test_exported_songs_import_again(stock: AudioData, group: int) -> None:
    for index in range(1 + group, len(stock.songs), 4):
        song = stock.songs[index]
        if not seq.song_info(song).notes:
            continue
        file = midi.read_midi(seq.to_midi(song, stock.song_settings[index], stock.music_bank, "x"))
        assert file.native
        choices = {(p.channel, p.program): midi.suggest(p, stock.music_bank, True) for p in file.parts}
        made = midi.convert(file, choices, stock.music_bank, file.markers)
        assert starts_and_ends(made.song) == starts_and_ends(song) and not made.dropped, index


def test_import_timing_tempo_and_parts(stock: AudioData, tone: encode.Wave) -> None:
    file = midi.read_midi(short_song(2))
    assert file.division == 480 and file.bar == 1920 and not file.native and file.markers is None
    assert [(p.channel, p.program, p.notes) for p in file.parts] == [(0, 80, 16), (1, 33, 8), (9, 0, 24)]
    choices = {(p.channel, p.program): midi.suggest(p, stock.music_bank) for p in file.parts}
    assert choices[9, 0].instrument == midi.DRUM_KIT
    made = midi.convert(file, choices, stock.music_bank, (0, file.end))
    assert made.tempo == 140 and made.notes == 48 and not made.dropped
    info = seq.song_info(made.song)
    assert info.loops and info.notes == 48
    lead = [(e.tick, e.length) for e in seq.events(made.song) if e.kind == seq.NOTE and e.channel == 0]
    assert lead[:3] == [(0, 200), (240, 200), (480, 200)]
    slot = edit.free_instrument(stock)
    low = edit.set_instrument(stock, slot, edit.new_instrument(edit.instrument_sound(tone, 22050, 65)))
    up = midi.convert(file, {**choices, (0, 80): midi.PartChoice(slot, 0, 100, {})}, low.music_bank, None)
    assert up.high == sum(e.a > 77 for e in seq.events(up.song) if e.kind == seq.NOTE and e.channel == 0) > 0
    choices[0, 80] = replace(choices[0, 80], instrument=-1)
    assert midi.convert(file, choices, stock.music_bank, None).notes == 32
    with pytest.raises(AudioError, match="No notes"):
        midi.convert(file, {key: replace(value, instrument=-1) for key, value in choices.items()}, stock.music_bank, None)
    with pytest.raises(AudioError, match="does not exist"):
        midi.convert(file, {key: replace(value, instrument=300) for key, value in choices.items()}, stock.music_bank, None)
    with pytest.raises(AudioError, match="one beat"):
        midi.convert(file, choices, stock.music_bank, (100, 110))


def test_midi_note_edges(stock: AudioData) -> None:
    """Notes without an end, repeated keys, note-on with velocity 0 and running status."""
    track = [(0, b"\x90\x3c\x64"), (0, b"\x40\x64"), (240, b"\x90\x3c\x64"), (480, b"\x90\x3c\x00"), (960, b"\xb0\x07\x50")]
    file = midi.read_midi(midi_file(track, kind=0))
    assert sum(p.notes for p in file.parts) == 3
    made = midi.convert(file, {(0, 0): midi.PartChoice(52, 0, 100, {})}, stock.music_bank, None)
    assert all(length > 0 for *_, length in note_list(made.song))


def test_damaged_midi_files_are_refused(stock: AudioData) -> None:
    good = short_song(1)
    for data in (b"", b"MThd", good[:14], good[:40], b"RIFF" + good, good.replace(b"\x00\x01\x00\x04", b"\x00\x02\x00\x04", 1),
                 midi_file([(0, b"\xc0\x01")]), midi_file(note(0, 10, 60), division=0), midi_file(note(0, 10, 60), division=0xE728)):
        with pytest.raises(AudioError):
            midi.read_midi(data)
    chance = random.Random(2)
    for _ in range(250):
        data = bytearray(good[:chance.randrange(14, len(good))] if chance.random() < 0.3 else good)
        for _ in range(3):
            data[chance.randrange(8, len(data))] = chance.randrange(256)
        try:
            file = midi.read_midi(bytes(data))
            made = midi.convert(file, {(p.channel, p.program): midi.suggest(p, stock.music_bank) for p in file.parts}, stock.music_bank, None)
            assert seq.song_info(made.song).notes
        except AudioError:
            pass


def test_long_repeating_songs_unpack_exactly(stock: AudioData) -> None:
    """Packing replaces repeats with copies; the byte 0xFE is what marks them."""
    chance = random.Random(3)
    events: list[tuple[int, bytes]] = []
    phrase = [(chance.randrange(48, 84), chance.randrange(1, 128), chance.choice((60, 120, 254, 500))) for _ in range(40)]
    for repeat in range(60):
        for step, (key, velocity, length) in enumerate(phrase):
            events += note((repeat * 40 + step) * 254, length, key, 0, velocity)
            events.append(((repeat * 40 + step) * 254, bytes((0xB0, 7, (step * 37) % 128))))
    file = midi.read_midi(midi_file(events, division=384))
    made = midi.convert(file, {(0, 0): midi.PartChoice(1, 0, 100, {})}, stock.music_bank, None)
    assert len(note_list(made.song)) == 2400 and len(made.song) < 6000


# Windows


@pytest.fixture
def browser(session: EditSession, monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    from PySide6.QtWidgets import QApplication
    from src.ui import audio_browser as ab
    from src.ui.audio_player import AudioPlayer
    app = QApplication.instance() or QApplication([])
    played: list[int] = []

    def play(self: AudioPlayer, samples: np.ndarray, seconds: float = 0.0) -> None:
        self.samples = samples
        played.append(len(samples))
    monkeypatch.setattr(AudioPlayer, "play", play)
    problems: list[str] = []
    monkeypatch.setattr(ab, "refuse", lambda parent, title, error: problems.append(str(error)))
    window = ab.AudioBrowser(session, lambda: [ab.LevelMusic("Ancient Lake (5)", 10, 0b11, 24, 5)])
    window.history_requested.connect(lambda redo: (session.redo() if redo else session.undo(), window.refresh()))
    window.played, window.problems = played, problems  # type: ignore[attr-defined]
    try:
        wait(window)
        yield window
    finally:
        window.shutdown()
        window.deleteLater()
        app.processEvents()


def wait(window: object) -> None:
    from tests.test_phase14_audio import wait_until
    wait_until(lambda: not window.tasks, 40)  # type: ignore[attr-defined]


def import_with(browser: object, monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """The file dialog returns `path`, and the import window is accepted as it opens."""
    from src.ui import audio_browser as ab
    monkeypatch.setattr(ab.QFileDialog, "getOpenFileName", lambda *a: (str(path), ""))
    for dialog in (ab.SampleDialog, ab.MidiDialog):
        monkeypatch.setattr(dialog, "exec", lambda self: (self.accept(), self.result())[1])


def test_browser_edits_values(browser, session: EditSession) -> None:  # type: ignore[no-untyped-def]
    from src.ui import audio_browser as ab
    browser.select(ab.SONGS, 10)
    browser.song_fields.widgets["volume"].setValue(77)
    browser.flush_edits()
    assert session.audio.song_settings[10].volume == 77 and browser.song_revert.isEnabled()
    assert browser.trees[ab.SONGS].currentItem().font(0).bold()
    # Changing a value keeps the chosen way to play.
    browser.mix.setCurrentIndex(1)
    browser.song_fields.widgets["volume"].setValue(78)
    browser.flush_edits()
    assert browser.mix.currentIndex() == 1
    browser._history(False)
    browser._history(False)
    assert not session.audio_edited and browser.song_fields.widgets["volume"].value() == session.audio.song_settings[10].volume
    browser._history(True)
    browser._history(True)
    browser.revert()
    assert not session.audio_edited
    # A value typed just before choosing another entry belongs to the first one.
    browser.select(ab.INSTRUMENTS, 6)
    browser.instrument_fields.widgets["volume"].setValue(33)
    browser.select(ab.INSTRUMENTS, 7)
    now = session.audio.music_bank.instruments
    assert now[6].volume == 33 and now[7] == session.stock_audio.music_bank.instruments[7]
    assert browser.current() == (ab.INSTRUMENTS, 7)
    # Sample ranges.
    browser.select(ab.INSTRUMENTS, 6)
    browser.zone_fields.widgets["key_max"].setValue(70)
    browser.flush_edits()
    assert browser.problems and "another sample" in browser.problems.pop()
    assert browser.zone_fields.widgets["key_max"].value() == 59
    browser.zones.setCurrentItem(browser.zones.topLevelItem(2))
    browser.zone_fields.widgets["detune"].setValue(-5)
    browser.zones.setCurrentItem(browser.zones.topLevelItem(1))
    assert session.audio.music_bank.instruments[6].sounds[2].keymap.detune == -5
    browser.remove_sample()
    assert len(session.audio.music_bank.instruments[6].sounds) == 3
    # Effects, sounds and engines.
    browser.select(ab.EFFECTS, 5)
    browser.effect_fields.widgets["range"].setValue(4321)
    browser.select(ab.SOUNDS, 5)
    browser.sound_fields.widgets["semitones"].setValue(3)
    browser.select(ab.ENGINES, 3)
    assert not browser.play_button.isEnabled()
    browser.engine_table.item(3, 1).setText("55")
    assert session.audio.effects[5].range == 4321 and session.audio.sounds[4].keymap.key_base == 63
    assert session.audio.engine_rows[3][0x37] == 55
    browser.engine_table.item(3, 1).setText("words")
    assert browser.engine_table.item(3, 1).text() == "55" and not browser.problems
    browser.revert()
    assert session.audio.engine_rows == session.stock_audio.engine_rows


def test_browser_imports_wav(browser, session: EditSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    from src.ui import audio_browser as ab
    path = tmp_path / "my bell.wav"
    path.write_bytes(tone_wav(loop=(500, 5000)))
    import_with(browser, monkeypatch, path)
    browser.select(ab.INSTRUMENTS, 6)
    browser.replace_sample()
    wait(browser)
    sounds = session.audio.music_bank.instruments[6].sounds
    assert sounds[0].wave.loop and sounds[0].keymap.key_max == 59 and browser.played
    browser.add_sample()
    wait(browser)
    assert len(session.audio.music_bank.instruments[6].sounds) == 5
    browser.new_instrument()
    wait(browser)
    slot = browser.current()[1]
    assert session.stock_audio.music_bank.instruments[slot] != session.audio.music_bank.instruments[slot]
    browser.select(ab.EFFECTS, 1)
    # A sound that several effects share is left alone.
    shared = next(i for i, row in enumerate(session.audio.effects) if edit.sound_users(session.audio).get(row.sound, 0) > 1)
    browser.select(ab.EFFECTS, shared)
    browser.replace_effect()
    wait(browser)
    assert session.audio.effects[shared].sound == 785 and session.audio.sounds[:784] == session.stock_audio.sounds
    browser.new_effect()
    wait(browser)
    assert not browser.problems
    assert browser.current() == (ab.EFFECTS, 640) and session.audio.effect_names[640] == "my bell"
    browser.new_sound()
    wait(browser)
    browser.replace_sound()
    wait(browser)
    assert browser.current() == (ab.SOUNDS, 787) and not browser.problems
    browser.revert()
    assert len(session.audio.sounds) == 786
    while session.can_undo:
        browser._history(False)
    assert not session.audio_edited and browser.trees[ab.SOUNDS].topLevelItemCount() == 784
    path.write_bytes(b"not audio")
    browser.new_sound()
    assert browser.problems and not session.audio_edited


def test_browser_imports_midi(browser, session: EditSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    from src.ui import audio_browser as ab
    path = tmp_path / "race.mid"
    path.write_bytes(short_song())
    import_with(browser, monkeypatch, path)
    browser.select(ab.SONGS, 10)
    browser.import_midi()
    wait(browser)
    assert browser.current() == (ab.SONGS, 66) and session.audio.song_names[66] == "race" and "race" in browser.title.text()
    assert browser.song_revert.text() == "Remove" and browser.channels.topLevelItemCount() == 3
    monkeypatch.setattr(ab, "ask_level", lambda parent, names, current: 0)
    browser.use_in_level()
    assert session.songs_in_use()[66] == [5]
    browser.revert()
    assert "still the music" in browser.problems.pop() and len(session.audio.songs) == 67
    browser.play()
    wait(browser)
    assert browser.played[-1] > synth.RATE * 5
    assert len(session.build_rom()) == len(session.rom.data)


def test_cancelled_exports_always_end(browser, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """The end of a cancelled export was lost when its task was deleted first."""
    from tests.test_phase14_audio import wait_until
    audio = browser.audio
    browser.audio = replace(audio, songs=audio.songs[:4], song_settings=audio.song_settings[:4])
    for _ in range(200):
        browser.export_everything(tmp_path / "all")
        browser._export_all_clicked()
        wait_until(lambda: browser.export_task is None and not browser.tasks, 10)
        assert browser.export_button.isEnabled()


def test_midi_dialog(stock: AudioData) -> None:
    from PySide6.QtWidgets import QApplication, QDialogButtonBox
    from src.ui.audio_editor import MidiDialog, ReverbDialog
    app = QApplication.instance() or QApplication([])
    heard: list[tuple[AudioData, int]] = []
    dialog = MidiDialog(midi.read_midi(short_song()), stock, "a/b", [("New song 66", 66)], 66, {}, lambda *x: heard.append(x))
    assert dialog.name.text() == "a_b" and dialog.converted and dialog.converted.notes == 96
    assert dialog.drum_table.rowCount() == 3  # The drum row is chosen first.
    dialog._listen(True)
    assert heard[0][1] == 66 and seq.song_info(heard[0][0].songs[66]).notes == 48
    dialog.loop.setCurrentIndex(dialog.loop.findData("bar"))
    dialog.first.setValue(2)
    dialog.update_result()
    assert dialog.loop_ticks() == (1920, 4 * 1920) and dialog.converted
    for combo in dialog.instruments:
        combo.setCurrentIndex(0)
    dialog.update_result()
    assert dialog.converted is None and not dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    dialog.deleteLater()
    reverb = ReverbDialog(stock.music_reverb, stock.music_reverb)
    reverb.accept()
    assert reverb.values == stock.music_reverb  # Rounded values on screen do not change what is stored.
    reverb.deleteLater()
    app.processEvents()


def test_main_window_keeps_the_browser_in_step(monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        assert window.load_rom(next(Path.cwd().glob("*.z64")), show_errors=False)
        window._open_audio_browser()
        browser = window.audio_browser
        assert browser is not None and window.edit_session is not None
        browser.select(0, 10)
        browser.song_fields.widgets["volume"].setValue(12)
        browser.flush_edits()
        assert window.edit_session.audio.song_settings[10].volume == 12 and window.undo_action.isEnabled()
        window._undo()
        assert browser.audio is window.edit_session.audio and browser.song_fields.widgets["volume"].value() != 12
        browser._history(True)
        assert window.edit_session.audio.song_settings[10].volume == 12
    finally:
        window.edit_session = None
        window.close()
        window.deleteLater()
        app.processEvents()
