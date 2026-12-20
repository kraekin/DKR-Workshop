"""Batch flags carried through track OBJ export and re-import (_flags_<hex> material suffixes)."""
from __future__ import annotations

from pathlib import Path
import struct

import numpy as np
import pytest

from src.core.editing import EditSession
from src.core.exporter import export_obj
from src.core.level_model import LevelModel
from src.core.materials import (CARRIED_BATCH_FLAGS, HELPER_BATCH_FLAGS, describe_flags, flagged_material_name,
    material_base_name, material_flags, material_two_sided, renders_opaque)
from src.core.rom import RomImage
from src.core.textures import load_model_textures
from src.core.track_import import (ImportOptions, compile_obj, default_materials, parse_obj, read_obj, texture_name,
    validate_compiled_track)
from src.core.track_segments import compile_segmented_obj, import_project_version


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture(scope='module')
def source(rom: RomImage) -> EditSession:
    return EditSession(rom)


def test_material_names_carry_flags() -> None:
    assert flagged_material_name('texture_72_frame_0', 0x4102) == 'texture_72_frame_0_flags_4102'
    assert flagged_material_name('texture_72_frame_0', 0) == 'texture_72_frame_0'
    # Texture-derived and level-header bits are not carried.
    assert flagged_material_name('untextured', 0x70008040) == 'untextured'
    # Animation sub-frame (bit 31) and pulsing lights are carried; pulsing lights
    # compile only on tracks whose original uses them (pulse_allowed).
    assert flagged_material_name('untextured', 0x80040000) == 'untextured_flags_80040000'
    assert material_flags('texture_72_frame_0_flags_4102') == 0x4102
    assert material_flags('texture_72_frame_0_flags_4102.001') == 0x4102  # Blender copy suffix
    assert material_flags('texture_72_frame_0_flags_ffffffff') == CARRIED_BATCH_FLAGS
    assert material_flags('texture_72_frame_0') == material_flags('road_flags') == 0
    assert material_base_name('texture_72_frame_0_flags_4102.003') == 'texture_72_frame_0'
    assert texture_name('texture_72_frame_0_flags_4102') == (72, 0)
    assert describe_flags(0x2300) == 'Hidden, No collision, Water' and describe_flags(0) == 'none'
    # Water draws in the second pass unless it is a decal (render_level_segment).
    assert renders_opaque(False, 0) and not renders_opaque(True, 0)
    assert not renders_opaque(False, 0x2000) and renders_opaque(True, 0x800)


def _opaque_slot(session: EditSession, index: int = 5) -> int:
    model = session.track_model(index)
    return next(i for i, t in enumerate(model.textures)
                if not session.material_references[t.texture_id].translucent)


def strip(slot: int, flags: tuple[int, ...]) -> str:
    """One quad per entry along X, sharing edges, each with its own flagged material."""
    lines = []
    for i in range(len(flags)+1):
        lines += [f'v {-5500+600*i} 150 -11000', f'v {-5500+600*i} 150 -10400']
    lines += ['vt 0 0', 'vt 0 1', 'vt 1 1', 'vt 1 0']
    for i, f in enumerate(flags):
        a = 2*i+1
        lines += [f'usemtl {flagged_material_name(f"slot_{slot}", f)}', f'f {a}/1 {a+1}/2 {a+3}/3 {a+2}/4']
    return '\n'.join(lines)+'\n'


def _batches(model: LevelModel):
    for s in model.segments:
        for b, e in zip(s.batches, (*s.batches[1:], s.terminal_batch)):
            yield s, b, range(b.faces_offset, e.faces_offset)


