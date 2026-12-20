"""Phase 7: particle descriptors and emitters, the preview model, and the HUD/menu/weather/particle-sprite ID lists."""
from __future__ import annotations

from pathlib import Path
import struct

import pytest

from src.core import id_lists, particles
from src.core.data_schema import Field, Schema, schema_for
from src.core.editing import EditError, EditSession
from src.core.global_objects import ObjectResources, edit_definition, validate_definition
from src.core.rom import AssetType, RomImage
from src.core.section_writer import SECTION_SPECS
from tests.test_section_writer import _entry, _sections

DESC, BEH = particles.DESCRIPTORS, particles.BEHAVIOURS


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


def _set(raw: bytes, schema: Schema, key: str, value, record: int = 0) -> bytes:
    return schema.with_value(raw, record, key, value)


def _poke(raw: bytes, offset: int, fmt: str, value: int) -> bytes:
    """Raw bytes the schema would refuse, to reach the session's own checks."""
    out = bytearray(raw)
    struct.pack_into(fmt, out, offset, value)
    return bytes(out)


# Bit-mask fields --------------------------------------------------------------

def test_mask_fields_share_a_word_without_touching_other_bits() -> None:
    kind = Field("kind", "Kind", 0, "u16", mask=0xC000)
    ident = Field("id", "ID", 0, "u16", mask=0x3FFF)
    Schema(AssetType.HUD_ELEMENT_IDS, 7, "t", 2, (kind, ident))  # disjoint masks may overlap
    with pytest.raises(ValueError):
        Schema(AssetType.HUD_ELEMENT_IDS, 7, "t", 2, (kind, Field("x", "X", 0, "u16", mask=0x8000)))
    with pytest.raises(ValueError):
        Field("bad", "Bad", 0, "s16", mask=0xFF)
    raw = struct.pack(">H", 0xC123)
    assert kind.read(raw) == 3 and ident.read(raw) == 0x123
    assert ident.write(raw, 5) == struct.pack(">H", 0xC005)
    assert ident.stored_range == (0, 0x3FFF)


# ID lists -----------------------------------------------------------------------

def test_stock_id_lists_decode_and_pass(rom: RomImage) -> None:
    session = EditSession(rom)
    id_lists.check_stock(session)
    hud = session.original_asset(AssetType.HUD_ELEMENT_IDS, 0)
    assert id_lists.HUD.records(hud) == 70 and id_lists.HUD.thumbnail(hud, 0) == ("texture", 294)
    assert id_lists.HUD.thumbnail(hud, 1)[0] == "sprite"
    assert id_lists.MENU.records(session.original_asset(AssetType.MENU_ELEMENT_IDS, 0)) == 106
    weather = session.original_asset(AssetType.WEATHER_PARTICLES, 0)
    assert id_lists.WEATHER.thumbnail(weather, 0) == ("texture", 51)
    assert id_lists.WEATHER.thumbnail(weather, 3) == ("sprite", 34)
    assert all(SECTION_SPECS[s.section].kind == "record" for s in id_lists.SCHEMAS)


def test_hud_slot_edits_follow_the_game_rules(rom: RomImage) -> None:
    session = EditSession(rom)
    section = AssetType.HUD_ELEMENT_IDS
    hud = session.original_asset(section, 0)
    # A one-frame texture may replace another one-frame texture.
    assert session.set_section_entry(section, 0, _set(hud, id_lists.HUD, "id", 290, record=4))
    with pytest.raises(EditError, match="frame"):  # race positions step through 8 frames
        session.set_section_entry(section, 0, _set(hud, id_lists.HUD, "id", 292, record=0))
    with pytest.raises(EditError, match="outside"):
        session.set_section_entry(section, 0, _set(hud, id_lists.HUD, "id", 2000, record=4))
    with pytest.raises(EditError, match="sprite"):
        session.set_section_entry(section, 0, _set(hud, id_lists.HUD, "id", 500, record=1))
    changed_type = bytearray(hud)
    changed_type[8] ^= 0x40  # slot 4 texture -> other type
    with pytest.raises(EditError, match="read-only"):
        session.set_section_entry(section, 0, bytes(changed_type))
    end = bytearray(hud)
    end[-1] ^= 1
    with pytest.raises(EditError, match="terminator"):
        session.set_section_entry(section, 0, bytes(end))
    with pytest.raises(EditError, match="0xFFFF"):
        session.set_section_entry(section, 0, hud[:8] + b"\xff\xff" + hud[10:])
    with pytest.raises(EditError, match="8 bits"):
        session.set_section_entry(section, 0, _set(hud, id_lists.HUD, "id", 300, record=20))


