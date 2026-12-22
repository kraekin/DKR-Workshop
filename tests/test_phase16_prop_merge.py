"""Phase 16: props merged into tracks, and solid object types."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import numpy as np
import pytest

from src.core import object_types, prop_merge
from src.core.editing import EditError, EditSession
from src.core.global_objects import edit_definition
from src.core.level_model import LevelModel
from src.core.object_structure import ObjectTemplate
from src.core.objects import ObjectMap
from src.core.project_io import load_project
from src.core.rom import LUT_END, LUT_START, AssetType, RomImage, parse_asset_lut
from src.core.track_controllers import ANIMATOR, animator_batch

MAPS, TRACKS = AssetType.LEVEL_OBJECT_MAPS, AssetType.LEVEL_MODELS
BOULDER_ID, SIGNS, BOULDER = 79, 64, 72
ANCIENT_LAKE = 5


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def reload(raw: bytes) -> RomImage:
    return RomImage(raw, 'z64', parse_asset_lut(raw, LUT_START, LUT_END))


def course(session: EditSession, level: int = ANCIENT_LAKE) -> tuple[int, int, tuple[int, int, int]]:
    """Object map, track model and a checkpoint position of a level."""
    header = session.level_header(level)
    map_id = next(m for m in (header.object_map_id, header.secondary_object_map_id)
                  if any(o.definition.behavior_id == 13 for o in session.current_map(m).objects))
    points = [o.position for o in session.current_map(map_id).objects if o.definition.behavior_id == 13]
    return map_id, header.geometry_id, points[len(points) // 2]


def place(session: EditSession, offset: int = 0) -> tuple[tuple[int, int], int]:
    """A boulder on the course, not merged yet; returns its key and the track model."""
    map_id, track, (x, y, z) = course(session)
    return session.add_object(map_id, ObjectTemplate(BOULDER_ID), (x + offset, y, z)), track


def corners(model: LevelModel, segment: int) -> np.ndarray:
    s = model.segments[segment]
    return s.vertices[s.indices]


def test_merged_prop_becomes_track_triangles(rom: RomImage, session: EditSession) -> None:
    key, track = place(session)
    plain = reload(session.build_rom())
    assert session.set_merged((key,), True) and session.is_merged(key)
    out = reload(session.build_rom())
    before = LevelModel.from_bytes(rom.read_asset(TRACKS, track, decompress=True))
    after = LevelModel.from_bytes(out.read_asset(TRACKS, track, decompress=True))
    merged = session.merge_plan().tracks[track]
    assert after.triangle_count - before.triangle_count == merged.faces[key] > 0
    for old, new in zip(before.segments, after.segments):
        if old.index in merged.segments[key]:
            continue
        assert np.array_equal(old.vertices, new.vertices) and old.batches == new.batches
        assert np.array_equal(old.bounds.minimum, new.bounds.minimum) and np.array_equal(old.bounds.maximum, new.bounds.maximum)
    # The object itself is gone from the map; the others are byte-identical.
    objects = [o.raw_data for o in ObjectMap.from_bytes(plain.read_asset(MAPS, key[0], decompress=True), session.database, map_id=key[0]).objects]
    left = [o.raw_data for o in ObjectMap.from_bytes(out.read_asset(MAPS, key[0], decompress=True), session.database, map_id=key[0]).objects]
    objects.remove(session.object(key).raw_data)
    assert left == objects
    # Nothing outside the maps, tracks and their tables changes, and the program never does.
    changed = {int(s) for s in AssetType if rom.section(s) != out.section(s)}
    assert changed <= {20, 21, 26, 27}
    assert out.data[0x1000:LUT_START] == rom.data[0x1000:LUT_START]


def test_new_triangles_lie_on_the_prop_and_keep_its_area(session: EditSession) -> None:
    key, track = place(session)
    session.set_merged((key,), True)
    prop = session._merge_prop(session.object(key))
    mesh = prop.model.mesh.segments[0]
    placed = mesh.vertices @ prop.transform[:3, :3].T + prop.transform[:3, 3]
    area = lambda t: np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum() / 2
    before = session.track_model(track)
    after = LevelModel.from_bytes(session.merge_plan().tracks[track].raw)
    total = sum(area(corners(after, i).astype(float)) - area(corners(before, i).astype(float)) for i in session.merge_plan().tracks[track].segments[key])
    assert total == pytest.approx(area(placed[mesh.indices]), rel=.05)


def test_undo_redo_and_separate(rom: RomImage, session: EditSession) -> None:
    key, _ = place(session)
    plain = session.build_rom()
    session.set_merged((key,), True)
    merged = session.build_rom()
    assert merged != plain
    session.undo()
    assert not session.is_merged(key) and session.build_rom() == plain and session.last_key == key
    session.redo()
    assert session.is_merged(key) and session.build_rom() == merged
    assert session.set_merged((key,), False) and session.build_rom() == plain
    assert not session.set_merged((key,), False)
    while session.can_undo:
        session.undo()
    assert session.build_rom() == rom.data


def test_moving_starts_again_from_the_unmerged_track(session: EditSession) -> None:
    key, _ = place(session)
    session.set_merged((key,), True)
    first = session.build_rom()
    x, y, z = session.object(key).position
    session.set_position(key, (x + 40, y, z))
    assert session.build_rom() != first
    session.set_position(key, (x, y, z))
    assert session.build_rom() == first


def test_delete_and_duplicate_follow_the_mark(session: EditSession) -> None:
    key, track = place(session)
    session.set_merged((key,), True)
    copy, = session.duplicate_objects((key,), (200, 0, 0))
    assert session.is_merged(copy) and len(session.merge_plan().tracks[track].faces) == 2
    session.undo()
    assert session.merged_objects == (key,)
    session.delete_objects((key,))
    assert session.merged_objects == () and not session.merge_plan().tracks
    session.undo()
    assert session.merged_objects == (key,)


def test_project_round_trip_and_version_gate(rom: RomImage, session: EditSession, tmp_path: Path) -> None:
    key, _ = place(session)
    assert session.project_document()['version'] < 22
    session.set_merged((key,), True)
    document = session.project_document()
    assert document['version'] == 22 and document['track_merges'] == [{'map_id': key[0], 'entry_index': key[1]}]
    path = tmp_path / 'p.dkrproj'
    path.write_text(json.dumps(document))
    again = load_project(EditSession, path, base_rom=rom)
    assert again.merged_objects == (key,) and not again.dirty and again.build_rom() == session.build_rom()
    for change, message in ((dict(version=21), 'version 22'), (dict(track_merges=document['track_merges'] * 2), 'Duplicate'),
                            (dict(track_merges=[1]), 'Invalid'), (dict(track_merges=[{'map_id': key[0], 'entry_index': 99999}]), 'absent')):
        path.write_text(json.dumps({**document, **change}))
        with pytest.raises(EditError, match=message):
            load_project(EditSession, path, base_rom=rom)


def test_refuses_what_cannot_be_track(session: EditSession) -> None:
    map_id, _, _ = course(session)
    for obj in session.current_map(map_id).objects:
        problem = session.merge_problem(obj)
        if obj.definition.model_type == 1:
            assert 'flat picture' in problem
        if obj.definition.behavior_id == 13:
            assert problem
            with pytest.raises(EditError, match='can.t be merged'):
                session.set_merged((obj.key,), True)
    assert not session.merged_objects and not session.can_undo


def test_a_merge_that_breaks_a_limit_is_refused_or_blocks_export(session: EditSession, monkeypatch) -> None:
    key, _ = place(session)
    monkeypatch.setattr(prop_merge, 'MAX_STACKED', 0)
    with pytest.raises(EditError, match='above one another'):
        session.set_merged((key,), True)
    assert not session.is_merged(key)
    monkeypatch.undo()
    session._merge_cache = None
    session.set_merged((key,), True)
    monkeypatch.setattr(prop_merge, 'MAX_STACKED', 0)
    session._merge_cache = session._report_cache = None
    assert any('above one another' in e for e in session.export_report().errors)
    with pytest.raises(EditError):
        session.build_rom()


def test_animators_keep_their_surface(rom: RomImage) -> None:
    """A prop next to every animator of a course must not move it to another batch."""
    checked = 0
    for level in (10,):  # The only course with animators.
        session = EditSession(rom)
        header = session.level_header(level)
        for item in [c for c in session.track_controllers(header.geometry_id) if c.kind == ANIMATOR][:3]:
            key = session.add_object(item.key[0], ObjectTemplate(BOULDER_ID), item.position)
            try:
                session.set_merged((key,), True)
            except EditError:
                continue
            before, plan = session.track_model(header.geometry_id), session.merge_plan()
            after = LevelModel.from_bytes(plan.tracks[header.geometry_id].raw)
            raw = plan.maps[item.key[0]]
            entry = next(o for o in ObjectMap.from_bytes(raw, session.database, map_id=item.key[0]).objects
                         if o.definition.behavior_id == ANIMATOR and o.position == item.position)
            old = animator_batch(before, item.position, item.value)
            new = animator_batch(after, item.position, int.from_bytes(entry.raw_data[8:9], 'big', signed=True))
            if old is None:
                assert new is None
                continue
            faces = []
            for model, (segment, batch) in ((before, old), (after, new)):
                s = model.segments[segment]
                end = (*s.batches[1:], s.terminal_batch)[batch]
                faces.append(corners(model, segment)[s.batches[batch].faces_offset:end.faces_offset])
            assert np.array_equal(*faces)
            checked += 1
    assert checked


def test_untextured_faces_get_a_hidden_solid_copy(session: EditSession) -> None:
    key, track = place(session)
    prop = session._merge_prop(session.object(key))
    mesh = prop.model.mesh
    segment = replace(mesh.segments[0], batches=tuple(replace(b, texture_index=255) for b in mesh.segments[0].batches))
    bare = replace(prop, model=replace(prop.model, mesh=replace(mesh, segments=(segment,))))
    raw = session.export_track(track)
    plain = prop_merge.merge_props(raw, [prop], session.material_references)
    result = prop_merge.merge_props(raw, [bare], session.material_references)
    assert result.faces[key] == 2 * plain.faces[key]
    model = LevelModel.from_bytes(result.raw)
    flags = [b.flags & 0x300 for i in result.batch_map for b in model.segments[i].batches]
    assert 0x100 in flags and 0x200 in flags


def test_solid_type_takes_the_look_and_collides(rom: RomImage, session: EditSession, tmp_path: Path) -> None:
    for source, name in ((BOULDER, 'SolidRock'), (BOULDER, 'SolidRock2')):
        object_id = session.add_object_type(source, name, solid=True)
        definition = session.database.resolve(object_id)
        assert definition.behavior == 'BHV_DYNAMIC_LIGHT_OBJECT_2' and definition.name == name
        assert definition.model_ids == (session.database.definitions[source].model_ids[0],) * 5
        assert definition.scale == session.database.definitions[source].scale
        assert session.object_type_source(definition.header_id) == object_types.SOLID_HEADER
    map_id, _, position = course(session)
    key = session.add_object(map_id, ObjectTemplate(object_id), position)
    assert not session.merge_problem(session.object(key))
    path = tmp_path / 'p.dkrproj'
    path.write_text(json.dumps(session.project_document()))
    assert load_project(EditSession, path, base_rom=rom).build_rom() == session.build_rom()


def box(width: float, depth: float, height: float = 100) -> np.ndarray:
    x, z = width / 2, depth / 2
    points = np.array([(a, y, b) for y in (0, height) for a, b in ((-x, -z), (x, -z), (x, z), (-x, z))], float)
    return points[np.array([(0, 4, 5), (0, 5, 1), (1, 5, 6), (1, 6, 2), (2, 6, 7), (2, 7, 3), (3, 7, 4), (3, 4, 0), (4, 7, 6), (4, 6, 5)])]


def test_thin_parts_get_a_post_racers_cannot_straddle() -> None:
    post, = prop_merge.thin_posts(box(16, 12))
    assert np.allclose(post.max((0, 1)) - post.min((0, 1)), (40, 100, 40))
    normals = np.cross(post[:, 1] - post[:, 0], post[:, 2] - post[:, 0])
    assert (np.einsum('ij,ij->i', normals, post.mean(1) - np.array((0, 50, 0))) > 0).all()
    assert not prop_merge.thin_posts(box(8, 112)) and not prop_merge.thin_posts(box(60, 60))
    # Trim on a large body is left alone; a second pole beside it is not.
    knob, pole = box(10, 10) + np.array((52, 0, 0)), box(10, 10) + np.array((300, 0, 0))
    found, = prop_merge.thin_posts(np.concatenate((box(100, 100), knob, pole)))
    assert found[..., 0].min() == 280
    # Off the ground it is closed below, for planes.
    assert len(prop_merge.thin_posts(np.concatenate((box(100, 100), box(10, 10) + np.array((300, 90, 0)))))[0]) == 12


def test_merged_sign_gets_a_hidden_post(session: EditSession) -> None:
    map_id, track, position = course(session)
    key = session.add_object(map_id, ObjectTemplate(33), position)
    session.set_parameter(key, 'radius', 255)
    session.set_merged((key,), True)
    result = session.merge_plan().tracks[track]
    assert result.faces[key] >= 19 + 10  # The sign's own faces, and the post's.
    model = LevelModel.from_bytes(result.raw)
    added = [b for i, kept in result.batch_map.items() for n, b in enumerate(model.segments[i].batches) if n not in kept]
    assert {bool(b.flags & 0x100) for b in added} == {True, False} and not any(b.flags & 0x200 for b in added)


def test_thin_solid_types_are_refused_or_warned(session: EditSession) -> None:
    with pytest.raises(EditError, match='too thin'):
        session.add_object_type(SIGNS, 'SolidSign', solid=True)
    session.add_object_type(BOULDER, 'SolidRock', solid=True)
    assert not session.thin_solid_types()
    header = session.object_header_count - 1
    session.set_object_type(header, edit_definition(session.current_asset(AssetType.OBJECTS, header), 'scale', .05))
    assert session.thin_solid_types() == ('SolidRock',)
    assert any('too thin' in w for w in session.export_report().warnings)


def test_solid_type_needs_a_still_3d_model(session: EditSession) -> None:
    billboard = next(d.header_id for d in session.database.definitions if d.model_type == 1)
    animated = next(d.header_id for d in session.database.definitions if d.model_type == 0 and d.model_ids
                    and session.object_resources.signature(0, d.model_ids[0])[0])
    for source, message in ((billboard, 'no 3D model'), (animated, 'animated')):
        with pytest.raises(EditError, match=message):
            session.add_object_type(source, 'Nope', solid=True)
    assert not session.can_undo


def test_shared_track_warns(session: EditSession) -> None:
    """Dragon Forest and its trophy room use the same track model."""
    header = session.level_header(2)
    map_id = next(m for m in (header.object_map_id, header.secondary_object_map_id) if m >= 0)
    for segment in session.track_model(header.geometry_id).segments:
        middle = tuple(int(v) for v in (np.array(segment.bounds.minimum) + np.array(segment.bounds.maximum)) / 2)
        key = session.add_object(map_id, ObjectTemplate(BOULDER_ID), middle)
        session.set_parameter(key, 'radius', 10)
        try:
            session.set_merged((key,), True)
            break
        except EditError:
            session.undo()
    report = session.export_report()
    assert session.is_merged(key) and not report.errors
    assert any('is also used by' in w for w in report.warnings)


def test_merges_into_an_imported_track(rom: RomImage, session: EditSession) -> None:
    from src.core.track_import import ImportOptions, parse_obj
    from src.core.track_segments import compile_segmented_obj
    map_id, track, (x, y, z) = course(session)
    size = 900
    mesh = parse_obj(f'usemtl Road\nv {x-size} {y} {z-size}\nv {x-size} {y} {z+size}\nv {x+size} {y} {z+size}\n'
                     f'v {x+size} {y} {z-size}\nf 1 2 3\nf 1 3 4\n')
    compiled = compile_segmented_obj(mesh, session.original_asset(TRACKS, track), session.material_references,
                                     {'Road': 0}, ImportOptions(scale=1))
    session.import_track(track, compiled.raw)
    key = session.add_object(map_id, ObjectTemplate(BOULDER_ID), (x, y + 60, z))
    session.set_parameter(key, 'radius', 12)
    before = session.track_model(track).triangle_count
    session.set_merged((key,), True)
    out = reload(session.build_rom())
    after = LevelModel.from_bytes(out.read_asset(TRACKS, track, decompress=True))
    assert after.triangle_count - before == session.merge_plan().tracks[track].faces[key] > 0


def test_editor_controls(rom: RomImage) -> None:
    from PySide6.QtWidgets import QApplication
    from src.ui.object_inspector import ObjectInspector
    from src.ui.object_type_dialog import NewObjectTypeDialog
    app = QApplication.instance() or QApplication([])
    session = EditSession(rom)
    key, _ = place(session)
    session.set_merged((key,), True)
    inspector = ObjectInspector()
    inspector.level_settings.session = session
    inspector.set_editing_enabled(True)
    objects = session.current_map(key[0]).objects
    inspector.set_objects(objects)
    inspector.select_object(next(i for i, o in enumerate(objects) if o.key == key))
    assert inspector.merge.isEnabled() and inspector.merge.isChecked()
    inspector.select_object(next(i for i, o in enumerate(objects) if o.definition.behavior_id == 13))
    assert not inspector.merge.isEnabled() and not inspector.merge.isChecked() and "Can't" in inspector.merge.toolTip()
    dialog = NewObjectTypeDialog(session, BOULDER)
    assert not dialog.solid and 'Merge into track' in dialog.note.text()
    dialog.collision.setCurrentIndex(1)
    assert dialog.solid and 'model itself' in dialog.note.text()
    dialog.deleteLater()
    inspector.deleteLater()
    app.processEvents()


def test_compressed_data_leaves_the_inflater_room(rom: RomImage) -> None:
    """Track 52 with these bytes changed packs to a multiple of 16, where the inflater read past the end."""
    import random
    from src.core.geometry import verify_geometry_stream
    from src.core.rom_writer import compress_asset
    base, generator = rom.read_asset(TRACKS, 52, decompress=True), random.Random(73)
    for _ in range(14):
        raw = bytearray(base)
        for _ in range(generator.randrange(1, 6)):
            raw[generator.randrange(len(raw) // 2, len(raw))] ^= generator.randrange(1, 256)
    packed = compress_asset(bytes(raw))
    verify_geometry_stream(bytes(raw), packed)
    assert packed[-16:] == bytes(16)