def test_single_segment_import_keeps_flags_and_links_only_collidable_faces(source: EditSession) -> None:
    slot = _opaque_slot(source)
    mesh = parse_obj(strip(slot, (0, 0x200, 0x2000, 0x300, 0x10000, 0)))
    compiled = compile_obj(mesh, source.track_base(5), source.material_references,
                           default_materials(mesh, source.track_model(5)), ImportOptions(scale=1.0))
    model = validate_compiled_track(source.track_base(5), compiled.raw, source.material_references,
                                    source.minimap_references)
    segment = model.segments[0]
    flags = [b.flags for b in segment.batches]
    assert sorted(flags) == [0, 0x200, 0x2000, 0x10000]  # Hidden + No collision faces are dropped.
    assert any('never uses them' in note for note in compiled.notes)
    assert compiled.faces == 10
    # Water follows every opaque batch.
    assert flags[segment.opaque_batch_count:] == [0x2000]
    assert struct.unpack_from('>h', compiled.raw, 0x1E)[0] == 1  # numberOfAnimatedTextures
    facets = np.frombuffer(compiled.raw, '>u2', segment.triangle_count*4,
                           struct.unpack_from('>I', compiled.raw, struct.unpack_from('>I', compiled.raw, 4)[0]+0x14)[0]
                           ).reshape(-1, 4)
    for s, b, faces in _batches(model):
        for face in faces:
            links = {int(v) for v in facets[face, 1:]} - {face}
            owners = {next(x.flags for _, x, r in _batches(model) if n in r) for n in links}
            if b.flags & 0x200:
                assert not links  # No collision: never a candidate, never linked.
            else:
                assert 0x200 not in owners
    source_session = EditSession(source.rom)
    assert source_session.import_track(5, compiled.raw)


def test_flag_validation_refuses_unused_or_uncarried_combinations(source: EditSession) -> None:
    slot = _opaque_slot(source)
    mesh = parse_obj(strip(slot, (0, 0x100)))
    raw = bytearray(compile_obj(mesh, source.track_base(5), source.material_references,
                                default_materials(mesh, source.track_model(5)), ImportOptions(scale=1.0)).raw)
    seg = struct.unpack_from('>I', raw, 4)[0]
    batch = struct.unpack_from('>I', raw, seg+12)[0]
    for value in (0x300, 0x8000, 0x40000, 0x10000000):
        tampered = bytearray(raw)
        struct.pack_into('>I', tampered, batch+8, value)
        with pytest.raises(ValueError):
            validate_compiled_track(source.track_base(5), bytes(tampered), source.material_references,
                                    source.minimap_references)


def test_segmented_import_keeps_flags_beside_seam_helpers(source: EditSession) -> None:
    slot = _opaque_slot(source)
    flags = (0, 0x200, 0x2000, 0x10000)*4
    mesh = parse_obj(strip(slot, flags), max_faces=6000)
    result = compile_segmented_obj(mesh, source.track_base(5), source.material_references,
                                   default_materials(mesh, source.track_model(5)), ImportOptions(scale=1.0),
                                   cell_size=1024)
    model = LevelModel.from_bytes(result.raw)
    assert len(model.segments) > 1
    seen = set()
    for s in model.segments:
        helper = False
        for b in s.batches:
            if b.flags == HELPER_BATCH_FLAGS:
                helper = True
                continue
            assert not helper  # Seam helpers stay last.
            seen.add(b.flags)
        assert all(b.flags & 0x2000 for b in s.batches[s.opaque_batch_count:] if b.flags != HELPER_BATCH_FLAGS)
    assert seen == {0, 0x200, 0x2000, 0x10000}
    assert struct.unpack_from('>h', result.raw, 0x1E)[0] == sum(
        1 for s in model.segments for b in s.batches if b.flags & 0x10000)
    assert import_project_version(source.track_base(5), result.raw, source.material_references,
                                  source.minimap_references) == 10


