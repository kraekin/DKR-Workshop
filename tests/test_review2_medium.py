"""The medium bugs of the second code review (2026-12-22), core side. Every test failed before its fix,
except a few parameter values that were already right."""
from __future__ import annotations

import base64
from dataclasses import replace
import json
from pathlib import Path
import struct

import numpy as np
from PIL import Image
import pytest

from audio_samples import midi_file, note
from src.core import animation_io, audio_edit, audio_midi, audio_sequence, audio_synth, image_assets, texture_editing, track_artwork
from src.core.editing import EditError, EditSession
from src.core.global_objects import edit_definition, plan_global_objects
from src.core.level_model import LevelModel
from src.core.materials import MaterialEdit
from src.core.object_structure import ObjectTemplate
from src.core.prop_merge import MergeError, Prop, merge_props
from src.core.rom import AssetType, RomImage
from src.core.track_import import parse_obj, wave_tiles

OBJECTS, MODELS, TRACKS = AssetType.OBJECTS, AssetType.OBJECT_MODELS, AssetType.LEVEL_MODELS
BOULDER_ID = 79


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def _reopens(session: EditSession, path: Path) -> None:
    session.save_project(path)  # Refuses a project that would not open again.
    loaded = EditSession.load_project(path)
    assert loaded._signature() == session._signature() and loaded.build_rom() == session.build_rom()


# 13. Merged props and waves -----------------------------------------------------------------------

def _waves(raw: bytes) -> tuple[int, int, dict[int, tuple[int, int]]] | None:
    """The size and corners of the wave tiles as the game places them (waves.c func_800BBE08, func_800BBF78)."""
    model = LevelModel.from_bytes(raw)
    start = struct.unpack_from('>I', raw, 4)[0]
    waves = [raw[start + s.index * 0x44 + 0x2B] for s in model.segments]
    boxes = [tuple(int(v) for v in (*s.bounds.minimum, *s.bounds.maximum)) for s in model.segments]
    found = wave_tiles(boxes, [[b.flags for b in s.batches] for s in model.segments], waves)
    if found is None or not any(waves):
        return None
    grid, tiles = found
    return grid.size_x, grid.size_z, {i: (grid.origin[0] + x * grid.size_x, grid.origin[1] + z * grid.size_z)
                                      for i, (x, z) in enumerate(tiles) if waves[i]}


def test_a_merged_prop_never_moves_the_waves(session: EditSession, rom: RomImage) -> None:
    boulder = next(d for d in session.database.definitions if d.header_id == session.object_translation[BOULDER_ID])
    model = session.object_resources.library.model(boulder.model_ids[0])
    merged = refused = 0
    for track in (6, 8, 10):
        raw = rom.read_asset(TRACKS, track, decompress=True)
        before = _waves(raw)
        if before is None:
            continue
        parsed = LevelModel.from_bytes(raw)
        for index in before[2]:
            low, high = parsed.segments[index].bounds.minimum, parsed.segments[index].bounds.maximum
            for x, z in ((low[0], (low[2] + high[2]) / 2), (high[0], (low[2] + high[2]) / 2),
                         ((low[0] + high[0]) / 2, low[2]), ((low[0] + high[0]) / 2, high[2])):
                transform = np.diag([.5, .5, .5, 1.0])
                transform[:3, 3] = x, high[1], z
                try:
                    result = merge_props(raw, [Prop((0, 0), 'Boulder', transform, model)], session.material_references)
                except MergeError as error:
                    refused += 'waves' in str(error)
                    continue
                merged += 1
                assert _waves(result.raw) == before, (track, index, x, z)
    assert merged and refused


# 14, 15. glTF -------------------------------------------------------------------------------------

def _gltf(path: Path, document: dict, arrays: list[tuple[np.ndarray, str]]) -> Path:
    data, views, accessors = b'', [], []
    for values, kind in arrays:
        raw = values.tobytes()
        views.append({'buffer': 0, 'byteOffset': len(data), 'byteLength': len(raw)})
        accessors.append({'bufferView': len(views) - 1, 'componentType': 5126 if values.dtype == np.float32 else 5123,
                          'count': len(values), 'type': kind})
        data += raw + bytes(-len(raw) % 4)
    path.write_text(json.dumps({'asset': {'version': '2.0'}, 'scene': 0, 'bufferViews': views, 'accessors': accessors, 'buffers': [
        {'byteLength': len(data), 'uri': 'data:application/octet-stream;base64,' + base64.b64encode(data).decode()}], **document}), 'utf-8')
    return path


