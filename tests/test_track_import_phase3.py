"""Phase 3 track-import fixes: UV wrapping, topology, cell retry, budgets,
track controllers, texture reuse and compiler-version project loading."""
from __future__ import annotations

import json
from pathlib import Path
import struct

import numpy as np
import pytest

from src.core.editing import EditError, EditSession
from src.core.exporter import export_obj
from src.core.level_model import LevelModel
from src.core.rom import AssetType, RomImage
from src.core.textures import load_model_textures
from src.core.track_artwork import (MaterialImage, exported_texture, read_obj_materials, read_png,
    default_options, shows_texture, stage_artwork)
from src.core.track_controllers import (ANIMATOR, KEEP, REMOVE, RETARGET, TEXSCROLL, Choice, controller_edits,
    default_choice, options, retarget_entry, segment_at)
from src.core.track_import import (COMPILER_VERSION, ImportOptions, compile_obj, default_materials,
    matched_materials, parse_obj, read_obj, texture_name, wrap_uvs)
from src.core.materials import material_base_name
from src.core.track_rebuild import runtime_track
from src.core.track_segments import (DRAW_COMMANDS_PER_BATCH, FRAME_COMMANDS, MAX_CELL_FACES, MAX_QUERY_FACES,
    STOCK_MAX_TRACK_HEAP, STOCK_MAX_VISIBLE_BATCHES, _check_query_windows, compile_segmented_obj, drawn_batches,
    import_project_version, track_budget_issues)

QUAD = '''v -5500 150 -11000
v -5500 150 -10000
v -4500 150 -10000
v -4500 150 -11000
vt 0 0
vt 0 1
vt 1 1
vt 1 0
usemtl slot_0
f 1/1 2/2 3/3 4/4
'''


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture(scope='module')
def source(rom: RomImage) -> EditSession:
    return EditSession(rom)


def single(session: EditSession, text: str, index: int = 5):
    mesh = parse_obj(text)
    return compile_obj(mesh, session.track_base(index), session.material_references,
                       default_materials(mesh, session.track_model(index)), ImportOptions(scale=1.0))


def segmented(session: EditSession, text: str, index: int = 5, **kwargs):
    mesh = parse_obj(text, max_faces=6000)
    return compile_segmented_obj(mesh, session.track_base(index), session.material_references,
                                 default_materials(mesh, session.track_model(index)), ImportOptions(scale=1.0), **kwargs)


# --- M8: wrapping UVs ------------------------------------------------------

def test_wrap_uvs_keeps_fitting_triangles_and_removes_whole_repeats() -> None:
    fitting = [(0, 0), (32, 0), (32, 32)]
    assert wrap_uvs(fitting, 32, 32, False, False) == [0, 0, 1024, 0, 1024, 1024]
    # Texel 3200 (u=100 repeats) is beyond s10.5; whole repeats are removed.
    tiled = [(3200, 0), (3232, 0), (3232, 32)]
    values = wrap_uvs(tiled, 32, 32, False, False)
    assert values[::2] == [0, 1024, 1024] and values[1::2] == [0, 0, 1024]
    # Spans stay intact and shifts are whole periods.
    assert {(a-b) % 1024 for a, b in zip(values[::2], [102400, 103424, 103424])} == {0}
    # Clamped axes and too-wide spans are left for the caller to refuse.
    assert wrap_uvs(tiled, 32, 32, True, False)[::2] == [102400, 103424, 103424]
    wide = [(0, 0), (2100, 0), (0, 1)]
    assert wrap_uvs(wide, 32, 32, False, False)[::2] == [0, 67200, 0]
    # A wide span is centred on zero when starting at zero would overflow.
    centred = wrap_uvs([(-1500, 0), (500, 0), (0, 1)], 32, 32, False, False)[::2]
    assert min(centred) >= -32768 and max(centred) <= 32767 and max(centred)-min(centred) == 64000