def test_weather_and_dummy_rules(rom: RomImage) -> None:
    session = EditSession(rom)
    weather = session.original_asset(AssetType.WEATHER_PARTICLES, 0)
    snow_3d = _set(_set(weather, id_lists.WEATHER, "table", 1), id_lists.WEATHER, "id", 5)
    assert session.set_section_entry(AssetType.WEATHER_PARTICLES, 0, snow_3d)
    with pytest.raises(EditError, match="sprite"):
        session.set_section_entry(AssetType.WEATHER_PARTICLES, 0, _set(weather, id_lists.WEATHER, "table", 1, record=3))
    with pytest.raises(EditError, match="high half"):
        session.set_section_entry(AssetType.WEATHER_PARTICLES, 0, b"\0\1" + weather[2:])
    dummy = session.original_asset(AssetType.DUMMY_PARTICLE_IDS, 0)
    with pytest.raises(EditError, match="sprite 300"):
        session.set_section_entry(AssetType.DUMMY_PARTICLE_IDS, 0, _set(dummy, id_lists.DUMMY, "id", 300))
    data = session.build_rom()
    assert _sections(data)[int(AssetType.WEATHER_PARTICLES)] == snow_3d


def test_id_list_edits_survive_a_project(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    menu = session.original_asset(AssetType.MENU_ELEMENT_IDS, 0)
    arrows = id_lists.MENU_SLOTS.index("Arrow left")
    old = id_lists.MENU.thumbnail(menu, arrows)
    assert old is not None and old[0] == "texture"
    other = id_lists.MENU.thumbnail(menu, arrows + 1)
    edited = _set(menu, id_lists.MENU, "id", other[1], record=arrows)
    session.set_section_entry(AssetType.MENU_ELEMENT_IDS, 0, edited)
    path = session.save_project(tmp_path / "ids.dkrproj")
    loaded = EditSession.load_project(path, base_path=rom.source_path)
    assert loaded.current_asset(AssetType.MENU_ELEMENT_IDS, 0) == edited
    assert loaded.build_rom() == session.build_rom()
    describe = SECTION_SPECS[AssetType.MENU_ELEMENT_IDS].describe
    assert describe is not None and "Arrow left" in "\n".join(describe(0, menu, edited))


# Particles ------------------------------------------------------------------------

def test_stock_particles_pass_their_own_checks(rom: RomImage) -> None:
    session = EditSession(rom)
    for section, check in ((DESC, particles.validate_descriptor), (BEH, particles.validate_behaviour)):
        for index in range(rom.count(section)):
            raw = rom.read_asset(section, index)
            check(session, index, raw, raw)
    assert rom.count(DESC) == 70 and rom.count(BEH) == 75
    assert schema_for(DESC, 5) is particles.DESCRIPTOR and schema_for(BEH, 9) is particles.BEHAVIOUR
    leaves = rom.read_asset(DESC, 13)
    assert particles.DESCRIPTOR.value(leaves, 0, "kind") == particles.KIND_RECT
    assert particles.DESCRIPTOR.value(leaves, 0, "gravity") == 3
    assert particles.DESCRIPTOR.thumbnail(leaves, 0) == ("texture", 70)
    pairs = particles.header_pairs(session)
    assert 13 in pairs[("behaviour", 26)] and 26 in pairs[("descriptor", 13)]


def test_particle_edits_are_checked(rom: RomImage) -> None:
    session = EditSession(rom)
    exhaust = rom.read_asset(BEH, 10)
    assert session.set_section_entry(BEH, 10, _set(exhaust, particles.BEHAVIOUR, "burst", 3))
    with pytest.raises(EditError, match="Spawn interval"):
        session.set_section_entry(BEH, 10, _poke(exhaust, 0x40, ">h", 0))
    with pytest.raises(EditError, match="Colour cycle"):
        session.set_section_entry(BEH, 10, _poke(exhaust, 0x9C, ">i", 12))
    with pytest.raises(EditError, match="line/point"):
        session.set_section_entry(BEH, 10, struct.pack(">I", 0x40C0) + exhaust[4:])
    smoke = rom.read_asset(DESC, 0)
    assert session.set_section_entry(DESC, 0, _set(smoke, particles.DESCRIPTOR, "texture", 171))
    with pytest.raises(EditError, match="sprite 500"):
        session.set_section_entry(DESC, 0, _set(smoke, particles.DESCRIPTOR, "texture", 500))
    with pytest.raises(EditError, match="runtime"):
        session.set_section_entry(DESC, 0, smoke[:2] + struct.pack(">H", struct.unpack_from(">H", smoke, 2)[0] | 8) + smoke[4:])
    ribbon = rom.read_asset(DESC, 11)
    with pytest.raises(EditError, match="Lines and points"):
        session.set_section_entry(DESC, 11, _set(ribbon, particles.DESCRIPTOR, "kind", particles.KIND_SPRITE))
    leaves = rom.read_asset(DESC, 13)
    with pytest.raises(EditError, match="no texture"):
        session.set_section_entry(DESC, 13, _set(leaves, particles.DESCRIPTOR, "texture", 0xFFFF))
    with pytest.raises(EditError, match="outside"):
        session.set_section_entry(DESC, 13, _set(leaves, particles.DESCRIPTOR, "texture", 2000))
    describe = SECTION_SPECS[DESC].describe
    assert describe is not None
    report = "\n".join(describe(0, smoke, session.current_asset(DESC, 0)))
    assert "Texture / sprite: 170 → 171" in report


def test_new_particles_export_and_objects_can_use_them(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    new_desc = session.append_section_entry(DESC, rom.read_asset(DESC, 0))
    new_beh = session.append_section_entry(BEH, rom.read_asset(BEH, 10))
    assert (new_desc, new_beh) == (70, 75)
    with pytest.raises(EditError):
        session.append_section_entry(BEH, _poke(rom.read_asset(BEH, 10), 0x40, ">h", 0))
    resources = ObjectResources(session.asset_source)
    index = next(d.header_id for d in session.database.definitions if d.name == "diddycar")
    car = rom.read_asset(AssetType.OBJECTS, index)
    edited = edit_definition(edit_definition(car, "particle_0_descriptor", new_desc), "particle_0_behaviour", new_beh)
    validate_definition(car, edited, resources)
    with pytest.raises(ValueError, match="does not exist"):
        validate_definition(car, edit_definition(car, "particle_0_descriptor", 71), resources)
    with pytest.raises(ValueError, match="does not exist"):
        validate_definition(car, edit_definition(car, "particle_0_descriptor", 71), ObjectResources(rom))
    session._replace_asset((AssetType.OBJECTS, index), edited, "test")
    data = session.build_rom()
    sections = _sections(data)
    assert _entry(sections, DESC, 70) == rom.read_asset(DESC, 0)
    assert _entry(sections, BEH, 75) == rom.read_asset(BEH, 10)
    table = sections[int(AssetType.PARTICLE_BEHAVIORS_TABLE)]
    words = struct.unpack(f">{len(table) // 4}i", table)
    assert words[75] == 75 * 0xA0 and words[76] == 76 * 0xA0 and words[77] == -1
    for section in range(50):
        if section not in (33, 34, 40, 41, 42, 43):
            assert sections[section] == _sections(rom.data)[section]
    # Projects load new entries before the object headers that use them.
    path = session.save_project(tmp_path / "particles.dkrproj")
    loaded = EditSession.load_project(path, base_path=rom.source_path)
    assert loaded.section_count(BEH) == 76 and loaded.build_rom() == data


def test_appends_stop_at_the_byte_limit(rom: RomImage) -> None:
    assert particles.DESCRIPTOR_SPEC.max_appends == 255 - 70
    assert particles.BEHAVIOUR_SPEC.max_appends == 255 - 75


def test_preview_follows_interval_burst_and_lifetime(rom: RomImage) -> None:
    exhaust = rom.read_asset(BEH, 10)  # interval 12, burst 1
    smoke = rom.read_asset(DESC, 0)  # life 64
    preview = particles.ParticlePreview(smoke, exhaust)
    preview.step(12)
    assert len(preview.particles) == 1
    preview.step(12 * 10)
    assert 4 <= len(preview.particles) <= 6  # one every 12 ticks, each lives about 64
    burst = particles.ParticlePreview(smoke, _set(exhaust, particles.BEHAVIOUR, "burst", 3))
    burst.step(12)
    assert len(burst.particles) == 3
    loop = particles.ParticlePreview(smoke, exhaust, colours=((1, 2, 3), (4, 5, 6)))
    loop.step(24)
    assert [p.colour for p in loop.particles] == [(4, 5, 6), (1, 2, 3)]
    ribbon = particles.ParticlePreview(rom.read_asset(DESC, 11), rom.read_asset(BEH, 23))
    ribbon.step(5)
    assert len(ribbon.particles) == 5  # lines emit every tick


# Game Data window ------------------------------------------------------------------

@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_window_edits_particles_one_field_per_row(app, rom: RomImage) -> None:
    from src.ui.data_editor import GameDataWindow
    session = EditSession(rom)
    window = GameDataWindow(session)
    window.select_entry(BEH, 10)
    assert window.transposed and window.table.rowCount() == len(particles.BEHAVIOUR.fields)
    assert window.pages.currentWidget() is window.table_page and not window.preview.isHidden()
    burst = [f.key for f in particles.BEHAVIOUR.fields].index("burst")
    assert window.field_at(burst, 0).key == "burst"
    assert window.commit_cell(burst, 0, "4")
    assert particles.BEHAVIOUR.value(session.current_asset(BEH, 10), 0, "burst") == 4
    interval = [f.key for f in particles.BEHAVIOUR.fields].index("interval")
    assert not window.commit_cell(interval, 0, "0") and "Not changed" in window.status.text()
    assert window.preview.model is not None and window.preview.partner.count() == rom.count(DESC)
    assert window.preview.partner.itemText(0).endswith("(used together in an object)")
    window.preview._tick()
    assert window.preview.model.tick == 2
    assert window.add_copy.isVisible() or not window.isVisible()
    window._add_copy()
    assert session.section_count(BEH) == 76 and window.index == 75
    assert session.current_asset(BEH, 75) == session.current_asset(BEH, 10)
    window.close()


def test_window_shows_id_list_thumbnails(app, rom: RomImage) -> None:
    from src.ui.data_editor import GameDataWindow
    session = EditSession(rom)
    window = GameDataWindow(session)
    window.select_entry(AssetType.HUD_ELEMENT_IDS)
    assert not window.transposed and window.table.rowCount() == 70
    preview = window.table.columnCount() - 1
    assert window.table.horizontalHeaderItem(preview).text() == "Preview"
    assert not window.table.item(0, preview).icon().isNull()
    assert window.table.item(20, preview).text() == "Object"
    assert window.preview.isHidden() and window.add_copy.isHidden()
    assert window.commit_cell(4, 1, "290")
    assert not window.commit_cell(4, 0, "Sprite")  # the type is fixed per slot
    window.close()