TRIANGLE = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], np.float32)
FACE = np.array([0, 1, 2], np.uint16)
PRIMITIVE = {'attributes': {'POSITION': 0}, 'indices': 1}


@pytest.mark.parametrize('fps', [24, 30, 60])
def test_constant_keys_give_the_pose_they_hold(tmp_path: Path, fps: int) -> None:
    times = (np.arange(40) / fps).astype(np.float32)
    moves = np.column_stack((np.arange(40), np.zeros(40), np.zeros(40))).astype(np.float32)
    path = _gltf(tmp_path / 'step.gltf', {
        'scenes': [{'nodes': [0]}], 'nodes': [{'mesh': 0}], 'meshes': [{'primitives': [PRIMITIVE]}],
        'animations': [{'channels': [{'sampler': 0, 'target': {'node': 0, 'path': 'translation'}}],
                        'samplers': [{'input': 2, 'output': 3, 'interpolation': 'STEP'}]}]},
        [(TRIANGLE, 'VEC3'), (FACE, 'SCALAR'), (times, 'SCALAR'), (moves, 'VEC3')])
    scene = animation_io.read_gltf(path)
    rest = scene.rest()[0, 0]
    for wanted in (None, 40):
        sampled = animation_io.sample_times(scene.animations[0], wanted)
        poses = [round((scene._pose(0, t)[0, 0] - rest) / 100) for t in sampled]
        assert poses == list(range(40))


def _normals(text: str) -> list[np.ndarray]:
    mesh = parse_obj(text)
    points = [np.array([mesh.vertices[c.vertex] for c in face.corners]) for face in mesh.faces]
    return [np.cross(p[1] - p[0], p[2] - p[0]) for p in points]


def test_mirrored_parts_keep_their_outside(tmp_path: Path) -> None:
    # glTF 2.0, 3.7.2.1: a node whose transform has a negative determinant turns its triangles around.
    path = _gltf(tmp_path / 'mirror.gltf', {
        'scenes': [{'nodes': [0, 1]}], 'nodes': [{'mesh': 0}, {'mesh': 0, 'scale': [-1, 1, 1], 'translation': [-1, 0, 0]}],
        'meshes': [{'primitives': [PRIMITIVE]}]}, [(TRIANGLE, 'VEC3'), (FACE, 'SCALAR')])
    plain, mirrored = _normals(animation_io.read_gltf(path).obj_text())
    assert plain[2] > 0 and mirrored[2] > 0


def test_a_mirrored_skin_keeps_its_outside(tmp_path: Path) -> None:
    joints, weights = np.zeros((3, 4), np.uint16), np.tile(np.array([1, 0, 0, 0], np.float32), (3, 1))
    path = _gltf(tmp_path / 'skin.gltf', {
        'scenes': [{'nodes': [0, 1]}], 'nodes': [{'mesh': 0, 'skin': 0}, {'scale': [-1, 1, 1]}], 'skins': [{'joints': [1]}],
        'meshes': [{'primitives': [{'attributes': {'POSITION': 0, 'JOINTS_0': 2, 'WEIGHTS_0': 3}, 'indices': 1}]}]},
        [(TRIANGLE, 'VEC3'), (FACE, 'SCALAR'), (joints, 'VEC4'), (weights, 'VEC4')])
    assert _normals(animation_io.read_gltf(path).obj_text())[0][2] > 0


# 16. OBJ names ------------------------------------------------------------------------------------

@pytest.mark.parametrize('name', ["Taj's hut", 'Sign #2', '"Quoted"', "Kid's #1 \"best\""])
def test_obj_and_mtl_agree_on_any_material_name(tmp_path: Path, name: str) -> None:
    Image.new('RGBA', (16, 16), 'red').save(tmp_path / "it's #1.png")
    (tmp_path / "bob's track.mtl").write_text(f"# Bob's materials\nnewmtl {name}\nKd 1 1 1 # white\nmap_Kd it's #1.png\n", 'utf-8')
    text = f"# Bob's track\nmtllib bob's track.mtl\no Bob's\nv 0 0 0 # first\nv 1 0 0\nv 0 1 0\nusemtl {name}\nf 1 2 3\n"
    path = tmp_path / 'track.obj'
    path.write_text(text, 'utf-8')
    materials, warnings = track_artwork.read_obj_materials(path)
    assert not warnings and [face.material for face in parse_obj(text).faces] == [name] == list(materials)
    assert materials[name].image == (tmp_path / "it's #1.png").resolve()


