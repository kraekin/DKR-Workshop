"""The low bugs of the second code review (2026-12-22), core side. Every test failed before its fix,
except the controls marked as such."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import struct
import zlib

import numpy as np
from PIL import Image
import pytest

from audio_samples import midi_file, note
from src.core import animation_io, audio_edit, audio_midi, audio_synth, game_text, image_assets, image_batch
from src.core.editing import EditSession
from src.core.level_model import LevelModel
from src.core.object_structure import ObjectTemplate
from src.core.rom import LUT_END, LUT_START, AssetType, RomImage, parse_asset_lut
from src.core.objects import load_object_map
from src.core.track_controllers import ANIMATOR, animator_batch, retarget_entry
from src.core.track_import import ImportOptions, default_materials, parse_obj
from src.core.track_segments import compile_segmented_obj

TRACKS = AssetType.LEVEL_MODELS


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


# 27. Unsaved changes ------------------------------------------------------------------------------

def test_undoing_an_added_object_is_the_saved_state_again(session: EditSession, tmp_path: Path) -> None:
    first = session.add_object(73, ObjectTemplate(78), (-1000, 100, -7000))
    session.save_project(tmp_path / 'a.dkrproj', 5)
    assert not session.dirty
    second = session.add_object(73, ObjectTemplate(78), (-1100, 100, -7000))
    assert session.dirty and second != first
    session.undo()
    assert not session.dirty
    session.redo()
    assert session.dirty
    session.undo()
    assert session.add_object(73, ObjectTemplate(78), (-1200, 100, -7000)) not in (first, second)  # Never used again.


# 28. Names ----------------------------------------------------------------------------------------

def test_a_long_name_with_a_space_at_the_cut_reopens(session: EditSession, tmp_path: Path) -> None:
    name = 'A name with a space right here x and more'
    assert name[30] == ' '
    session.set_audio(audio_edit.set_effect(session.audio, 5, session.audio.effects[5], name), 'Name')
    session.save_project(tmp_path / 'a.dkrproj', 5)
    again = EditSession.load_project(tmp_path / 'a.dkrproj', base_path=session.rom.source_path)
    assert again.audio.effect_names[5] == session.audio.effect_names[5] == name[:30]


# 29. Textboxes ------------------------------------------------------------------------------------

LEFTOVER = b'OLD TEXT\0MORE OLD\0\2'


def _shown(raw: bytes, page: int) -> list[bytes]:
    """The strings dialogue_challenge_loop draws (game_text.c:407), with an older entry left in the buffer."""
    data = raw + b'\2' + LEFTOVER
    sizes = {code: 1 + count for code, (_, count) in game_text.COMMANDS.items()}

    def commands(at: int) -> int:
        while 3 <= data[at] < 13:
            at += sizes[data[at]]
        return at
    at = ones = 0
    while page != ones and data[at] != 2:
        at = commands(at)
        ones += data[at] == 1
        at += 1
    at = commands(at)
    drawn = []
    while True:
        drawn.append(data[at:data.index(0, at)])
        while data[at] > 0:
            at += 1
        while data[at] == 0:
            at += 1
        if data[at] < 3:
            return drawn
        at = commands(at)


@pytest.mark.parametrize('script, pages', [
    ('ABCDE\n[align centre]', [[b'ABCDE']]),
    ('ABCDEF\n[page]', [[b'ABCDEF'], []]),
    ('ABC\n[page]\n[page]\nDEF', [[b'ABC'], [], [b'DEF']]),
    ('ABC\n[page]\n[align centre]\n[page]\nDEF', [[b'ABC'], [], [b'DEF']]),
    ('[page]\nABC', [[], [b'ABC']]),
    ('ABC\n[page]\nDEF', [[b'ABC'], [b'DEF']]),  # Control: always worked.
])
def test_a_textbox_shows_only_its_own_text(session: EditSession, script: str, pages: list[list[bytes]]) -> None:
    raw = game_text.encode_textbox(game_text.parse_textbox_script(script))
    assert [[line for line in _shown(raw, n) if line] for n in range(len(pages))] == pages
    game_text.validate(session, 3, session.original_asset(AssetType.GAME_TEXT, 3), raw)
    assert game_text.textbox_script(raw) == script


# 34. Bad files ------------------------------------------------------------------------------------

TRIANGLE = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], np.float32).tobytes()


def _document(uri: str) -> dict:
    return {'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}], 'nodes': [{'mesh': 0}],
            'meshes': [{'primitives': [{'attributes': {'POSITION': 0}}]}],
            'accessors': [{'bufferView': 0, 'componentType': 5126, 'count': 3, 'type': 'VEC3'}],
            'bufferViews': [{'buffer': 0, 'byteLength': 36}], 'buffers': [{'byteLength': 36, 'uri': uri}]}


def test_gltf_finds_a_bin_with_an_encoded_name(tmp_path: Path) -> None:
    (tmp_path / 'my model (1).bin').write_bytes(TRIANGLE)
    (tmp_path / 'a.gltf').write_text(json.dumps(_document('my%20model%20%281%29.bin')), 'utf-8')
    assert animation_io.read_gltf(tmp_path / 'a.gltf').mesh_nodes == [0]


def test_gltf_encoded_name_cannot_leave_the_folder(tmp_path: Path) -> None:
    (tmp_path / 'x').mkdir()
    (tmp_path / 'b.bin').write_bytes(TRIANGLE)
    for uri in ('%2e%2e/b.bin', '..%2Fb.bin', '%2E%2E%5Cb.bin', 'C%3A%5Cb.bin'):
        (tmp_path / 'x/a.gltf').write_text(json.dumps(_document(uri)), 'utf-8')
        with pytest.raises(animation_io.AnimationFileError, match='next to the glTF'):
            animation_io.read_gltf(tmp_path / 'x/a.gltf')


@pytest.mark.parametrize('change', [
    lambda d: d.update(asset=[]), lambda d: d['nodes'][0].update(mesh=7), lambda d: d['scenes'][0].update(nodes=[9]),
    lambda d: d['meshes'][0]['primitives'][0].update(attributes={}), lambda d: d['accessors'][0].update(bufferView=5),
    lambda d: d.update(nodes=5), lambda d: d['bufferViews'][0].pop('buffer'), lambda d: d['nodes'][0].update(children=None),
    lambda d: d['buffers'][0].update(uri='data:x'), lambda d: d['nodes'][0].update(matrix=[1, 2])],
    ids=['asset', 'mesh', 'root', 'position', 'view', 'nodes', 'buffer', 'children', 'data', 'matrix'])
def test_a_malformed_gltf_is_refused_with_a_message(tmp_path: Path, change) -> None:
    document = _document('data:application/octet-stream;base64,' + base64.b64encode(TRIANGLE).decode())
    change(document)
    (tmp_path / 'a.gltf').write_text(json.dumps(document), 'utf-8')
    with pytest.raises(ValueError):  # What the windows catch.
        animation_io.read_gltf(tmp_path / 'a.gltf')


def _huge_png(path: Path) -> Path:
    """A valid header that claims 20,000 x 20,000 pixels."""
    Image.new('RGBA', (1, 1)).save(path)
    data = bytearray(path.read_bytes())
    data[16:24] = struct.pack('>2I', 20000, 20000)
    data[29:33] = struct.pack('>I', zlib.crc32(data[12:29]))
    path.write_bytes(data)
    return path


def test_a_huge_png_is_refused_with_a_message(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        image_assets.read_png(_huge_png(tmp_path / 'a.png'), (32, 32))


NESTED = '{"a":' + '[' * 200000 + ']' * 200000 + '}'


def test_a_deeply_nested_file_is_refused_with_a_message(session: EditSession, tmp_path: Path) -> None:
    path = tmp_path / 'a.json'
    path.write_text(NESTED)
    for read in (lambda: EditSession.load_project(path, base_path=session.rom.source_path),
                 lambda: image_batch.stage_image_batch(session, path), lambda: animation_io.read_gltf(path)):
        with pytest.raises(ValueError):
            read()


# 35. MIDI -----------------------------------------------------------------------------------------

def _played(session: EditSession, pedal: list[tuple[int, bytes]]) -> np.ndarray:
    events = [*pedal, *note(0, 240, 60), *note(3840, 240, 60)]
    file = audio_midi.read_midi(midi_file(events))
    song = audio_midi.convert(file, {(0, 0): audio_midi.PartChoice(52)}, session.audio.music_bank).song
    audio = audio_edit.set_song(session.audio, 5, song, session.audio.song_settings[5], 'x')
    return audio_synth.render_song(audio, 5).astype(np.float64)


def test_the_preview_holds_notes_with_the_pedal(session: EditSession) -> None:
    """csplayer.c:643 and :732: a note let go with the pedal down sounds until the pedal comes up."""
    down, up = b'\xb0\x40\x7f', b'\xb0\x40\x00'
    dry = _played(session, [])
    held = _played(session, [(0, down), (1920, up)])
    late = _played(session, [(120, down), (1920, up)])
    ticks = lambda n: round(n / 480 * .5 * audio_synth.RATE)
    middle = slice(ticks(1200), ticks(1800))
    assert np.abs(held[middle]).max() > 20 * max(np.abs(dry[middle]).max(), 1)
    np.testing.assert_allclose(late[middle], held[middle], atol=2)
    after = slice(ticks(3200), ticks(3800))
    assert np.abs(held[after]).max() < np.abs(held[middle]).max() / 20  # Let go with the pedal.


def test_midi_running_status_goes_on_after_a_meta_event() -> None:
    body = bytes((0, 0x90, 60, 100, 10, 0xFF, 0x01, 1, 65, 10, 60, 0, 0, 0xFF, 0x2F, 0))
    data = b'MThd' + struct.pack('>IHHH', 6, 0, 1, 480) + b'MTrk' + struct.pack('>I', len(body)) + body
    assert [(n.tick, n.a, n.length) for n in audio_midi.read_midi(data).channels[0]] == [(0, 60, 20)]


# 36. Stacked surfaces -----------------------------------------------------------------------------

def _floors(count: int) -> str:
    rows = []
    for i in range(count):
        y = 100 + 60 * i
        rows += [f'v -5500 {y} -11000', f'v -5500 {y} -10700', f'v -5200 {y} -10700', f'v -5200 {y} -11000',
                 f'f {4*i+1} {4*i+2} {4*i+3}', f'f {4*i+1} {4*i+3} {4*i+4}']
    return '\n'.join(rows) + '\n'


def _import(session: EditSession, text: str) -> bytes:
    mesh = parse_obj(text)
    base = session.original_asset(TRACKS, 5)
    return compile_segmented_obj(mesh, base, session.material_references, default_materials(mesh, session.track_model(5)),
                                 ImportOptions(scale=1.0)).raw


@pytest.mark.parametrize('count', [10, 12])
def test_an_import_with_too_many_floors_warns(session: EditSession, count: int) -> None:
    report = session.preview_track_import(5, _import(session, _floors(count)))
    assert any('above one another' in warning for warning in report.warnings) == (count > 10)


# 38. Old imported tracks --------------------------------------------------------------------------

def _middles(model: LevelModel, segment: int, batch: int) -> set[tuple[float, ...]]:
    s = model.segments[segment]
    end = (*s.batches[1:], s.terminal_batch)[batch]
    faces = s.vertices[s.indices[s.batches[batch].faces_offset:end.faces_offset]]
    return {tuple(np.round(face.mean(axis=0), 2)) for face in faces.astype(np.float64)}


def test_an_old_track_keeps_its_animator_on_its_surface(session: EditSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import src.core.track_import as importer
    import src.core.track_segments as spatial
    rows = []
    for i in range(20):
        x, z = -5500 + (i % 5) * 100, -11000 + (i // 5) * 100
        rows += [f'v {x} 150 {z}', f'v {x} 150 {z+30}', f'v {x+30} 150 {z}', f'f {i*3+1} {i*3+2} {i*3+3}']
    with monkeypatch.context() as patch:
        patch.setattr(importer, 'MAX_BATCH_VERTICES', 32)
        patch.setattr(spatial, 'MAX_BATCH_VERTICES', 32)
        old = _import(session, '\n'.join(rows) + '\n')
    assert session.import_track(5, old)
    kind = next(o for o in range(400) if session.database.resolve(o).behavior_id == ANIMATOR)
    level = next(level for level in session._catalog.levels if level.header.geometry_id == 5)
    key = session.add_object(level.header.object_map_id, ObjectTemplate(kind), (-5300, 150, -10850))
    session.apply_entries({key: retarget_entry(session.object(key).raw_data, ANIMATOR, 1)}, 'Animate batch 1')
    before = session.track_model(5)
    target = animator_batch(before, session.object(key).position, 1)
    assert target is not None and target[1] == 1
    session.save_project(tmp_path / 'a.dkrproj', 5)
    loaded = EditSession.load_project(tmp_path / 'a.dkrproj', base_path=session.rom.source_path)
    data = loaded.build_rom()
    exported = RomImage(data, session.rom.byte_order, parse_asset_lut(data, LUT_START, LUT_END))
    after = LevelModel.from_bytes(exported.read_asset(TRACKS, 5, decompress=True), model_id=5)
    animator = next(o for o in load_object_map(exported, key[0], session.database).objects if o.definition.behavior_id == ANIMATOR)
    now = animator_batch(after, animator.position, struct.unpack_from('>b', animator.raw_data, 8)[0])
    assert now is not None and _middles(after, *now) <= _middles(before, *target)
    # One animator moves one batch, so the rest of a batch that had to be split stands still.
    assert any('animator' in warning.casefold() for warning in loaded.export_report().warnings)