def test_tiled_uvs_compile_and_wrap(source: EditSession) -> None:
    header = source.material_references[source.track_model(5).textures[0].texture_id].header
    assert not header.clamp_u and not header.clamp_v
    text = QUAD.replace('vt 0 0', 'vt 100 100').replace('vt 0 1', 'vt 100 101')
    text = text.replace('vt 1 1', 'vt 101 101').replace('vt 1 0', 'vt 101 100')
    model = LevelModel.from_bytes(single(source, text).raw)
    uvs = model.segments[0].uvs
    assert uvs.min() >= -32768 and uvs.max() <= 32767
    # Same image: every stored UV differs from the authored one by whole repeats.
    assert (uvs[..., 0] % (header.width*32) == 0).all()


def test_uvs_that_fit_are_byte_identical_to_compiler_v1(source: EditSession) -> None:
    # Fitting UVs are never shifted, so baselines from before wrapping stay canonical.
    result = single(source, QUAD.replace('vt 1 0', 'vt 3 0'))
    assert import_project_version(source.track_base(5), result.raw, source.material_references,
                                  source.minimap_references) == 9


# --- L12/L15: dropped faces, slivers, topology notes ------------------------

def test_dropped_faces_are_reported(source: EditSession) -> None:
    text = QUAD + 'v -5000 150 -10500\nv -5000.4 150 -10500\nv -5000 150 -10500.4\nf 5 6 7\n'
    result = segmented(source, text)
    assert result.faces == 2
    assert any('zero-area' in note for note in result.notes)
    assert 'zero-area' in result.to_text()


def test_two_sided_wall_and_nonmanifold_fan_import(source: EditSession) -> None:
    # A two-sided wall (each triangle repeated with opposite winding) on a road edge, plus a third face on that edge.
    text = ('usemtl slot_0\nv 0 0 0\nv 0 0 1000\nv 1000 0 1000\nv 1000 0 0\nv 0 500 0\nv 0 500 1000\nv -1000 0 500\n'
            'f 1 2 3 4\nf 1 5 6\nf 1 6 2\nf 6 5 1\nf 2 6 1\nf 2 1 7\n')
    result = segmented(source, text)
    model = LevelModel.from_bytes(result.raw)
    assert import_project_version(source.track_base(5), result.raw, source.material_references,
                                  source.minimap_references) == 10
    runtime = runtime_track(model)
    assert all(np.isfinite(s.planes).all() for s in runtime.segments)
    assert any('repeat another face' in note for note in result.notes)
    assert any('more than two faces' in note for note in result.notes)


# --- L11 and the collision-query window -------------------------------------

def test_query_window_rule() -> None:
    assert MAX_CELL_FACES == MAX_QUERY_FACES == 495
    _check_query_windows({(0, 0): 495})
    _check_query_windows({(0, 0): 200, (2, 0): 200, (0, 2): 200, (2, 2): 200})
    with pytest.raises(ValueError, match='collision query'):
        _check_query_windows({(0, 0): 200, (1, 1): 200, (5, 5): 1, (0, 1): 96})


def test_automatic_cell_size_retries_after_bounds_overflow(source: EditSession) -> None:
    text = 'usemtl slot_0\nv 29640 0 0\nv 29640 0 1000\nv 32700 0 1000\nv 32700 0 0\nf 1 2 3 4\n'
    result = segmented(source, text)
    assert result.cell_size < 4096
    with pytest.raises(ValueError, match='signed16'):
        segmented(source, text, cell_size=4096)


# --- M6: draw-command and heap budgets -------------------------------------