# 17. 16-bit PNGs ----------------------------------------------------------------------------------

def test_16_bit_greyscale_pngs_keep_their_shades(tmp_path: Path) -> None:
    from src.ui import texture_editor
    path = tmp_path / 'grey16.png'
    shades = np.linspace(0, 65535, 256).round().astype(np.uint16)
    Image.fromarray(np.tile(shades, (4, 1))).save(path)
    for read in (lambda: image_assets.read_png(path, (256, 4)), lambda: track_artwork.read_png(path), lambda: texture_editor.read_png(path)):
        pixels = read()
        assert np.abs(pixels[0, :, 0].astype(int) - np.arange(256)).max() <= 1 and (pixels[..., 3] == 255).all()


# 18, 20. Sound effects ----------------------------------------------------------------------------

def test_a_volume_that_is_silent_in_the_game_is_silent_in_the_preview(session: EditSession) -> None:
    # sound_play sends volume * 256 to a signed 16-bit field, so 128 and up are negative (audio.c:834, audiosfx.h).
    audio = session.audio
    index = next(i for i, row in enumerate(audio.effects) if row.sound)
    loud = audio_edit.set_effect(audio, index, replace(audio.effects[index], volume=127))
    assert np.abs(audio_synth.render_effect(loud, index)).max() > 0
    for volume in (128, 255):
        changed = audio_edit.set_effect(audio, index, replace(audio.effects[index], volume=volume))
        assert not np.abs(audio_synth.render_effect(changed, index)).any()


def test_a_silent_volume_is_reported(session: EditSession) -> None:
    index = next(i for i, row in enumerate(session.audio.effects) if row.sound)
    session.set_audio(audio_edit.set_effect(session.audio, index, replace(session.audio.effects[index], volume=200)), 'volume')
    assert any('silent' in line for line in session.audio_problems()[1])


@pytest.mark.parametrize('rate', [8000, 11025, 16000, 22050])
def test_a_sound_ends_with_its_sample(session: EditSession, rate: int) -> None:
    wave = next(s.wave for s in session.audio.sounds if s.wave.loop is None)
    sound = audio_edit.effect_sound(wave, rate)
    # The game divides the decay time by the pitch (audiosfx.c:408).
    held = sound.envelope.decay / 1e6 / 2 ** (sound.effect_cents / 1200)
    assert held == pytest.approx(wave.length / rate, rel=.01)


# 19. Repeating songs ------------------------------------------------------------------------------

def _heard(song: bytes, passes: int) -> list[tuple[int, tuple]]:
    """Every note with its channel's program, bend and controls, following __CSPHandleMIDIMsg."""
    channels: dict[int, dict] = {}
    out = []
    for event in audio_sequence.events(song, passes=passes):
        now = channels.setdefault(event.channel, {'program': 0, 'bend': 0, 64: 0, 91: 0, 7: 127, 10: 64})
        if event.kind == audio_sequence.PROGRAM:
            now['program'] = event.a
        elif event.kind == audio_sequence.BEND:
            now['bend'] = event.a
        elif event.kind == audio_sequence.CONTROL:
            now[event.a] = event.b
        elif event.kind == audio_sequence.NOTE:
            out.append((event.tick, (event.channel, event.a, *(now[k] for k in ('program', 'bend', 64, 91, 7, 10)))))
    return out


def _song(session: EditSession, events: list[tuple[int, bytes]], loop: tuple[int, int] | None, tempos=()) -> bytes:
    file = audio_midi.read_midi(midi_file([(tick, b'\xff\x51\x03' + value.to_bytes(3, 'big')) for tick, value in tempos], events))
    choices = {(0, 0): audio_midi.PartChoice(52), (0, 1): audio_midi.PartChoice(6)}
    return audio_midi.convert(file, choices, session.audio.music_bank, loop).song


NOTES = [event for beat in range(8) for event in note(beat * 480, 400, 60)]