def _carried(model: LevelModel, rom: RomImage) -> set[tuple[int, int]]:
    """(texture, flags) as the game loads them: R=G=1 vertices turn on vertex alpha."""
    from src.core.exporter import _loaded_flags
    return {(model.textures[b.texture_index].texture_id, _loaded_flags(s, b, e) & CARRIED_BATCH_FLAGS)
            for s in model.segments for b, e in zip(s.batches, (*s.batches[1:], s.terminal_batch))
            if b.texture_index != 255 and b.flags & HELPER_BATCH_FLAGS != HELPER_BATCH_FLAGS}


def test_stock_hub_round_trip_keeps_hidden_collision_and_water_flags(rom: RomImage, source: EditSession,
                                                                      tmp_path: Path) -> None:
    stock = source.track_model(0)
    exported = export_obj(stock, tmp_path/'hub.obj', textures=load_model_textures(rom, stock))
    mesh = read_obj(exported.path, max_faces=6000)
    material_text = next(tmp_path.glob('*.mtl')).read_text()
    # The lavender collision shell of the hub (texture 72) stays hidden.
    assert 'texture_72_frame_0_flags_4102' in mesh.materials
    assert 'newmtl texture_72_frame_0_flags_4102' in material_text
    result = compile_segmented_obj(mesh, source.track_base(0), source.material_references,
                                   default_materials(mesh, stock))
    imported = LevelModel.from_bytes(result.raw)
    assert _carried(imported, rom) == _carried(stock, rom)
    hidden = [b for _, b, _ in _batches(imported) if b.flags & 0x100 and b.flags != HELPER_BATCH_FLAGS]
    assert hidden and all(imported.textures[b.texture_index].texture_id in (72, 1305) for b in hidden)
    assert struct.unpack_from('>h', result.raw, 0x1E)[0] > 0
    assert import_project_version(source.track_base(0), result.raw, source.material_references,
                                  source.minimap_references) == 10


def test_plain_material_names_still_compile_without_flags(source: EditSession) -> None:
    slot = _opaque_slot(source)
    text = strip(slot, (0, 0))
    mesh = parse_obj(text)
    plain = compile_obj(mesh, source.track_base(5), source.material_references,
                        default_materials(mesh, source.track_model(5)), ImportOptions(scale=1.0))
    model = LevelModel.from_bytes(plain.raw)
    assert all(b.flags == 0 for b in model.segments[0].batches)
    assert struct.unpack_from('>h', plain.raw, 0x1E)[0] == 0
    # An explicit flag map (used by the segmented compiler) overrides the names.
    named = compile_obj(mesh, source.track_base(5), source.material_references,
                        default_materials(mesh, source.track_model(5)), ImportOptions(scale=1.0),
                        flags={f'slot_{slot}': 0x4000})
    assert {b.flags for b in LevelModel.from_bytes(named.raw).segments[0].batches} == {0x4000}


# --- Decal order, void segments and water levels ---------------------------------

def test_decals_follow_every_other_first_pass_batch(source: EditSession) -> None:
    slot = _opaque_slot(source)
    other = next(i for i, t in enumerate(source.track_model(5).textures)
                 if i > slot and not source.material_references[t.texture_id].translucent)
    text = strip(slot, (0x800, 0, 0x800)).replace(f'usemtl slot_{slot}\n', f'usemtl slot_{other}\n', 1)
    mesh = parse_obj(text)
    compiled = compile_obj(mesh, source.track_base(5), source.material_references,
                           default_materials(mesh, source.track_model(5)), ImportOptions(scale=1.0))
    segment = LevelModel.from_bytes(compiled.raw).segments[0]
    opaque = [b.flags & 0x800 for b in segment.batches[:segment.opaque_batch_count]]
    assert opaque == sorted(opaque) and opaque[-1]  # Decals last, as in all stock tracks.
    raw = bytearray(compiled.raw)
    seg = struct.unpack_from('>I', raw, 4)[0]
    batch = struct.unpack_from('>I', raw, seg+12)[0]
    first, last = raw[batch:batch+12], raw[batch+12*(segment.opaque_batch_count-1):batch+12*segment.opaque_batch_count]
    if first[8:12] != last[8:12]:  # Swap flags only: a decal ahead of a solid batch is refused.
        raw[batch+8:batch+12], raw[batch+12*(segment.opaque_batch_count-1)+8:batch+12*segment.opaque_batch_count] = \
            last[8:12], first[8:12]
        with pytest.raises(ValueError):
            validate_compiled_track(source.track_base(5), bytes(raw), source.material_references,
                                    source.minimap_references)


