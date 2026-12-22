"""Audio edits of an editing session. No Qt/OpenGL.

Part of EditSession (editing.py), which holds the data these methods use. The whole audio is one value
(AudioData); unchanged parts are shared between undo steps.
"""
from __future__ import annotations

import hashlib
import json

from src.core.audio_bank import AudioData, load_audio
from src.core.audio_build import build_sections
from src.core.audio_edit import (MEMORY_LIMIT, MEMORY_WARNING, Memory, differences, document, memory, new_bytes, validate)
from src.core.audio_export import song_name
from src.core.edit_changes import AudioChange
from src.core.edit_common import EditError
from src.core.export_report import AssetDiff
from src.core.level_settings import FIELD_BY_KEY, write_field
from src.core.rom import AssetType


class AudioEdits:
    """Audio edits of an editing session."""

    @property
    def stock_audio(self) -> AudioData:
        if self._stock_audio is None:
            self._stock_audio = load_audio(self.rom)
        return self._stock_audio

    @property
    def audio(self) -> AudioData:
        """The game's audio with the session's edits."""
        return self.stock_audio if self._audio is None else self._audio

    @property
    def audio_edited(self) -> bool:
        return self._audio is not None

    def _install_audio(self, audio: AudioData | None) -> None:
        """None is the ROM's own audio."""
        if audio is not None and audio == self.stock_audio:
            audio = None
        self._audio = audio
        self._audio_sections = None
        self._audio_digest = b"" if audio is None else hashlib.sha256(
            json.dumps(document(self.stock_audio, audio), sort_keys=True).encode()).digest()
        self.audio_revision += 1

    def songs_in_use(self) -> dict[int, list[int]]:
        """Levels by the song their header plays."""
        users: dict[int, list[int]] = {}
        for level in self._catalog.levels:
            song = FIELD_BY_KEY["music"].read(self.current_asset(AssetType.LEVEL_HEADERS, level.index))
            assert isinstance(song, int)
            users.setdefault(song, []).append(level.index)
        return users

    def set_audio(self, audio: AudioData, label: str) -> bool:
        """One undo step. The new sections are built here, so anything that cannot be exported is refused now."""
        self._require_idle()
        before = self.audio
        if audio == before:
            return False
        try:
            validate(audio, self.stock_audio)
            build_sections(self.rom.section(AssetType.AUDIO_TABLE), self.rom.section(AssetType.AUDIO), self.stock_audio, audio)
        except (ValueError, ArithmeticError) as error:
            raise EditError(str(error)) from error
        if len(audio.songs) < len(before.songs):
            for song, levels in self.songs_in_use().items():
                if song >= len(audio.songs):
                    names = ", ".join(self._catalog.levels[index].name for index in levels)
                    raise EditError(f"Song {song} is still the music of {names}. Choose other music there first.")
        self._install_audio(audio)
        self._history[self._cursor:] = [AudioChange(before, audio, label, new_bytes(before, audio))]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = (AssetType.AUDIO, 0), None, ()
        return True

    def set_level_song(self, level: int, song: int) -> bool:
        """Plays a song in a level with every music channel on."""
        key = AssetType.LEVEL_HEADERS, level
        raw = write_field(write_field(self.current_asset(*key), "music", song), "instruments", 0xFFFF)
        return self._replace_asset(key, raw, "Set level music")

    def audio_sections(self) -> tuple[bytes, bytes]:
        """Sections 38 and 39 with the edits."""
        table, data = self.rom.section(AssetType.AUDIO_TABLE), self.rom.section(AssetType.AUDIO)
        if self._audio is None:
            return table, data
        if self._audio_sections is None:
            self._audio_sections = build_sections(table, data, self.stock_audio, self._audio)
        return self._audio_sections

    def audio_memory(self) -> tuple[Memory, Memory]:
        """Main memory the original and the edited audio take."""
        return (memory(self.rom.section(AssetType.AUDIO_TABLE), self.stock_audio.songs),
                memory(self.audio_sections()[0], self.audio.songs))

    def audio_problems(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Errors and warnings for the export report."""
        if self._audio is None:
            return (), ()
        silent = [f"{i} ({self.audio.effect_names[i]})" for i, row in enumerate(self.audio.effects) if row.volume > 127]
        warnings = (f"Sound effects {', '.join(silent)} are silent in the game: the highest volume is 127",) if silent else ()
        before, after = self.audio_memory()
        growth = after.total - before.total
        text = (f"Audio takes {growth:,} B more memory than in the original game (songs {after.songs - before.songs:+,}, "
                f"banks {after.banks - before.banks:+,})")
        if growth > MEMORY_LIMIT:
            return (f"{text}; the limit is {MEMORY_LIMIT:,} B. The longest song counts twice.",), warnings
        if growth > MEMORY_WARNING:
            return (), (*warnings, f"{text}. Test busy levels with several players.")
        return (), warnings

    def export_audio(self, sections: list[bytes], diffs: list[AssetDiff]) -> None:
        if self._audio is None:
            return
        validate(self._audio, self.stock_audio)
        old = sections[int(AssetType.AUDIO_TABLE)], sections[int(AssetType.AUDIO)]
        table, data = self.audio_sections()
        sections[int(AssetType.AUDIO_TABLE)], sections[int(AssetType.AUDIO)] = table, data
        before, after = self.audio_memory()
        users = self.songs_in_use()
        levels = tuple(f"{index}: {self._catalog.levels[index].name}" for song in range(len(self.audio.songs))
                       if song >= len(self.stock_audio.songs) or self.audio.songs[song] is not self.stock_audio.songs[song]
                       for index in users.get(song, ()))
        diffs.append(AssetDiff(int(AssetType.AUDIO), 0, "Audio", len(old[1]), len(data), len(old[1]), len(data), levels,
                               (f"Memory kept for audio while the game runs: {before.total:,} → {after.total:,} B",
                                *differences(self.stock_audio, self._audio))))

    def music_choices(self) -> tuple[tuple[int, str], ...]:
        return tuple((index, song_name(self.audio, index)) for index in range(len(self.audio.songs)))