@pytest.mark.parametrize('late', [False, True])
@pytest.mark.parametrize('change', [b'\xe0\x00\x60', b'\xb0\x40\x7f', b'\xb0\x5b\x50'], ids=['bend', 'pedal', 'reverb'])
def test_a_repeat_starts_like_the_first_time(session: EditSession, change: bytes, late: bool) -> None:
    notes = [event for event in NOTES if not late or event[0] >= 1920]  # Late: the part starts inside the loop.
    song = _song(session, notes + [(2900, change)], (960, 3840))
    first = [heard for tick, heard in _heard(song, 1) if 960 <= tick < 3840]
    both = [heard for tick, heard in _heard(song, 2) if tick >= 960]
    assert both == first * 2


def test_a_bend_ends_when_the_file_ends_it(session: EditSession) -> None:
    events = [*note(0, 400, 60), (100, b'\xe0\x00\x60'), (480, b'\xc0\x01'), (500, b'\xe0\x00\x40'), *note(960, 400, 60)]
    assert [heard[3] for _, heard in _heard(_song(session, events, None), 1)] == [0, 0]


@pytest.mark.parametrize('loop', [(0, 3840), (960, 3840)])
@pytest.mark.parametrize('tempos', [[(0, 500_000)], [(0, 500_000), (480, 400_000)], [(0, 500_000), (960, 400_000)]])
def test_a_repeat_keeps_the_final_lap_speed(session: EditSession, loop: tuple[int, int], tempos: list[tuple[int, int]]) -> None:
    # The final lap multiplies the tempo once (racer.c:4486); a tempo event in the repeat would undo it.
    song = _song(session, NOTES, loop, tempos)
    count = [sum(e.kind == audio_sequence.TEMPO for e in audio_sequence.events(song, passes=n)) for n in (1, 3)]
    changes = any(loop[0] < tick < loop[1] for tick, _ in tempos)
    assert changes or count[0] == count[1]
    now = [(e.tick, e.a) for e in audio_sequence.events(song, passes=1) if e.kind == audio_sequence.TEMPO]
    assert dict(now)[max(tick for tick, _ in now)] == tempos[-1][1]


# 21. Clips of copied models -----------------------------------------------------------------------

def _animated(session: EditSession, clips: int) -> int:
    return next(m for d in session.database.definitions if d.model_type == 0 for m in d.model_ids if session.clip_count(m) == clips)


def test_a_copied_model_without_clips_can_be_saved(session: EditSession, tmp_path: Path) -> None:
    model = session.add_object_model(_animated(session, 1))
    assert session.clip_count(model) == 1
    session.remove_clip(model, 0)
    _reopens(session, tmp_path / 'clips.dkrproj')
    session.undo()
    assert session.clip_count(model) == 1
    session.redo()
    assert session.clip_count(model) == 0
    session.remove_last_object_model()
    session.undo()
    assert session.clip_count(model) == 0


def test_a_type_can_use_a_copied_model_with_another_clip(session: EditSession, tmp_path: Path) -> None:
    source = next(d for d in session.database.definitions if d.model_type == 0 and len(d.model_ids) == 1
                  and session.clip_count(d.model_ids[0]) >= 1)
    model = session.add_object_model(source.model_ids[0])
    session.add_object_type(source.header_id, 'Copy')
    header = session.object_header_count - 1
    session.set_object_type(header, edit_definition(session.current_asset(OBJECTS, header), 'model_0', model))
    session.duplicate_clip(model, 0)
    report = session.export_report()
    assert report.can_export, report.errors
    _reopens(session, tmp_path / 'more.dkrproj')


# 22. Remove newest --------------------------------------------------------------------------------

def _new_texture(session: EditSession, like: int = 0) -> int:
    return session.add_texture(session.current_asset(AssetType.TEXTURES_2D, like))


def test_newest_texture_in_a_header_stays(session: EditSession) -> None:
    definition = next(d for d in session.database.definitions
                      if struct.unpack_from('>H', d.raw_data, 0x34)[0] not in (0,) and struct.unpack_from('>h', d.raw_data, 0x32)[0]
                      and not struct.unpack_from('>H', d.raw_data, 0x34)[0] & 0x8000)
    new = _new_texture(session, struct.unpack_from('>H', definition.raw_data, 0x34)[0])
    raw = edit_definition(session.current_asset(OBJECTS, definition.header_id), 'shadow_texture', new)
    session.apply_global_objects(plan_global_objects(session, {definition.header_id: raw}))
    with pytest.raises(EditError, match='uses it'):
        session.remove_last_image(AssetType.TEXTURES_2D)