def _void_values(raw: bytes) -> list[int]:
    model = LevelModel.from_bytes(raw)
    pointer = struct.unpack_from('>I', raw, 4)[0]
    return [struct.unpack_from('>I', raw, pointer+s.index*0x44+0x3C)[0] for s in model.segments]


def test_void_segments_cover_at_least_the_stock_void_area(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    from src.core.track_import import VOID_SEGMENT, void_boxes, void_flag
    stock_boxes = void_boxes(source.track_base(0))
    assert len(stock_boxes) == 16 and not void_boxes(source.track_base(5))
    stock = source.track_model(0)
    exported = export_obj(stock, tmp_path/'hub.obj', textures=load_model_textures(rom, stock))
    mesh = read_obj(exported.path, max_faces=6000)
    result = compile_segmented_obj(mesh, source.track_base(0), source.material_references,
                                   default_materials(mesh, stock))
    imported = LevelModel.from_bytes(result.raw)
    values = _void_values(result.raw)
    assert set(values) == {0, VOID_SEGMENT}
    for s, value in zip(imported.segments, values):
        box = tuple(map(int, (*s.bounds.minimum, *s.bounds.maximum)))
        assert value == void_flag(box, stock_boxes)
    # Every flagged stock box lies inside the union of flagged imported boxes (sampled).
    flagged = [s for s, v in zip(imported.segments, values) if v]
    for x1, z1, x2, z2 in stock_boxes:
        for x, z in ((x1+1, z1+1), (x2-1, z2-1), ((x1+x2)//2, (z1+z2)//2)):
            assert any(s.bounds.minimum[0] <= x <= s.bounds.maximum[0] and s.bounds.minimum[2] <= z <= s.bounds.maximum[2]
                       for s in flagged)
    # A level without void segments gets none.
    small = compile_obj(parse_obj(strip(_opaque_slot(source), (0,))), source.track_base(5), source.material_references,
                        default_materials(parse_obj(strip(_opaque_slot(source), (0,))), source.track_model(5)),
                        ImportOptions(scale=1.0))
    assert _void_values(small.raw) == [0]


def test_two_water_levels_never_share_a_segment(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    from src.core.track_import import false_water
    from src.core.track_segments import drawn_batches, FRAME_COMMANDS, DRAW_COMMANDS_PER_BATCH
    # Stock tracks keep their water levels apart (model 10's own layout has a few wet floors).
    for index in (0, 8, 11, 21):
        assert not false_water(LevelModel.from_bytes(source.track_base(index)))
    stock = source.track_model(11)  # Crescent Island: water at -2358 and -2227.
    exported = export_obj(stock, tmp_path/'crescent.obj', textures=load_model_textures(rom, stock))
    mesh = read_obj(exported.path, max_faces=6000)
    result = compile_segmented_obj(mesh, source.track_base(11), source.material_references,
                                   default_materials(mesh, stock))
    model = LevelModel.from_bytes(result.raw)
    from src.core.track_segments import WET_AREA_TOLERANCE, template_grid
    # The stock 2,551-unit grid (on the stock segment borders) keeps the two levels apart.
    assert template_grid(source.track_base(11)) == (2551, (1178, 0)) and result.cell_size == 2551
    assert sum(w[3] for w in false_water(model)) <= WET_AREA_TOLERANCE
    assert drawn_batches(model)*DRAW_COMMANDS_PER_BATCH <= FRAME_COMMANDS[0]
    assert import_project_version(source.track_base(11), result.raw, source.material_references,
                                  source.minimap_references) == 10


def test_single_segment_reports_mixed_water_levels(source: EditSession) -> None:
    slot = _opaque_slot(source)
    # Low water, dry floor between the two levels, high water: one segment, one level.
    lines = []
    for x, y in ((-5500, 100), (-4990, 150), (-4000, 200)):  # The floor is next to the low water.
        lines += [f'v {x} {y} -11000', f'v {x} {y} -10400', f'v {x+500} {y} -10400', f'v {x+500} {y} -11000']
    lines += ['vt 0 0', 'vt 0 1', 'vt 1 1', 'vt 1 0']
    for i, flags in enumerate((0x2000, 0, 0x2000)):
        a = 4*i+1
        lines += [f'usemtl {flagged_material_name(f"slot_{slot}", flags)}', f'f {a}/1 {a+1}/2 {a+2}/3 {a+3}/4']
    mesh = parse_obj('\n'.join(lines)+'\n')
    compiled = compile_obj(mesh, source.track_base(5), source.material_references,
                           default_materials(mesh, source.track_model(5)), ImportOptions(scale=1.0))
    assert any('wrong water level' in note for note in compiled.notes)


# --- Double-sided faces (triangle flag BACKFACE_DRAW 0x40) --------------------------

def test_two_sided_material_names() -> None:
    name = flagged_material_name('texture_230_frame_0', 0x404000, True)
    assert name == 'texture_230_frame_0_twosided_flags_404000'
    assert flagged_material_name('untextured', 0, True) == 'untextured_twosided'
    assert material_two_sided(name) and material_two_sided(name+'.002') and material_two_sided('untextured_twosided')
    assert not material_two_sided('texture_230_frame_0_flags_404000') and not material_two_sided('twosided_road')
    assert material_flags(name) == 0x404000 and material_base_name(name+'.002') == 'texture_230_frame_0'
    assert texture_name(name) == (230, 0)


def test_two_sided_faces_share_a_batch_in_both_compilers(source: EditSession) -> None:
    slot = _opaque_slot(source)
    text = strip(slot, (0, 0)).replace(f'usemtl slot_{slot}\nf 3/', f'usemtl slot_{slot}_twosided\nf 3/')
    mesh = parse_obj(text)
    assert mesh.materials == (f'slot_{slot}', f'slot_{slot}_twosided')
    materials = default_materials(mesh, source.track_model(5))
    single = LevelModel.from_bytes(compile_obj(mesh, source.track_base(5), source.material_references, materials,
                                               ImportOptions(scale=1.0)).raw)
    segment = single.segments[0]
    assert len(segment.batches) == 1 and sorted(int(f) for f in segment.triangle_flags) == [0, 0, 0x40, 0x40]
    segmented = LevelModel.from_bytes(compile_segmented_obj(mesh, source.track_base(5), source.material_references,
                                                            materials, ImportOptions(scale=1.0)).raw)
    flags = [int(f) for s in segmented.segments for b, e in zip(s.batches, (*s.batches[1:], s.terminal_batch))
             if b.flags != HELPER_BATCH_FLAGS for f in s.triangle_flags[b.faces_offset:e.faces_offset]]
    assert sorted(flags) == [0, 0, 0x40, 0x40]


def test_stock_waterfall_stays_two_sided(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    """Whale Bay's waterfall faces are drawn from both sides; from behind they vanished."""
    stock = source.track_model(8)
    exported = export_obj(stock, tmp_path/'whale.obj', textures=load_model_textures(rom, stock))
    mesh = read_obj(exported.path, max_faces=6000)
    assert any(material_two_sided(name) for name in mesh.materials)
    imported = LevelModel.from_bytes(compile_segmented_obj(mesh, source.track_base(8), source.material_references,
                                                           default_materials(mesh, stock)).raw)

    def area(model: LevelModel) -> float:
        total = 0.0
        for s, b, faces in _batches(model):
            for f in faces:
                if s.triangle_flags[f] & 0x40 and b.flags != HELPER_BATCH_FLAGS:
                    p = s.vertices[s.indices[f]].astype(np.float64)
                    total += float(np.linalg.norm(np.cross(p[1]-p[0], p[2]-p[0])))/2
        return total
    assert area(stock) > 3_000_000 and abs(area(imported)-area(stock)) < area(stock)*0.002


# --- Waves (segment hasWaves 0x2B, waves.c) ---------------------------------------

def test_whale_bay_keeps_its_waves_on_the_stock_tiles(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    """In single player the game replaces wave segments' water with its own surface,
    drawn after every see-through face; without it the flat water and the waterfall
    painted over each other (Whale Bay waterfall)."""
    from src.core.track_import import HAS_WAVES, wave_grid, wave_tiles
    from src.core.track_segments import validate_segmented_track
    stock = source.track_model(8)
    stock_grid = wave_grid(source.track_base(8))
    assert stock_grid is not None and (stock_grid.size_x, len(stock_grid.tiles)) == (1290, 49)
    mesh = read_obj(export_obj(stock, tmp_path/'whale.obj', textures=load_model_textures(rom, stock)).path, max_faces=6000)
    result = compile_segmented_obj(mesh, source.track_base(8), source.material_references, default_materials(mesh, stock))
    model = LevelModel.from_bytes(result.raw)
    pointer = struct.unpack_from('>I', result.raw, 4)[0]
    waves = [result.raw[pointer+s.index*0x44+0x2B] for s in model.segments]
    assert result.cell_size == 1290 and set(waves) == {0, HAS_WAVES} and waves.count(HAS_WAVES) == 49
    boxes = [tuple(int(v) for v in (*s.bounds.minimum, *s.bounds.maximum)) for s in model.segments]
    grid, tiles = wave_tiles(boxes, [[b.flags for b in s.batches] for s in model.segments], waves)
    # The game's tiles are the cells: one tile per segment, at the segment's cell.
    assert (grid.size_x, grid.size_z) == (1290, 1290) and len(set(tiles)) == len(tiles)
    assert sorted(b[3]-b[0] for b in boxes).count(1290) == 1
    assert not any('cannot keep them' in note for note in result.notes)
    validate_segmented_track(source.track_base(8), result.raw, source.material_references, source.minimap_references)
    # A second one-cell box, or a wave flag where the stock tile has none, is not canonical.
    for tamper in ('box', 'flag'):
        raw = bytearray(result.raw)
        if tamper == 'box':
            index = next(i for i, b in enumerate(boxes) if b[3]-b[0] == 1292)
            box_pointer = struct.unpack_from('>I', raw, 8)[0]+index*12
            struct.pack_into('>6h', raw, box_pointer, boxes[index][0]+1, boxes[index][1], boxes[index][2]+1,
                             boxes[index][3]-1, boxes[index][4], boxes[index][5]-1)
        else:
            raw[pointer+waves.index(0)*0x44+0x2B] = HAS_WAVES
        with pytest.raises(ValueError):
            validate_segmented_track(source.track_base(8), bytes(raw), source.material_references,
                                     source.minimap_references)


def test_tracks_without_waves_never_get_them(source: EditSession) -> None:
    from src.core.track_import import wave_grid
    assert wave_grid(source.track_base(5)) is None
    slot = _opaque_slot(source)
    result = compile_segmented_obj(parse_obj(strip(slot, (0x2000, 0x402000, 0x1402000))), source.track_base(5),
                                   source.material_references, {f'slot_{slot}_flags_{f:x}': slot for f in (0x2000, 0x402000, 0x1402000)},
                                   ImportOptions(scale=1.0))
    model = LevelModel.from_bytes(result.raw)
    pointer = struct.unpack_from('>I', result.raw, 4)[0]
    assert all(result.raw[pointer+s.index*0x44+0x2B] == 0 for s in model.segments)


# --- Full-audit fixes: alpha, untextured, flags, order, folded clips ----------------

def _round_trip(rom: RomImage, source: EditSession, index: int, tmp_path: Path):
    stock = source.track_model(index)
    mesh = read_obj(export_obj(stock, tmp_path/f'm{index}.obj', textures=load_model_textures(rom, stock)).path, max_faces=6000)
    result = compile_segmented_obj(mesh, source.track_base(index), source.material_references, default_materials(mesh, stock))
    return stock, mesh, LevelModel.from_bytes(result.raw)


def test_vertex_alpha_survives_export_and_import(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    """The loader's R=G=1 encoding fades surfaces out (alpha 0) in 14 stock tracks; an
    import stores the loaded result (grey, alpha 0) in a vertex-alpha batch."""
    from src.core.materials import VERTEX_ALPHA
    from src.core.track_import import vertex_color
    assert vertex_color((128/255, 128/255, 128/255, 0.0)) == (128, 128, 128, 0)
    assert vertex_color((1/255, 1/255, 0.5, 1.0)) == (0, 1, 128, 255)  # R=G=1 would turn on the encoding.
    stock, mesh, imported = _round_trip(rom, source, 0, tmp_path)
    faded = lambda m: sum(int((s.render_colors[:, 3] < 255).sum()) for s in m.segments)
    assert faded(stock) == 83 and faded(imported) >= 80  # Batches share identical vertices.
    for s in imported.segments:
        for b, e in zip(s.batches, (*s.batches[1:], s.terminal_batch)):
            if (s.render_colors[b.vertices_offset:e.vertices_offset, 3] < 255).any():
                assert b.flags & VERTEX_ALPHA
    alphas = {int(a) for s in imported.segments for a in s.render_colors[:, 3]}
    assert {0, 255} <= alphas  # Clip points between faded and opaque corners fall in between.


def test_untextured_geometry_stays_untextured(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    """Model 19 has untextured geometry: vertex colour only, never hit by collision."""
    stock, mesh, imported = _round_trip(rom, source, 19, tmp_path)
    assert any(material_base_name(name) == 'untextured' for name in mesh.materials)
    area = lambda m: sum(float(np.linalg.norm(np.cross(*(s.vertices[s.indices[f]][1:]-s.vertices[s.indices[f]][0]))))/2
                         for s, b, faces in _batches(m) if b.texture_index == 255 for f in faces)
    assert area(stock) > 1_500_000 and abs(area(imported)-area(stock)) < area(stock)*0.002


def test_animation_subframe_and_pulsing_lights_are_kept(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    from src.core.track_import import pulse_allowed
    for index, flag in ((33, 0x80000000), (18, 0x40000)):
        stock, mesh, imported = _round_trip(rom, source, index, tmp_path)
        assert any(b.flags & flag for _, b, _ in _batches(stock)) and any(b.flags & flag for _, b, _ in _batches(imported))
    assert pulse_allowed(source.track_base(18)) and not pulse_allowed(source.track_base(5))
    slot = _opaque_slot(source)
    mesh = parse_obj(strip(slot, (0x40000,)))
    plain = compile_obj(mesh, source.track_base(5), source.material_references,
                        default_materials(mesh, source.track_model(5)), ImportOptions(scale=1.0))
    assert all(not b.flags & 0x40000 for b in LevelModel.from_bytes(plain.raw).segments[0].batches)


def test_batches_keep_the_order_their_materials_appear_in(source: EditSession) -> None:
    model = source.track_model(5)
    slots = [i for i, t in enumerate(model.textures) if source.material_references[t.texture_id].translucent][:2]
    if len(slots) < 2:
        pytest.skip('Needs two translucent slots')
    high, low = max(slots), min(slots)
    lines = ['v -5500 150 -11000', 'v -5500 150 -10400', 'v -4900 150 -11000', 'v -4900 150 -10400',
             'v -4300 150 -11000', 'v -4300 150 -10400', 'vt 0 0', 'vt 0 1', 'vt 1 1', 'vt 1 0',
             f'usemtl slot_{high}', 'f 1/1 2/2 4/3 3/4', f'usemtl slot_{low}', 'f 3/1 4/2 6/3 5/4']
    mesh = parse_obj('\n'.join(lines)+'\n')
    result = compile_obj(mesh, source.track_base(5), source.material_references, default_materials(mesh, model),
                         ImportOptions(scale=1.0))
    assert [b.texture_index for b in LevelModel.from_bytes(result.raw).segments[0].batches] == [high, low]


def test_a_clip_folded_by_rounding_keeps_the_rest_of_its_piece(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    """A Central Area collision-shell face crossing a cell edge one unit before its
    corner folded after rounding; the whole 49,936-unit piece used to be dropped."""
    stock, mesh, imported = _round_trip(rom, source, 0, tmp_path)
    def area(m):
        return sum(float(np.linalg.norm(np.cross(*(s.vertices[s.indices[f]][1:]-s.vertices[s.indices[f]][0]).astype(float))))/2
                   for s, b, faces in _batches(m) if b.texture_index != 255 and m.textures[b.texture_index].texture_id == 72
                   and b.flags != HELPER_BATCH_FLAGS for f in faces)
    assert abs(area(imported)-area(stock)) < 1000  # Whole-unit rounding only (was 49,936 short).


def test_water_batches_start_at_the_original_water_level(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    """The game's water level is the highest first vertex of a segment's Water batches.
    Model 10's sloped river (-115 to -21) uses -112; a split batch starting at -30
    used to flood the floor beside it."""
    from src.core.track_import import false_water, original_water, set_water_levels
    stock, mesh, imported = _round_trip(rom, source, 10, tmp_path)
    # Was 1.16M square units of dry floor treated as underwater; one-unit border strips remain.
    assert sum(w[3] for w in false_water(imported, original=original_water(source.track_base(10)))) < 1000
    vertices = [(0, -30, 0), (5, -112, 0), (0, -112, 5), (9, -60, 9), (9, -25, 0), (0, -110, 9)]
    triangles = [(0, 0, 1, 2, 0, 0, 0, 0, 0, 0), (0, 0, 1, 2, 0, 0, 0, 0, 0, 0)]
    batches = [(0, 0, 0, 0, 255, 0, 0x2000), (0, 0, 3, 1, 255, 0, 0x2000)]
    set_water_levels(vertices, triangles, batches, (-112,))
    assert [vertices[0][1], vertices[3][1]] == [-112, -110]
    assert triangles[0][1:4] == (1, 0, 2) and triangles[1][1:4] == (2, 1, 0)


def test_the_stock_grid_sits_on_the_stock_segment_borders(source: EditSession) -> None:
    """Model 23's lowest box corner (Z -7,063) is a trimmed edge box, not a grid line."""
    from src.core.track_segments import template_grid
    assert template_grid(source.track_base(23)) == (1920, (0, 0))
    assert template_grid(source.track_base(10)) == (1250, (0, 0))  # Widths 1,250-1,253.


def test_animated_batches_keep_their_start_frame_and_subframe(rom: RomImage, source: EditSession, tmp_path: Path) -> None:
    for index, offset in ((43, 140), (44, 8)):
        stock, mesh, imported = _round_trip(rom, source, index, tmp_path)
        assert {b.texture_offset for _, b, _ in _batches(imported) if b.flags & 0x10000} == {offset}
    stock, mesh, imported = _round_trip(rom, source, 52, tmp_path)
    animated = [b for _, b, _ in _batches(imported) if b.flags & 0x80000000]
    assert animated and all(b.misc_data == 0 for b in animated)  # track_tex_anim ORs it into the frame.
