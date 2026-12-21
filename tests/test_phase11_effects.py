"""Phase 11: water, animation, lights, shading and segment waves/void edits, plus readable import tags."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from src.core.editing import EditError, EditSession
from src.core.materials import (ANIM_RANDOM, ANIM_PINGPONG, ANIM_REVERSE, ANIM_SUBFRAME, COLOUR_SHIFT, PULSING_LIGHTS,
    SHADE_SHIFT, TEX_ANIM, WATER, MaterialEdit, describe_flags, edit_materials, material_base_name, material_flags,
    material_two_sided, segment_void, segment_waves, uses_track_effects)
from src.core.compression import decompress_rare
from src.core.rom import LUT_END, LUT_START, AssetType, RomImage, parse_asset_lut

MODELS, HEADERS = AssetType.LEVEL_MODELS, AssetType.LEVEL_HEADERS
# Model 38: 15 segments, no animated textures, a see-through batch at (0, 16), used by levels 41, 54 and 58.
PLAIN, SEE_THROUGH, PLAIN_LEVELS = 38, (0, 16), (41, 54, 58)


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def batch(session: EditSession, model: int, key: tuple[int, int]):
    return session.track_model(model).segments[key[0]].batches[key[1]]


def flags_edit(session: EditSession, model: int, key: tuple[int, int], set_bits: int = 0, clear: int = 0) -> bool:
    value = (batch(session, model, key).flags & ~clear) | set_bits
    return session.edit_track_materials(model, (MaterialEdit("flags", key, value),))


def test_readable_tags_and_flag_names() -> None:
    assert material_base_name('lake_water') == 'lake' and material_flags('lake_water') == WATER
    assert material_flags('wall_hidden_twosided.001') == 0x100 and material_two_sided('wall_hidden_twosided.001')
    assert material_flags('lava_anim_pingpong') == TEX_ANIM | ANIM_SUBFRAME | ANIM_PINGPONG
    assert material_flags('sign_random') == TEX_ANIM | ANIM_SUBFRAME | ANIM_RANDOM
    assert material_flags('fall_backwards') & ANIM_REVERSE
    assert material_flags('road_collision') == 0x100 and material_flags('fence_nocollide') == 0x200
    # Stock exports keep working, tags combine with _flags_, and a bare tag word is just a name.
    assert material_base_name('texture_230_frame_0_twosided_flags_404000') == 'texture_230_frame_0'
    assert material_flags('texture_230_frame_0_twosided_flags_404000') == 0x404000
    assert material_flags('pond_water_flags_10') == WATER | 0x10
    assert material_base_name('water') == 'water' and material_flags('water') == 0
    assert 'Animation ping-pong' in describe_flags(ANIM_PINGPONG) and 'Animation direction' not in describe_flags(-1)


def test_animation_sets_mode_subframe_and_header_count(session: EditSession) -> None:
    raw = session.current_asset(MODELS, PLAIN)
    assert struct.unpack_from('>h', raw, 0x1E)[0] == 0
    assert session.edit_track_materials(PLAIN, (MaterialEdit("animation", SEE_THROUGH, (1, ANIM_PINGPONG)),))
    b = batch(session, PLAIN, SEE_THROUGH)
    assert b.flags & (TEX_ANIM | ANIM_SUBFRAME | ANIM_PINGPONG) == TEX_ANIM | ANIM_SUBFRAME | ANIM_PINGPONG
    assert b.misc_data == 0
    assert struct.unpack_from('>h', session.current_asset(MODELS, PLAIN), 0x1E)[0] == 1
    assert session.edit_track_materials(PLAIN, (MaterialEdit("animation", SEE_THROUGH, (0, 0)),))
    assert not batch(session, PLAIN, SEE_THROUGH).flags & (TEX_ANIM | ANIM_SUBFRAME)
    assert struct.unpack_from('>h', session.current_asset(MODELS, PLAIN), 0x1E)[0] == 0


@pytest.mark.parametrize("value", [(1, 12345), (2, 0), (1,)])
def test_invalid_animation_edits_are_refused(session: EditSession, value) -> None:
    with pytest.raises(EditError):
        session.edit_track_materials(PLAIN, (MaterialEdit("animation", SEE_THROUGH, value),))


def test_two_animation_modes_at_once_are_refused(session: EditSession) -> None:
    with pytest.raises(EditError, match="one animation mode"):
        flags_edit(session, PLAIN, SEE_THROUGH, TEX_ANIM | ANIM_RANDOM | ANIM_PINGPONG)


def test_water_only_on_see_through_batches(session: EditSession) -> None:
    opaque = next((s.index, i) for s in session.track_model(PLAIN).segments for i, b in enumerate(s.batches)
                  if not b.flags & (WATER | 0x100) and b.texture_index != 255 and (s.index, i) != SEE_THROUGH
                  and session.track_model(PLAIN).textures[b.texture_index].texture_id is not None
                  and not session.material_references[session.track_model(PLAIN).textures[b.texture_index].texture_id].translucent
                  and not b.flags & 0x800)
    with pytest.raises(EditError, match="see-through pass"):
        flags_edit(session, PLAIN, opaque, WATER)
    assert flags_edit(session, PLAIN, SEE_THROUGH, WATER)
    assert batch(session, PLAIN, SEE_THROUGH).flags & WATER


def test_pulse_and_colour_need_level_entries(session: EditSession, tmp_path: Path) -> None:
    with pytest.raises(EditError, match="pulsing light"):
        flags_edit(session, PLAIN, SEE_THROUGH, PULSING_LIGHTS)
    with pytest.raises(EditError, match="colour cycle 2"):
        flags_edit(session, PLAIN, SEE_THROUGH, 2 << COLOUR_SHIFT)
    for level in PLAIN_LEVELS:
        assert session.set_level_field(level, "pulse_light", 64)
    assert flags_edit(session, PLAIN, SEE_THROUGH, PULSING_LIGHTS)
    # Taking a level's entry away afterwards is caught at export.
    session._install_asset((HEADERS, PLAIN_LEVELS[0]), session.original_asset(HEADERS, PLAIN_LEVELS[0]))
    with pytest.raises(EditError, match="pulsing light"):
        session.save_rom(tmp_path / "out.z64")


def test_object_shading_bits_round_trip(session: EditSession) -> None:
    assert flags_edit(session, PLAIN, SEE_THROUGH, 5 << SHADE_SHIFT)
    assert (batch(session, PLAIN, SEE_THROUGH).flags >> SHADE_SHIFT) & 7 == 5


def test_waves_need_a_reference_and_a_wave_height_batch(session: EditSession) -> None:
    with pytest.raises(EditError, match="wave reference"):
        session.edit_track_materials(5, (MaterialEdit("segment_waves", (0,), 1),))
    # On a stock wave track, turning a segment's waves off and on again is fine.
    wave_model = next(i for i in range(40, 52) if any(segment_waves(session.original_asset(MODELS, i), s)
                                                      for s in range(len(session.track_model(i).segments))))
    raw = session.original_asset(MODELS, wave_model)
    segment = next(s for s in range(len(session.track_model(wave_model).segments)) if segment_waves(raw, s))
    assert session.edit_track_materials(wave_model, (MaterialEdit("segment_waves", (segment,), 0),))
    assert not segment_waves(session.current_asset(MODELS, wave_model), segment)
    assert session.edit_track_materials(wave_model, (MaterialEdit("segment_waves", (segment,), 1),))
    assert session.current_asset(MODELS, wave_model) == raw


def test_void_fill_edit_only_touches_its_bit(session: EditSession) -> None:
    raw = session.current_asset(MODELS, PLAIN)
    before = segment_void(raw, 3)
    assert session.edit_track_materials(PLAIN, (MaterialEdit("segment_void", (3,), int(not before)),))
    updated = session.current_asset(MODELS, PLAIN)
    assert segment_void(updated, 3) != before
    assert sum(a != b for a, b in zip(raw, updated)) == 1
    with pytest.raises(EditError):
        session.edit_track_materials(PLAIN, (MaterialEdit("segment_void", (999,), 1),))


def test_misc_data_stays_protected_without_subframe(session: EditSession) -> None:
    raw = session.current_asset(MODELS, PLAIN)
    model = session.track_model(PLAIN)
    from src.core.materials import _offsets
    _, _, batches = _offsets(model, SEE_THROUGH[0])
    bad = bytearray(raw)
    bad[batches + 12 * SEE_THROUGH[1] + 6] ^= 1
    with pytest.raises(ValueError, match="miscData"):
        from src.core.materials import validate_material_edit
        validate_material_edit(raw, bytes(bad), session.material_references)


def test_effects_need_version_18_projects(session: EditSession, tmp_path: Path) -> None:
    session.edit_track_materials(PLAIN, (MaterialEdit("animation", SEE_THROUGH, (1, 0)),))
    assert uses_track_effects(session.original_asset(MODELS, PLAIN), session.current_asset(MODELS, PLAIN))
    path = session.save_project(tmp_path / "fx.dkrproj")
    document = json.loads(path.read_text())
    assert document["version"] == 18
    assert EditSession.load_project(path).current_asset(MODELS, PLAIN) == session.current_asset(MODELS, PLAIN)
    data = session.save_rom(tmp_path / "fx.z64").read_bytes()
    out = RomImage(data, "z64", parse_asset_lut(data, LUT_START, LUT_END))
    assert decompress_rare(out.read_asset(MODELS, PLAIN)) == session.current_asset(MODELS, PLAIN)
    document["version"] = 17
    path.write_text(json.dumps(document))
    with pytest.raises(EditError, match="version 18"):
        EditSession.load_project(path)


def test_plain_material_edits_stay_at_older_versions(session: EditSession) -> None:
    session.edit_track_materials(5, (MaterialEdit("surface", (0,), 2),))
    assert not uses_track_effects(session.original_asset(MODELS, 5), session.current_asset(MODELS, 5))
    assert session.project_document()["version"] < 18


def test_edit_materials_core_counts_animated_batches(session: EditSession) -> None:
    raw = session.original_asset(MODELS, PLAIN)
    updated = edit_materials(raw, (MaterialEdit("animation", SEE_THROUGH, (1, ANIM_REVERSE)),), session.material_references)
    assert struct.unpack_from('>h', updated, 0x1E)[0] == 1


def test_material_panel_effects_tab_emits_edits(session: EditSession) -> None:
    from PySide6.QtWidgets import QApplication
    from src.ui.material_panel import MaterialPanel
    app = QApplication.instance() or QApplication([])
    panel = MaterialPanel()
    emitted = []
    panel.edit_requested.connect(lambda model, edits, label: emitted.append((model, edits, label)))
    panel.show_context(session.track_model(PLAIN), {}, session.material_references, (), True)
    panel.key = SEE_THROUGH
    panel._populate_batch()
    assert panel.animation.currentData() == -1 and not panel.water.isChecked()
    assert panel.segment_box.title() == f'Segment {SEE_THROUGH[0]}'
    panel.animation.setCurrentIndex(panel.animation.findData(ANIM_PINGPONG))
    panel._animation_changed(0)
    panel.colour.setCurrentIndex(3)
    panel.colour.activated.emit(3)
    panel.void.click()
    kinds = [edits[0].kind for _, edits, _ in emitted]
    assert kinds == ['animation', 'flags', 'segment_void']
    assert emitted[0][1][0].value == (1, ANIM_PINGPONG)
    assert (emitted[1][1][0].value >> COLOUR_SHIFT) & 7 == 3
    for model, edits, label in emitted:
        session.edit_track_materials(model, edits, label) if edits[0].kind != 'flags' else None
    panel.deleteLater()
    app.processEvents()