def test_stock_budget_constants_match_the_rom(rom: RomImage) -> None:
    busiest = largest = 0
    for i in range(rom.count(AssetType.LEVEL_MODELS)):
        raw = rom.read_asset(AssetType.LEVEL_MODELS, i, decompress=True)
        if not raw:
            continue
        model = LevelModel.from_bytes(raw)
        drawn = [sum(1 for b in s.batches if not b.flags & 0x100) for s in model.segments]
        pvs, segments = struct.unpack_from('>I', raw, 0x10)[0], struct.unpack_from('>I', raw, 4)[0]
        for s in model.segments:
            row = pvs+struct.unpack_from('>h', raw, segments+s.index*0x44+0x28)[0]
            busiest = max(busiest, sum(drawn[j] for j in range(len(drawn)) if raw[row+j//8] >> (j % 8) & 1))
        largest = max(largest, runtime_track(model).byte_size)
    assert (busiest, largest) == (STOCK_MAX_VISIBLE_BATCHES, STOCK_MAX_TRACK_HEAP)
    assert FRAME_COMMANDS[0] == 4500 and DRAW_COMMANDS_PER_BATCH*STOCK_MAX_VISIBLE_BATCHES < FRAME_COMMANDS[0]


def test_budget_errors_and_warnings(source: EditSession) -> None:
    model = source.track_model(5)
    assert track_budget_issues(model, 1000) == ((), ())
    assert 'main memory' in track_budget_issues(model, STOCK_MAX_TRACK_HEAP+1)[1][0]
    class Many:
        def __init__(self, count: int) -> None:
            batch = type('B', (), {'flags': 0})()
            self.segments = [type('S', (), {'batches': [batch]*count})()]
    errors, warnings = track_budget_issues(Many(STOCK_MAX_VISIBLE_BATCHES+1), 0)  # type: ignore[arg-type]
    assert not errors and 'busiest' in warnings[0]
    errors, _ = track_budget_issues(Many(FRAME_COMMANDS[0]//DRAW_COMMANDS_PER_BATCH+1), 0)  # type: ignore[arg-type]
    assert 'frame budget' in errors[0]
    # Hidden collision helpers are never drawn.
    assert drawn_batches(Many(3)) == 3  # type: ignore[arg-type]


def test_preview_and_export_report_budget_warnings(rom: RomImage) -> None:
    s = EditSession(rom)
    big = segmented(s, '\n'.join(['usemtl slot_0', *(f'v {x*1000} 0 {z*1000}' for x in range(2) for z in range(2)), 'f 1 2 4 3']))
    report = s.preview_track_import(5, big.raw)
    assert report.can_export and not any(w.startswith('Track model 5:') for w in report.warnings)
    s.import_track(5, big.raw)
    budget = s.track_budget(5, big.raw)
    assert budget == track_budget_issues(LevelModel.from_bytes(big.raw), big.runtime_bytes)


# --- M5: track controllers ---------------------------------------------------

def test_segment_lookup_and_stock_animators_follow_their_texture(source: EditSession) -> None:
    model = source.track_model(11)
    controllers = source.track_controllers(11)
    animators = [c for c in controllers if c.kind == ANIMATOR]
    assert len(animators) == 3
    for item in animators:
        segment = segment_at(model, item.position)
        assert segment >= 0
        # Re-importing the same layout keeps or retargets onto the same texture.
        choice = default_choice(item, model, {item.texture_id})
        assert choice.action in (KEEP, RETARGET)
        batch = item.value if choice.action == KEEP else choice.value
        slot = model.segments[segment].batches[batch].texture_index
        assert model.textures[slot].texture_id == item.texture_id
        assert default_choice(item, model, set()).action == REMOVE
    assert segment_at(model, (40000, 0, 40000)) == -1


def test_stock_texture_scroll_defaults(source: EditSession) -> None:
    model = source.track_model(8)
    item = next(c for c in source.track_controllers(8) if c.kind == TEXSCROLL)
    assert default_choice(item, model, {item.texture_id}).action == KEEP
    labels = [text for text, _ in options(item, model)]
    assert labels[0] == 'Remove the object' and labels[1].startswith('Keep')


def test_retarget_entry_bytes() -> None:
    raw = bytes(range(12))
    assert retarget_entry(raw, ANIMATOR, 5)[8] == 5 and retarget_entry(raw, ANIMATOR, 5)[9:] == raw[9:]
    assert retarget_entry(raw, TEXSCROLL, 200)[8:10] == b'\x00\xc8'
    for kind, value in ((ANIMATOR, 128), (TEXSCROLL, -1), (TEXSCROLL, 255), (3, 0)):
        with pytest.raises(ValueError):
            retarget_entry(raw, kind, value)


def test_import_with_controller_changes_is_one_undo_step(rom: RomImage) -> None:
    s = EditSession(rom)
    quad = segmented(s, QUAD, index=8)
    imported = LevelModel.from_bytes(quad.raw)
    items = s.track_controllers(8)
    assert items
    choices = [(item, default_choice(item, imported, set())) for item in items]
    entries, remove = controller_edits(choices, lambda key: s.object(key).raw_data or b'')
    count = len(s.current_map(8).objects)
    assert s.import_track(8, quad.raw, entries=entries, remove=remove)
    assert s.last_maps_changed and len(s.current_map(8).objects) == count-len(remove)
    assert not s.track_controllers(8)
    s.undo()
    assert s.last_maps_changed and not s.imported_track(8) and not s.can_undo and not s.dirty
    assert len(s.current_map(8).objects) == count
    s.redo()
    assert s.imported_track(8) and len(s.current_map(8).objects) == count-len(remove)
    # A failing controller change rolls the import back and leaves no history.
    s.undo()
    with pytest.raises(ValueError):
        s.import_track(8, quad.raw, remove=((8, 99999),))
    assert not s.imported_track(8) and not s.can_undo and not s.can_redo


def test_retargeted_scroll_is_written_and_undone(rom: RomImage) -> None:
    s = EditSession(rom)
    quad = segmented(s, QUAD.replace('slot_0', 'slot_7'), index=8)
    item = next(c for c in s.track_controllers(8) if c.kind == TEXSCROLL)
    entries, remove = controller_edits([(item, Choice(RETARGET, 0))], lambda key: s.object(key).raw_data or b'')
    s.import_track(8, quad.raw, entries=entries, remove=remove)
    assert struct.unpack_from('>h', s.object(item.key).raw_data, 8)[0] == 0
    s.undo()
    assert struct.unpack_from('>h', s.object(item.key).raw_data, 8)[0] == item.value


# --- M7: material matching and texture reuse ---------------------------------

def test_exported_names_match_slots_and_textures(source: EditSession) -> None:
    model = source.track_model(5)
    texture = model.textures[3].texture_id
    assert texture_name(f'texture_{texture}_frame_0') == (texture, 0) and texture_name('texture_1') is None
    mesh = parse_obj(QUAD.replace('slot_0', f'texture_{texture}_frame_0') + 'usemtl my paint\nf 1 2 3\n')
    assert matched_materials(mesh, model) == {f'texture_{texture}_frame_0': 3}
    assert default_materials(mesh, model)['my paint'] == 0


def test_unchanged_exported_png_reuses_the_rom_texture(source: EditSession, tmp_path: Path) -> None:
    model = source.track_model(5)
    result = export_obj(model, tmp_path/'track.obj', textures=load_model_textures(source.rom, model))
    materials, _ = read_obj_materials(result.path)
    name, material = next((n, m) for n, m in materials.items() if exported_texture(m))
    texture_id, frame = exported_texture(material)
    texture = source.image_texture(AssetType.TEXTURES_3D, texture_id)
    pixels = read_png(material.image)
    assert shows_texture(material, pixels, texture, frame)
    edited = pixels.copy(); edited[0, 0, 0] ^= 0xff
    assert not shows_texture(material, edited, texture, frame)
    # Reusing stages no new asset and assigns the existing texture.
    image = MaterialImage(material, pixels, default_options(pixels, material), 0, texture_id=texture_id)
    appearance, slots, additions, _ = stage_artwork(source.track_base(5), source.material_references,
                                                    {}, {name: image}, {})
    assert not additions
    assert LevelModel.from_bytes(appearance).textures[slots[name]].texture_id == texture_id


# --- L16: compiler versions in projects --------------------------------------

def test_projects_record_compiler_and_accept_older_layouts(rom: RomImage, tmp_path: Path) -> None:
    s = EditSession(rom)
    result = single(s, QUAD)
    s.import_track(5, result.raw)
    path = tmp_path/'p.dkrproj'
    s.save_project(path, 5)
    doc = json.loads(path.read_text())
    assert doc['track_imports'][0]['compiler'] == COMPILER_VERSION
    # A baseline today's compiler would lay out differently (a padding byte).
    row = doc['track_imports'][0]
    baseline = bytearray.fromhex(row['baseline']); baseline[0x4d] = 1
    row['baseline'] = row['current'] = baseline.hex()
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        EditSession.load_project(path)
    row.pop('compiler')  # Older projects: compiler version 1.
    path.write_text(json.dumps(doc))
    loaded = EditSession.load_project(path)
    assert loaded.track_base(5) == bytes(baseline) and loaded.baseline_compiler(bytes(baseline)) == 1
    loaded.save_project(path, 5)
    assert json.loads(path.read_text())['track_imports'][0]['compiler'] == 1
    # Older layouts still get every game-facing check.
    baseline[0x26] ^= 1
    row['baseline'] = row['current'] = baseline.hex()
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        EditSession.load_project(path)


def test_version9_projects_keep_single_segment_imports(rom: RomImage, tmp_path: Path) -> None:
    s = EditSession(rom)
    large = segmented(s, 'usemtl slot_0\nv -9000 0 0\nv -9000 0 1000\nv 9000 0 1000\nv 9000 0 0\nf 1 2 3 4\n')
    assert large.segment_count > 1
    s.import_track(5, large.raw)
    doc = s.project_document(5)
    assert doc['version'] == 10
    doc['version'] = 9
    doc['track_imports'][0].pop('compiler')
    path = tmp_path/'v9.dkrproj'; path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match='single-segment'):
        EditSession.load_project(path)


# --- L15: stock tracks export and re-import ----------------------------------

@pytest.mark.parametrize('index', [2, 5, 17])
def test_stock_tracks_export_and_reimport(source: EditSession, tmp_path: Path, index: int) -> None:
    model = source.track_model(index)
    result = export_obj(model, tmp_path/f'm{index}.obj', textures=load_model_textures(source.rom, model))
    mesh = read_obj(result.path, max_faces=6000)
    compiled = compile_segmented_obj(mesh, source.track_base(index), source.material_references,
                                     default_materials(mesh, model))
    assert import_project_version(source.track_base(index), compiled.raw, source.material_references,
                                  source.minimap_references) == 10
    # Every stock texture name maps back to its own slot.
    assert set(matched_materials(mesh, model)) >= {m for m in mesh.materials if texture_name(m)}


# --- Import dialog: reuse and controllers ------------------------------------

def test_import_dialog_reuses_exported_textures_and_lists_controllers(rom: RomImage, tmp_path: Path) -> None:
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from src.ui.track_import_dialog import TrackImportDialog
    app = QApplication.instance() or QApplication([])
    s = EditSession(rom)
    model = s.track_model(8)
    exported = export_obj(model, tmp_path/'m8.obj', textures=load_model_textures(rom, model))
    dialog = TrackImportDialog(s, 8)
    try:
        assert dialog.controller_tree.topLevelItemCount() == len(s.track_controllers(8)) > 0
        dialog.load_path(exported.path)
        # Every unchanged exported texture keeps its own slot; nothing new is built.
        for name, combo in dialog.slots.items():
            named = texture_name(name)
            if named is not None:
                assert combo.currentData() >= 0
                assert model.textures[combo.currentData()].texture_id == named[0]
        dialog.build_preview()
        assert dialog.worker is not None
        dialog.worker.wait()
        for _ in range(50):
            app.processEvents()
            if dialog.compiled is not None:
                break
        assert dialog.compiled is not None, dialog.message.text()
        # Only the exporter's 'untextured' colour material becomes a new (white) texture.
        assert [material_base_name(n) for n, c in dialog.slots.items() if c.currentData() == -1] == ['untextured']
        assert len(dialog.additions) == 1
        assert len(dialog._controller_combos) == len(s.track_controllers(8))
        assert 'Track controllers' in dialog.report.toPlainText()
        # The stock scroll still finds its texture on the re-imported layout.
        assert all(combo.currentData().action != REMOVE for _, combo in dialog._controller_combos)
        dialog._apply()
        assert s.imported_track(8) and s.undo_label.startswith('Import custom track')
    finally:
        dialog.deleteLater()


# --- Dense cells: collision queries checked through the game's segment grids ---

def test_stock_tracks_meet_the_dense_query_envelope(rom: RomImage) -> None:
    from src.core.track_segments import MAX_QUERY_ENTRIES, QUERY_SPAN, model_query_capacity
    worst = {}
    for i in range(rom.count(AssetType.LEVEL_MODELS)):
        raw = rom.read_asset(AssetType.LEVEL_MODELS, i, decompress=True)
        if raw:
            worst[i] = model_query_capacity(LevelModel.from_bytes(raw), QUERY_SPAN)
    assert QUERY_SPAN == 456
    assert max(entries for entries, _ in worst.values()) == worst[37][0] == 473 <= MAX_QUERY_ENTRIES
    assert max(segments for _, segments in worst.values()) <= 10
    # Wider queries overflow some stock tracks: the envelope is the game's own.
    assert model_query_capacity(LevelModel.from_bytes(rom.read_asset(AssetType.LEVEL_MODELS, 39, decompress=True)), 600)[0] > 500


def test_query_capacity_bounds_the_source_query(source: EditSession, tmp_path: Path) -> None:
    from src.core.track_segments import QUERY_SPAN, collision_query, model_query_capacity
    model = source.track_model(37)
    exported = export_obj(model, tmp_path/'m37.obj', textures=load_model_textures(source.rom, model))
    mesh = read_obj(exported.path, max_faces=6000)
    result = compile_segmented_obj(mesh, source.track_base(37), source.material_references, default_materials(mesh, model))
    assert result.query_span == QUERY_SPAN and any('8×8 segment grids' in note for note in result.notes)
    assert max(_owned_counts_for(result.raw)) > 495
    assert import_project_version(source.track_base(37), result.raw, source.material_references,
                                  source.minimap_references) == 10
    imported = LevelModel.from_bytes(result.raw)
    entries, segments = model_query_capacity(imported)
    assert entries <= 499 and segments <= 4
    runtime = runtime_track(imported)
    rng = np.random.default_rng(3)
    lo = np.array([min(s.bounds.minimum[a] for s in imported.segments) for a in (0, 2)])
    hi = np.array([max(s.bounds.maximum[a] for s in imported.segments) for a in (0, 2)])
    seen = 0
    for _ in range(400):
        corner = rng.uniform(lo-300, hi+300)
        span = rng.integers(0, QUERY_SPAN+1, 2)
        a = np.array([[corner[0], 0, corner[1]]])
        b = a+np.array([[span[0], 0, span[1]]])
        query = collision_query(imported, a, b, runtime=runtime)
        assert query.required_entries <= entries and query.complete
        seen = max(seen, query.required_entries)
    assert seen > 100


def _owned_counts_for(raw: bytes) -> tuple[int, ...]:
    from src.core.track_segments import _owned_counts
    return _owned_counts(LevelModel.from_bytes(raw))


def test_dense_layout_is_refused_when_queries_overflow(source: EditSession, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.core.track_segments as segments
    # A dense road: 1,250 faces in a small area cannot be split finely enough.
    rows = ['usemtl slot_0']
    for z in range(26):
        for x in range(26):
            rows.append(f'v {x*20} 0 {z*20}')
    for z in range(25):
        for x in range(25):
            a = z*26+x+1
            rows.extend((f'f {a} {a+26} {a+27}', f'f {a} {a+27} {a+1}'))
    with pytest.raises(ValueError, match='collision query'):
        segmented(source, '\n'.join(rows))
    # Validation re-checks dense layouts from their stored geometry.
    model = source.track_model(37)
    dense = compile_segmented_obj(*_stock_mesh(source, 37))
    segments.validate_segmented_runtime(LevelModel.from_bytes(dense.raw))
    monkeypatch.setattr(segments, 'MAX_QUERY_ENTRIES', 100)
    with pytest.raises(ValueError, match='collision query'):
        segments.validate_segmented_runtime(LevelModel.from_bytes(dense.raw))
    assert model.raw_data == source.track_model(37).raw_data


def _stock_mesh(session: EditSession, index: int, flags: bool = True):
    """A stock track's OBJ export; flags=False strips the _flags_ material suffixes
    (as an OBJ from another tool, or one exported before batch flags were carried)."""
    import tempfile
    from dataclasses import replace
    model = session.track_model(index)
    folder = Path(tempfile.mkdtemp())
    exported = export_obj(model, folder/f'm{index}.obj', textures=load_model_textures(session.rom, model))
    mesh = read_obj(exported.path, max_faces=6000)
    if not flags:
        mesh = replace(mesh, faces=tuple(replace(f, material=material_base_name(f.material)) for f in mesh.faces))
    return mesh, session.track_base(index), session.material_references, default_materials(mesh, model)


def test_dense_layouts_survive_projects_and_geometry_edits(rom: RomImage, tmp_path: Path) -> None:
    s = EditSession(rom)
    result = compile_segmented_obj(*_stock_mesh(s, 7, flags=False))
    assert result.query_span and result.faces <= 6000
    s.import_track(7, result.raw)
    # Vertices on a collision seam are refused by design; move the first free one.
    model = LevelModel.from_bytes(result.raw)
    for key in ((segment.index, vertex) for segment in model.segments for vertex in range(segment.vertex_count)):
        try:
            s.edit_track_geometry(7, (key,), (0, 4, 0))
            break
        except EditError:
            continue
    else:
        pytest.fail('No movable vertex')
    path = tmp_path/'dense.dkrproj'
    s.save_project(path, 7)
    loaded = EditSession.load_project(path)
    assert loaded.track_model(7).raw_data == s.track_model(7).raw_data and loaded.track_base(7) == result.raw


def test_cell_rule_meshes_compile_as_before(source: EditSession) -> None:
    # Meshes that fit the cell-count rule never use dense cells.
    result = segmented(source, QUAD)
    assert result.query_span == 0 and 'Within that envelope: ≤4 segments' in result.to_text()


def test_dense_layouts_may_exceed_6000_triangles_within_track_memory(source: EditSession) -> None:
    from src.core.geometry import TRACK_HEAP
    from src.core.track_segments import CELL_RULE_OUTPUT_FACES, MAX_OUTPUT_FACES
    assert CELL_RULE_OUTPUT_FACES == 6000 < MAX_OUTPUT_FACES
    result = compile_segmented_obj(*_stock_mesh(source, 1, flags=False))
    assert result.query_span and result.faces > CELL_RULE_OUTPUT_FACES and result.runtime_bytes <= TRACK_HEAP
    assert import_project_version(source.track_base(1), result.raw, source.material_references,
                                  source.minimap_references) == 10
    # Track memory, not the triangle bound, refuses heavier layouts; Automatic moves on.
    with pytest.raises(ValueError, match='535,040'):
        compile_segmented_obj(*_stock_mesh(source, 1, flags=False), cell_size=2048)


def test_animators_get_distinct_batches_after_a_dense_reimport(source: EditSession) -> None:
    from src.core.track_controllers import default_choices
    result = compile_segmented_obj(*_stock_mesh(source, 11))
    imported = LevelModel.from_bytes(result.raw)
    items = source.track_controllers(11)
    choices = default_choices(items, imported, {item.texture_id for item in items})
    targets = [(segment_at(imported, item.position), item.value if c.action == KEEP else c.value)
               for item, c in zip(items, choices) if c.action != REMOVE]
    # Three old water batches now fit in two: one batch each, never shared.
    assert len(targets) == len(set(targets)) == 2
    removed = [c for c in choices if c.action == REMOVE]
    assert len(removed) == 1 and 'twice as fast' in removed[0].reason
    for segment, batch in targets:
        slot = imported.segments[segment].batches[batch].texture_index
        assert imported.textures[slot].texture_id == items[0].texture_id
    # An unchanged layout keeps every animator on its own batch.
    assert {c.action for c in default_choices(items, source.track_model(11), {items[0].texture_id})} == {KEEP}