@pytest.mark.parametrize('kind', ['texture', 'sprite'])
def test_newest_artwork_of_a_particle_stays(session: EditSession, kind: str) -> None:
    section = AssetType.TEXTURES_2D if kind == 'texture' else AssetType.SPRITES
    wanted = {'texture': lambda raw: raw[0] not in (0x80,) and 0 <= struct.unpack_from('>h', raw, 4)[0], 'sprite': lambda raw: raw[0] == 0x80}[kind]
    index = next(i for i in range(70) if wanted(session.current_asset(AssetType.PARTICLES, i)))
    raw = bytearray(session.current_asset(AssetType.PARTICLES, index))
    old = struct.unpack_from('>H', raw, 4)[0]
    if kind == 'texture':
        new = _new_texture(session)
    else:
        session._record_image_changes({section: (session.current_asset(section, old),)}, {}, 'Add sprite')
        new = session.section_count(section) - 1
    struct.pack_into('>H', raw, 4, new)
    session.set_section_entry(AssetType.PARTICLES, index, bytes(raw))
    with pytest.raises(EditError, match='uses it'):
        session.remove_last_image(section)


def test_newest_model_in_a_menu_slot_stays(session: EditSession) -> None:
    raw = bytearray(session.current_asset(AssetType.MENU_ELEMENT_IDS, 0))
    model = session.add_object_model(struct.unpack_from('>H', raw, 8)[0])  # Slot 4: the vehicle image frame.
    struct.pack_into('>H', raw, 8, model)
    session.set_section_entry(AssetType.MENU_ELEMENT_IDS, 0, bytes(raw))
    with pytest.raises(EditError, match='uses'):
        session.remove_last_object_model()


# 23. Resized 3D textures --------------------------------------------------------------------------

def test_a_track_can_use_a_resized_texture(session: EditSession, tmp_path: Path) -> None:
    section = AssetType.TEXTURES_3D
    session.edit_track_materials(18, (MaterialEdit('texture', (16,), 72),))  # Texture 0's only user.
    raw = session.current_asset(section, 0)
    layout = texture_editing.layout_of(raw)
    small = replace(layout, width=layout.width // 2, height=layout.height // 2)
    session.rebuild_texture(section, 0, texture_editing.build_texture(
        small, tuple(frame[::2, ::2] for frame in texture_editing.decoded_frames(raw))))
    session.edit_track_materials(18, (MaterialEdit('texture', (16,), 0),))  # Back in its own slot.
    info = session.track_model(18).textures[16]
    assert (info.texture_id, info.width, info.height) == (0, small.width, small.height)
    for slot, used in enumerate(session.track_model(5).textures):
        if used.texture_id == 0:
            continue
        try:
            session.edit_track_materials(5, (MaterialEdit('texture', (slot,), 0),))
            break
        except EditError:  # Another draw pass.
            continue
    info = session.track_model(5).textures[slot]
    assert info.texture_id == 0
    assert (info.width, info.height) == (small.width, small.height)
    assert session.export_report().can_export
    _reopens(session, tmp_path / 'small.dkrproj')
    with pytest.raises(EditError, match='changed size'):
        session.revert_image(section, 0)


# 24. Merged props and object limits ---------------------------------------------------------------

def test_merged_props_free_their_object_slots(session: EditSession, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core import object_structure
    header = session.level_header(5)
    map_id = next(m for m in (header.object_map_id, header.secondary_object_map_id)
                  if any(o.definition.behavior_id == 13 for o in session.current_map(m).objects))
    point = next(o.position for o in session.current_map(map_id).objects if o.definition.behavior_id == 13)
    key = session.add_object(map_id, ObjectTemplate(BOULDER_ID), point)
    objects = sum(len(session.current_map(m).objects) for m in (header.object_map_id, header.secondary_object_map_id) if m >= 0)
    session.set_merged((key,), True)
    monkeypatch.setattr(object_structure, 'OBJECT_SLOTS', objects - 1)  # Room for all but the merged one.
    report = session.export_report()
    assert report.can_export, report.errors
