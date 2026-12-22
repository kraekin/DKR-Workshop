"""Writes audio as WAV and MIDI files. No Qt/OpenGL."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
import re

from src.core import audio_sequence as sequence
from src.core import audio_synth as synth
from src.core.audio_bank import AudioData
from src.core.level_settings import SEQUENCE_NAMES


def song_name(audio: AudioData, index: int) -> str:
    known = SEQUENCE_NAMES[index] if index < len(SEQUENCE_NAMES) and index not in audio.renamed else ""
    return audio.song_names[index] if not known or known.startswith(("None", "Unknown")) else known


def file_name(index: int, name: str, suffix: str) -> str:
    clean = re.sub(r"[^\w \-'.]+", "_", name).strip(" ._")
    return f"{index:03d} {clean}{suffix}" if clean else f"{index:03d}{suffix}"


def export_all(audio: AudioData, folder: Path, *, mixes: Mapping[int, tuple[int, int]] | None = None, progress: Callable[[int, int], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> int:
    """Every song as WAV and MIDI, every used effect as heard, and every stored sample. Returns the file count.

    `mixes` has the channel mask and voice limit of songs that levels play.
    """
    mixes = mixes or {}
    waves = synth.Waves()
    jobs: list[tuple[Path, Callable[[], bytes]]] = []
    for index, song in enumerate(audio.songs):
        info = sequence.song_info(song)
        if not info.notes:
            continue
        name = song_name(audio, index)
        mask, voices = mixes.get(index, (0xFFFF, synth.MUSIC_VOICES))
        muted = frozenset(channel for channel in range(16) if not mask >> channel & 1)
        jobs.append((folder / "Songs WAV" / file_name(index, name, ".wav"),
                     lambda i=index, m=muted, v=voices: synth.wav_bytes(
                         synth.render_song(audio, i, muted=m, voices=v, waves=waves, cancelled=cancelled))))
        jobs.append((folder / "Songs MIDI" / file_name(index, name, ".mid"),
                     lambda i=index, n=name: sequence.to_midi(audio.songs[i], audio.song_settings[i], audio.music_bank, n)))
    for index, row in enumerate(audio.effects):
        if row.sound:
            jobs.append((folder / "Sound effects" / file_name(index, audio.effect_names[index], ".wav"),
                         lambda i=index: synth.wav_bytes(synth.render_effect(audio, i, waves=waves))))
    for number, sound in enumerate(audio.sounds, 1):
        jobs.append((folder / "Sound samples" / file_name(number, audio.sound_names[number - 1], ".wav"),
                     lambda s=sound: synth.sample_wav(s, effect=True)))
    for index, instrument in enumerate(audio.music_bank.instruments):
        for zone, sound in enumerate(instrument.sounds if instrument else ()):
            low, high = sound.keymap.key_min, sound.keymap.key_max
            jobs.append((folder / "Instrument samples" / file_name(index, f"zone {zone} keys {low}-{high}", ".wav"),
                         lambda s=sound: synth.sample_wav(s)))
    for done, (path, make) in enumerate(jobs):
        if cancelled is not None and cancelled():
            raise synth.Cancelled
        if progress is not None:
            progress(done, len(jobs))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(make())
    return len(jobs)
