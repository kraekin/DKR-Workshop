"""Phase 11: segment visibility rows, the bake, budgets, projects and export."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from src.core import track_visibility as V
from src.core.editing import EditError, EditSession
from src.core.level_model import LevelModel
from src.core.materials import validate_material_edit
from src.core.compression import decompress_rare
from src.core.rom import LUT_END, LUT_START, AssetType, RomImage, parse_asset_lut
from src.core.track_import import ImportOptions, default_materials, parse_obj
from src.core.track_segments import compile_segmented_obj

MODELS = AssetType.LEVEL_MODELS


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def exported(session: EditSession, tmp_path: Path) -> RomImage:
    data = session.save_rom(tmp_path / "out.z64").read_bytes()
    return RomImage(data, "z64", parse_asset_lut(data, LUT_START, LUT_END))


def quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def scene(triangles, occludes, segments) -> V._Scene:
    tris = np.array(triangles, float)
    normal = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    return V._Scene(tris[:, 0], tris[:, 1], tris[:, 2], normal, np.zeros(len(tris), bool),
                    np.array(occludes, bool), np.array(segments))


WALL = quad((-500, -500, 100), (-500, 500, 100), (500, 500, 100), (500, -500, 100))
BEHIND = quad((-50, -50, 300), (-50, 50, 300), (50, 50, 300), (50, -50, 300))


def test_stock_rows_read_and_write_back_byte_identical(rom: RomImage, session: EditSession) -> None:
    checked = 0
    for index in range(rom.count(MODELS)):
        raw = session.original_asset(MODELS, index)
        layout = V.visibility_layout(raw)
        if layout is None:
            continue
        rows = V.read_visibility(raw)
        n = len(LevelModel.from_bytes(raw).segments)
        assert rows.shape == (n, n) and rows.diagonal().all()
        assert V.write_visibility(raw, rows) == raw
        checked += 1
    assert checked >= 40


def test_write_refuses_bad_rows(session: EditSession) -> None:
    raw = session.original_asset(MODELS, 5)
    rows = V.read_visibility(raw)
    off = rows.copy(); off[2, 2] = False
    with pytest.raises(ValueError, match="visible from inside itself"):
        V.write_visibility(raw, off)
    with pytest.raises(ValueError):
        V.write_visibility(raw, rows[:-1])


def test_rows_only_change_their_own_bytes(session: EditSession) -> None:
    raw = session.original_asset(MODELS, 5)
    rows = V.read_visibility(raw)
    rows[0] = True; rows[7, 3] = not rows[7, 3]
    updated = V.write_visibility(raw, rows)
    start, end = V.visibility_mask(raw)
    delta = np.flatnonzero(np.frombuffer(raw, np.uint8) != np.frombuffer(updated, np.uint8))
    assert len(delta) and delta.min() >= start and delta.max() < end
    assert (V.read_visibility(updated) == rows).all()
    validate_material_edit(raw, updated, session.material_references)  # Editable through the material mask.


def test_occlusion_wall_hides_what_is_behind_it() -> None:
    camera = np.zeros(3)
    assert V._visible_from(scene(WALL + BEHIND, [1, 1, 1, 1], [0, 0, 1, 1]), camera, 64).tolist() == [0]
    # See-through walls hide nothing; a wall seen from behind is culled and hides nothing either.
    assert V._visible_from(scene(WALL + BEHIND, [0, 0, 1, 1], [0, 0, 1, 1]), camera, 64).tolist() == [0, 1]
    assert V._visible_from(scene(WALL + BEHIND, [1, 1, 1, 1], [0, 0, 1, 1]), np.array([0, 0, 200.0]), 64).tolist() == [1]


def test_draw_distance_limits_what_is_seen() -> None:
    far = quad((800, -150, 3000), (800, 150, 3000), (1100, 150, 3000), (1100, -150, 3000))
    tris = scene(BEHIND + far, [1, 1, 1, 1], [0, 0, 1, 1])
    assert V._visible_from(tris, np.zeros(3), 64).tolist() == [0, 1]
    assert V._visible_from(tris, np.zeros(3), 64, draw_distance=1000).tolist() == [0]


def test_camera_segment_matches_game_rule(session: EditSession) -> None:
    model = session.track_model(5)
    for s in model.segments[:5]:
        centre = (np.array(s.bounds.minimum) + np.array(s.bounds.maximum)) / 2
        assert V.camera_segment(model, centre) in range(len(model.segments))
    assert V.camera_segment(model, (10**6, 0, 10**6)) == -1


def test_bake_stock_track_keeps_rules_and_can_cancel(session: EditSession) -> None:
    raw = session.original_asset(MODELS, 5)
    options = V.BakeOptions(camera_heights=(60.0,), grid=2, resolution=32)
    calls = []
    result = V.bake_track(raw, session.material_references, options, progress=lambda d, t: calls.append((d, t)))
    assert result is not None and result.rows.diagonal().all()
    n = len(session.track_model(5).segments)
    assert result.rows.shape == (n, n) and calls and calls[-1][0] == calls[-1][1]
    assert result.rows.mean() < 1.0  # Ancient Lake's hills do hide some segments.
    with pytest.raises(InterruptedError):
        V.bake_track(raw, session.material_references, options, cancelled=lambda: True)
    assert session.bake_track_visibility(5, options).rows.shape == (n, n)


def test_route_option_samples_fewer_positions(session: EditSession) -> None:
    model = session.track_model(5)
    full = V.camera_samples(model, V.BakeOptions(grid=2))[0]
    near = V.camera_samples(model, V.BakeOptions(grid=2, route=(tuple(full[0]),), route_radius=300))[0]
    assert 0 < len(near) < len(full)


def test_session_edit_undo_project_and_export(session: EditSession, tmp_path: Path) -> None:
    rows = session.track_visibility(5)
    changed = rows.copy(); changed[0, 5] = not changed[0, 5]; changed[4] = True
    assert session.set_track_visibility(5, changed)
    with pytest.raises(EditError, match="inside itself"):
        bad = changed.copy(); bad[1, 1] = False
        session.set_track_visibility(5, bad)
    path = session.save_project(tmp_path / "vis.dkrproj")
    document = json.loads(path.read_text())
    assert document["version"] == 18
    loaded = EditSession.load_project(path)
    assert (loaded.track_visibility(5) == changed).all()
    out = exported(session, tmp_path)
    assert (V.read_visibility(decompress_rare(out.read_asset(MODELS, 5))) == changed).all()
    document["version"] = 17
    path.write_text(json.dumps(document))
    with pytest.raises(EditError, match="version 18"):
        EditSession.load_project(path)
    session.undo()
    assert session.current_asset(MODELS, 5) == session.original_asset(MODELS, 5)


def road(session: EditSession) -> bytes:
    from tests.test_track_segments import road_obj
    mesh = parse_obj(road_obj(), max_faces=6000)
    return compile_segmented_obj(mesh, session.original_asset(MODELS, 5), session.material_references,
                                 default_materials(mesh, session.track_model(5)), ImportOptions(scale=1.0)).raw


def test_import_stores_baked_rows_over_compiled_baseline(session: EditSession, tmp_path: Path) -> None:
    raw = road(session)
    rows = np.eye(len(LevelModel.from_bytes(raw).segments), dtype=bool)
    rows[0, 1] = rows[1, 0] = True
    assert session.import_track(5, raw, visibility=rows)
    assert (session.track_visibility(5) == rows).all()
    document = session.project_document()
    record = document["track_imports"][0]
    assert bytes.fromhex(record["baseline"]) == raw and document["version"] == 18
    loaded = EditSession.load_project(session.save_project(tmp_path / "import.dkrproj"))
    assert (loaded.track_visibility(5) == rows).all()
    session.undo()
    assert session.current_asset(MODELS, 5) == session.original_asset(MODELS, 5)


def test_budget_counts_the_busiest_visible_row(session: EditSession) -> None:
    raw = road(session)
    model = LevelModel.from_bytes(raw)
    counts = V.drawn_batch_counts(model)
    assert V.visible_batches(model, np.ones((len(counts),) * 2, bool)).max() == counts.sum()
    only_self = LevelModel.from_bytes(V.write_visibility(raw, np.eye(len(counts), dtype=bool)))
    assert V.visible_batches(only_self, V.read_visibility(only_self.raw_data)).max() == counts.max()
