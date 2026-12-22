"""Phase 13: animation clips (add, replace, reorder, remove), clip files, and animated mesh rebuilds."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np
import pytest

from src.core import animation_clips as ac
from src.core import animation_io as aio
from src.core.editing import EditError, EditSession
from src.core.model_editing import encode_clip as edit_clip_offsets, clip_offsets
from src.core.object_models import AnimationClip, ObjectLibrary
from src.core.object_rebuild import ClipSamples, compile_animated, eligible
from src.core.project_io import load_project
from src.core.rom import LUT_END, LUT_START, AssetType, RomImage, parse_asset_lut
from src.core.textures import load_model_textures

MODELS, CLIPS, IDS = AssetType.OBJECT_MODELS, AssetType.OBJECT_ANIMATIONS, AssetType.ANIMATION_IDS
MODEL = 147  # Animated model with one clip and no matrix-split batches.
MULTI = 40   # Animated model with five clips.


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture(scope="module")
def library(rom: RomImage) -> ObjectLibrary:
    return ObjectLibrary(rom)


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def reload(raw: bytes) -> RomImage:
    return RomImage(raw, 'z64', parse_asset_lut(raw, LUT_START, LUT_END))


def save_and_load(session: EditSession, rom: RomImage, tmp_path: Path) -> EditSession:
    assert rom.source_path is not None
    path = tmp_path / 'p.dkrproj'
    path.write_text(json.dumps(session.project_document()))
    return load_project(EditSession, path, base_path=Path(rom.source_path).resolve())


def clip_data(library: ObjectLibrary, model: int, index: int) -> bytes:
    clip = library.clip(model, index)
    assert clip is not None
    return clip.raw_data


def test_stock_clips_reencode_exactly(rom: RomImage, library: ObjectLibrary) -> None:
    checked = 0
    for model in range(rom.count(MODELS)):
        for index in range(library.clip_count(model)):
            raw = clip_data(library, model, index)
            parsed = library.model(model)
            assert ac.encode_clip(parsed, ac.clip_positions(raw, parsed), ac.clip_headers(raw, parsed)) == raw
            checked += 1
        if checked > 60:
            break
    assert checked > 60


def test_clip_format_limits(library: ObjectLibrary) -> None:
    model = library.model(MODEL)
    raw = clip_data(library, MODEL, 0)
    positions = ac.clip_positions(raw, model)
    headers = ac.clip_headers(raw, model)
    jump = positions.copy()
    jump[1, 0, 0] = jump[0, 0, 0] + 200
    with pytest.raises(ac.ClipError, match='more keyframes'):
        ac.encode_clip(model, jump, headers)
    with pytest.raises(ac.ClipError, match='keyframes of'):
        ac.encode_clip(model, positions[:1], headers[:1])
    with pytest.raises(ac.ClipError, match='zero-padded'):
        ac.validate_clip_data(model, raw + bytes(16))
    # Automatic keyframes add frames for big steps, and loops end on the first pose.
    fitted = ac.fit_positions(jump.astype(float))
    assert len(fitted) > len(jump) and np.abs(np.diff(fitted, axis=0)).max() <= 127
    looped = ac.fit_positions(positions[:-1].astype(float) + [5, 0, 0], loop=True)
    assert np.array_equal(looped[0], looped[-1])
    assert len(ac.resample_headers(headers, 9)) == 9


def test_clip_list_edits_export_and_undo(session: EditSession, rom: RomImage, library: ObjectLibrary) -> None:
    first = clip_data(library, MULTI, 0)
    model = library.model(MULTI)
    positions = ac.clip_positions(first, model)
    longer = ac.encode_clip(model, ac.resample(positions.astype(float), 12).round(),
                            ac.resample_headers(ac.clip_headers(first, model), 12))
    assert session.add_clip(MULTI, longer) == 5
    session.move_clip(MULTI, 5, 1)
    session.remove_clip(MULTI, 4)
    assert session.duplicate_clip(MULTI, 0) == 1
    layout = session.clip_layout(MULTI)
    assert len(layout) == 6 and isinstance(layout[1], bytes) and layout[2] == longer
    # The editor's view and the exported ROM agree with the clip list.
    view = ObjectLibrary(session.asset_source)
    assert view.clip_count(MULTI) == 6 and clip_data(view, MULTI, 2) == longer
    exported = reload(session.build_rom())
    after = ObjectLibrary(exported)
    assert [clip_data(after, MULTI, i) for i in range(6)] == [session.clip_raw(MULTI, i) for i in range(6)]
    assert exported.count(CLIPS) == rom.count(CLIPS) + 1
    for other in range(rom.count(MODELS)):
        if other != MULTI:
            assert after.clip_count(other) == library.clip_count(other)
            if library.clip_count(other):
                assert clip_data(after, other, 0) == clip_data(library, other, 0)
    assert len(exported.section(IDS)) % 16 == 0
    while session.can_undo:
        session.undo()
    assert not session.clips_relaid and session.build_rom() == rom.data


def test_replacing_an_edited_stock_clip(session: EditSession, rom: RomImage, library: ObjectLibrary) -> None:
    stock = session.clip_stock_id(MODEL, 0)
    assert stock is not None
    original = clip_data(library, MODEL, 0)
    model = library.model(MODEL)
    offsets = clip_offsets(AnimationClip.from_bytes(original, model), model).copy()
    offsets[1, 0] += 3
    edited = edit_clip_offsets(original, model, offsets)
    session._replace_assets({(CLIPS, stock): edited}, 'Edit clip')
    assert session.clip_raw(MODEL, 0) == edited
    replacement = ac.encode_clip(model, ac.clip_positions(original, model)[::-1].copy(), ac.clip_headers(original, model))
    session.replace_clip(MODEL, 0, replacement)
    assert (CLIPS, stock) not in session._assets and session.clip_stock_id(MODEL, 0) is None
    session.undo()
    assert session.clip_raw(MODEL, 0) == edited and session.clip_stock_id(MODEL, 0) == stock
    session.undo()
    assert session.build_rom() == rom.data


def test_clip_limits_and_static_models(session: EditSession, rom: RomImage, library: ObjectLibrary) -> None:
    static = next(m for m in range(rom.count(MODELS)) if not library.clip_count(m) and not library.model(m).animated_count)
    raw = clip_data(library, MODEL, 0)
    with pytest.raises(EditError, match='no animated vertex groups'):
        session.add_clip(static, raw)
    with pytest.raises(EditError):
        session.add_clip(MULTI, raw)  # Clip of a model with other vertex groups.
    with pytest.raises(EditError, match='at most 127'):
        session._change_clips(MODEL, (raw,) * 128, 'too many')
    assert not session.can_undo


def test_project_round_trip_and_version_gate(session: EditSession, rom: RomImage, tmp_path: Path) -> None:
    session.duplicate_clip(MULTI, 2)
    session.move_clip(MULTI, 0, 4)
    copy = session.add_object_model(MODEL)
    session.duplicate_clip(copy, 0)
    expected = session.build_rom()
    document = session.project_document()
    assert document['version'] == 20 and len(document['clip_layouts']) == 2
    loaded = save_and_load(session, rom, tmp_path)
    assert loaded.build_rom() == expected
    assert loaded.clip_layout(MULTI) == session.clip_layout(MULTI)
    document['version'] = 19
    path = tmp_path / 'old.dkrproj'
    path.write_text(json.dumps(document))
    with pytest.raises(EditError, match='version 20'):
        assert rom.source_path is not None
        load_project(EditSession, path, base_path=Path(rom.source_path).resolve())


def test_gltf_and_obj_sequence_round_trips(rom: RomImage, library: ObjectLibrary, tmp_path: Path) -> None:
    model = library.model(MULTI)
    clips = [(f'clip_{i}', ac.clip_positions(clip_data(library, MULTI, i), model)) for i in range(library.clip_count(MULTI))]
    textures: dict = {}
    load_model_textures(rom, model.mesh, textures)
    scene = aio.read_gltf(aio.write_gltf(tmp_path / 'model.glb', model, clips, textures))
    assert [a.name for a in scene.animations] == [name for name, _ in clips]
    for index in range(len(clips)):
        times = aio.sample_times(scene.animations[index], None)
        match = aio.match_groups(model, scene.rest(), scene.sample(index, times), scene.group_joints(index, times),
                                 scene.group_joint_rest())
        raw = clip_data(library, MULTI, index)
        assert aio.build_clip(model, match.samples, None, headers=ac.clip_headers(raw, model)) == raw
    # Model 226's clips start away from the rest pose: the joints still match by
    # their rest positions, so every clip comes back exactly (it fell back before).
    other = library.model(226)
    stock = [clip_data(library, 226, i) for i in range(library.clip_count(226))]
    scene226 = aio.read_gltf(aio.write_gltf(tmp_path / 'm226.glb', other, [
        (f'clip_{i}', ac.clip_positions(raw, other)) for i, raw in enumerate(stock)]))
    for index, raw in enumerate(stock):
        times = aio.sample_times(scene226.animations[index], None)
        match = aio.match_groups(other, scene226.rest(), scene226.sample(index, times),
                                 scene226.group_joints(index, times), scene226.group_joint_rest())
        assert not match.warnings
        assert aio.build_clip(other, match.samples, None, headers=ac.clip_headers(raw, other)) == raw
    # Without joint names the vertices alone carry the motion; groups with no
    # drawn vertex (hidden reference points) follow the nearest group.
    times = aio.sample_times(scene.animations[0], None)
    match = aio.match_groups(model, scene.rest(), scene.sample(0, times))
    exact = np.abs(ac.fit_positions(match.samples) - clips[0][1]).max(axis=(0, 2)) <= 1
    assert exact.sum() >= model.animated_count - 4 and 'nearest group' in ' '.join(match.warnings)
    files = aio.write_obj_sequence(model, clips[1][1], tmp_path / 'seq', 'walk')
    samples = aio.read_obj_sequence(list(reversed(files)))
    match = aio.match_groups(model, None, samples)
    raw = clip_data(library, MULTI, 1)
    assert aio.build_clip(model, match.samples, None, headers=ac.clip_headers(raw, model)) == raw
    with pytest.raises(ac.ClipError, match='vertices'):
        aio.match_groups(library.model(MODEL), None, samples)


def test_animated_rebuild_from_gltf(session: EditSession, rom: RomImage, library: ObjectLibrary, tmp_path: Path) -> None:
    eligible(rom, MODEL, rom.read_asset(MODELS, MODEL, decompress=True), animated=True)
    model = library.model(MODEL)
    raw = clip_data(library, MODEL, 0)
    positions = ac.clip_positions(raw, model)
    textures: dict = {}
    load_model_textures(rom, model.mesh, textures)
    scene = aio.read_gltf(aio.write_gltf(tmp_path / 'm.glb', model, [('idle', positions), ('fast', positions[::2])], textures))
    clips = [ClipSamples(a.name, scene.sample(i, aio.sample_times(a, None))) for i, a in enumerate(scene.animations)]
    compiled, data = compile_animated(rom, MODEL, scene.obj_text(), clips, header=ac.clip_headers(raw, model)[0],
                                      nearest_references=True)
    rebuilt = compiled.raw
    assert len(data) == 2 and 0 < len(compiled.group_sources) <= ac.MAX_GROUPS
    with pytest.raises(EditError):
        session.add_clip(MODEL, data[0])  # Clips of the new mesh do not fit the old one.
    session.rebuild_animated_model(MODEL, rebuilt, data)
    assert session.clip_count(MODEL) == 2 and session.current_asset(MODELS, MODEL) == rebuilt
    exported = reload(session.build_rom())
    after = ObjectLibrary(exported)
    assert after.model(MODEL).animated_count == len(compiled.group_sources)
    assert [clip_data(after, MODEL, i) for i in range(2)] == list(data)
    loaded = save_and_load(session, rom, tmp_path)
    assert loaded.build_rom() == session.build_rom()
    session.undo()
    assert session.build_rom() == rom.data
    session.redo()
    assert session.clip_count(MODEL) == 2


def test_copied_animated_model_takes_new_clips(session: EditSession, library: ObjectLibrary) -> None:
    copy = session.add_object_model(MULTI)
    assert session.clip_count(copy) == library.clip_count(MULTI)
    session.remove_clip(copy, 0)
    exported = reload(session.build_rom())
    after = ObjectLibrary(exported)
    assert after.clip_count(copy) == library.clip_count(MULTI) - 1
    assert clip_data(after, copy, 0) == clip_data(library, MULTI, 1)
    ids = struct.unpack_from(f'>{exported.count(MODELS) + 1}h', exported.section(IDS))
    assert ids[-1] == exported.count(CLIPS)


def test_model_editor_clip_controls(session: EditSession, library: ObjectLibrary, tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication
    from src.ui.clip_import_dialog import ClipImportDialog
    from src.ui.model_editor import ModelEditorDialog
    app = QApplication.instance() or QApplication([])
    dialog = ModelEditorDialog(session, MULTI)
    assert dialog.add_clip.isEnabled() and dialog.import_animated.isEnabled()
    dialog.clip.setCurrentIndex(dialog.clip.findData(1))
    dialog._clip_operation('duplicate')
    assert session.clip_count(MULTI) == library.clip_count(MULTI) + 1 and dialog._clip_index() == 2
    assert 'new' in dialog.clip.currentText()
    model = library.model(MULTI)
    clips = [(f'clip_{i}', ac.clip_positions(clip_data(library, MULTI, i), model)) for i in range(2)]
    path = aio.write_gltf(tmp_path / 'clips.glb', model, clips)
    current = [session.clip_raw(MULTI, i) for i in range(session.clip_count(MULTI))]
    importer = ClipImportDialog(model, MULTI, current, [path], replace=0)
    importer.animation.setCurrentIndex(1)
    assert importer.clip is not None and importer.ok.isEnabled()
    assert ac.frame_count(importer.clip) == ac.frame_count(current[0])
    importer.mode.setCurrentIndex(importer.mode.findData('count'))
    importer.count.setValue(2)
    assert importer.clip is not None and ac.frame_count(importer.clip) == 2
    rebuild = ClipImportDialog(model, MULTI, current, [path], rebuild=True)
    assert rebuild.chosen_animations() == [0, 1]
    # Exports put the selected clip first (Blender plays the first animation);
    # rebuilds still take clips in clip-number order and Replace picks the matching one.
    path = aio.write_gltf(tmp_path / 'reordered.glb', model, clips[::-1])
    assert ClipImportDialog(model, MULTI, current, [path], rebuild=True).chosen_animations() == [1, 0]
    replace = ClipImportDialog(model, MULTI, current, [path], replace=1)
    assert aio.clip_number(replace.animation.currentText()) == 1 and replace.animation.currentData() == 0
    dialog.clip.setCurrentIndex(dialog.clip.findData(3))
    exported = tmp_path / 'selected.glb'
    from unittest import mock
    with mock.patch('src.ui.model_editor.QFileDialog.getSaveFileName', return_value=(str(exported), '')):
        dialog._export_gltf()
    assert [a.name for a in aio.read_gltf(exported).animations][:2] == ['clip_3', 'clip_0']
    assert 'clip_3 plays first' in dialog.message.text()
    dialog.close()
    app.processEvents()


def rebuild_from_export(session: EditSession, library: ObjectLibrary, model_id: int, path: Path) -> None:
    model = library.model(model_id)
    clips = [(f'clip_{i}', ac.clip_positions(clip_data(library, model_id, i), model)) for i in range(library.clip_count(model_id))]
    scene = aio.read_gltf(aio.write_gltf(path, model, clips))
    samples = [ClipSamples(a.name, scene.sample(i, aio.sample_times(a, None))) for i, a in enumerate(scene.animations)]
    compiled, data = compile_animated(session.rom, session.object_model_source(model_id), scene.obj_text(), samples, nearest_references=True)
    session.rebuild_animated_model(model_id, compiled.raw, data)


@pytest.mark.parametrize('model_id', [MULTI, 302])  # A rebuild with another group count, and one with the same count reordered.
def test_restoring_a_rebuilt_model_restores_its_clips(session: EditSession, rom: RomImage, library: ObjectLibrary,
                                                      tmp_path: Path, model_id: int) -> None:
    from PySide6.QtWidgets import QApplication
    from src.core.model_editing import plan_models
    from src.ui.model_editor import ModelEditorDialog
    app = QApplication.instance() or QApplication([])
    rebuild_from_export(session, library, model_id, tmp_path / 'm.glb')
    rebuilt = session.build_rom()
    with pytest.raises(ValueError, match='vertex groups'):  # The mesh alone would leave clips that do not fit it.
        plan_models(session, {(MODELS, model_id): session.original_asset(MODELS, model_id)})
    dialog = ModelEditorDialog(session, model_id)
    dialog.original.click()
    assert not dialog.drafts and 'restored' in dialog.message.text()
    assert session.build_rom() == rom.data and not session.clip_list_changed(model_id)
    save_and_load(session, rom, tmp_path)
    session.undo()
    assert session.build_rom() == rebuilt
    session.redo()
    assert session.build_rom() == rom.data
    dialog.close()
    app.processEvents()


def test_removing_a_rebuilt_copy_can_be_undone(session: EditSession, library: ObjectLibrary, tmp_path: Path) -> None:
    index = session.add_object_model(MULTI)
    assert not session.clip_list_changed(index) and not session.restore_object_model(index)
    copied = session.build_rom()
    model = library.model(MULTI)
    clips = [(f'clip_{i}', ac.clip_positions(clip_data(library, MULTI, i), model)) for i in range(library.clip_count(MULTI))]
    scene = aio.read_gltf(aio.write_gltf(tmp_path / 'm.glb', model, clips))
    compiled, data = compile_animated(session.rom, MULTI, scene.obj_text(), [
        ClipSamples(a.name, scene.sample(i, aio.sample_times(a, None))) for i, a in enumerate(scene.animations)], nearest_references=True)
    session.rebuild_animated_model(index, compiled.raw, data)
    rebuilt = session.build_rom()
    session.remove_last_object_model()
    session.undo()
    assert session.build_rom() == rebuilt
    session.redo()
    session.undo()
    assert session.restore_object_model(index) and session.build_rom() == copied


def test_blender_frame_keys_keep_exported_timing_and_heads(session: EditSession, library: ObjectLibrary, tmp_path: Path) -> None:
    """Blender saves a key per frame (24 a second); imports go back to the exported keyframes and head motion."""
    from PySide6.QtWidgets import QApplication
    from src.ui.clip_import_dialog import ClipImportDialog
    app = QApplication.instance() or QApplication([])
    for model_id in (226, 302):
        model = library.model(model_id)
        stock = [clip_data(library, model_id, i) for i in range(library.clip_count(model_id))]
        path = aio.write_gltf(tmp_path / f'{model_id}.glb', model, [
            (f'clip_{i}', ac.clip_positions(raw, model)) for i, raw in enumerate(stock)])
        original = aio.read_gltf
        def baked(source: Path) -> aio.GltfScene:
            scene = original(source)
            scene.animations = tuple(aio.GltfAnimation(a.name, a.start, a.end, tuple(
                np.linspace(a.start, a.end, round((a.end - a.start) * 24) + 1))) for a in scene.animations)
            return scene
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(aio, 'read_gltf', baked)
            add = ClipImportDialog(model, model_id, stock, [path])
            rebuild = ClipImportDialog(model, model_id, stock, [path], rebuild=True)
        assert add.clip is not None and ac.frame_count(add.clip) == ac.frame_count(stock[0])
        add.mode.setCurrentIndex(add.mode.findData('file'))
        assert add.clip is not None and ac.frame_count(add.clip) == 8 * (ac.frame_count(stock[0]) - 1) + 1
        samples = [rebuild.rebuild_samples(i) for i in rebuild.chosen_animations()]
        assert [len(s.samples) for s in samples] == [ac.frame_count(raw) for raw in stock]
        for sample, raw in zip(samples, stock):
            assert sample.headers is not None and np.array_equal(sample.headers, ac.clip_headers(raw, model))
        if model_id == 302:
            _, data = compile_animated(session.rom, model_id, rebuild.scene.obj_text(), samples, nearest_references=True)
            assert [ac.frame_count(d) for d in data] == [ac.frame_count(raw) for raw in stock]
    app.processEvents()


def test_a_project_that_would_not_reopen_is_not_saved(session: EditSession, library: ObjectLibrary, tmp_path: Path) -> None:
    path = tmp_path / 'course.dkrproj'
    session.duplicate_clip(MULTI, 0)
    session.save_project(path)
    good = path.read_bytes()
    session._clip_layouts[MULTI] = (b'broken',)  # Stands in for any state the loader refuses.
    session._clip_table_cache = None
    with pytest.raises(EditError, match='would not open again'):
        session.save_project(path)
    assert path.read_bytes() == good and session.dirty and [p.name for p in tmp_path.iterdir()] == [path.name]


def test_clip_list_report_text(session: EditSession) -> None:
    session.duplicate_clip(MULTI, 0)
    text = session.export_report().to_text()
    assert 'Clips: 5 → 6' in text and 'â' not in text
