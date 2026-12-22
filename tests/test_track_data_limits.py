"""Track-data limits from the game: minimap rotation, texture clamping, export stream checks."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.core.editing import EditError, EditSession
from src.core.minimap import edit_minimap, MinimapSettings
from src.core.rom import RomImage
from src.core.textures import TextureHeader


@pytest.fixture(scope='module')
def rom() -> RomImage:
    paths = list(Path.cwd().glob('*.z64'))
    if not paths:
        pytest.skip('Original local Rev1 ROM absent')
    return RomImage.from_file(paths[0])


@pytest.fixture
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def test_minimap_rotation_stays_in_degrees(session: EditSession) -> None:
    raw = session.track_model(5).raw_data
    refs = session.minimap_references
    assert MinimapSettings.from_bytes(edit_minimap(raw, {'rotation': 359}, refs)).values['rotation'] == 359
    for bad in (360, 32769, 65535):
        with pytest.raises(ValueError, match='0..359'):
            edit_minimap(raw, {'rotation': bad}, refs)


def test_every_stock_minimap_rotation_is_within_degrees(session: EditSession) -> None:
    for index in range(55):
        assert 0 <= MinimapSettings.from_bytes(session.track_model(index).raw_data).values['rotation'] <= 359


@pytest.mark.parametrize('size,clamped', [(1, False), (32, False), (64, False), (128, True), (48, True)])
def test_texture_wrap_follows_the_loaders_power_of_two_test(size: int, clamped: bool) -> None:
    raw = bytearray(32)
    raw[0] = raw[1] = size
    raw[2] = 0  # RGBA16
    raw[18] = 1
    header = TextureHeader.from_bytes(bytes(raw))
    assert header.clamp_u is clamped and header.clamp_v is clamped


def test_material_only_edits_run_the_stream_and_heap_checks(session: EditSession, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.core.export_builder as editing
    calls: list[str] = []
    real_stream, real_heap = editing.verify_geometry_stream, editing.runtime_track_bytes
    monkeypatch.setattr(editing, 'verify_geometry_stream', lambda *a: (calls.append('stream'), real_stream(*a))[1])
    monkeypatch.setattr(editing, 'runtime_track_bytes', lambda *a, **k: (calls.append('heap'), real_heap(*a, **k))[1])
    session.edit_minimap(5, {'rotation': 90})
    assert session.export_report().can_export
    assert calls.count('stream') >= 1 and calls.count('heap') >= 1
