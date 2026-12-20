"""Phase 6: remaining level-header fields, AI behaviour presets, object-header fields and entry labels."""
from __future__ import annotations

from pathlib import Path
import struct

import pytest

from src.core import entry_limits
from src.core.ai_behaviour import SCHEMA as AI_SCHEMA
from src.core.data_schema import schema_for
from src.core.editing import EditError, EditSession
from src.core.global_objects import (FLAG_MASK, ObjectResources, all_fields, array_fields, edit_definition,
                                     field_for, field_group, validate_definition)
from src.core.level_settings import (LEVEL_FIELDS, PROGRESS_LEVELS, TIME_RECORDS, progress_level, save_layout,
                                     time_record_slots)
from src.core.parameter_labels import PARAMETER_LABELS
from src.core.rom import AssetType, RomImage
from tests.test_section_writer import _entry, _sections

HEADERS = AssetType.LEVEL_HEADERS


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture(scope="module")
def resources(rom: RomImage) -> ObjectResources:
    return ObjectResources(rom)


def _headers(rom: RomImage) -> tuple[bytes, ...]:
    return tuple(rom.read_asset(HEADERS, i) for i in range(rom.count(HEADERS)))


# Level headers ---------------------------------------------------------------

def test_level_fields_do_not_overlap_and_stock_budgets_are_full(rom: RomImage) -> None:
    owner: dict[int, str] = {}
    for field in LEVEL_FIELDS:
        for offset in range(field.offset, field.offset + field.size):
            assert offset not in owner, (field.key, owner.get(offset))
            owner[offset] = field.key
    assert all(offset < 0xC8 for offset in owner)
    for locked in (0x01, 0x03, 0x34, 0x36, 0x53, 0xA8, 0xB0, 0xBA, 0xC4):
        assert locked not in owner
    headers = _headers(rom)
    assert sum(map(progress_level, headers)) == PROGRESS_LEVELS
    assert sum(map(time_record_slots, headers)) == TIME_RECORDS


def test_new_level_fields_round_trip_into_the_rom(rom: RomImage) -> None:
    session = EditSession(rom)
    session.set_level_field(5, "course_height", 812.5)
    session.set_level_field(5, "ai_skill", (0, 1, 2, 3, 4, 0, 1, 2, 3, 4))
    session.set_level_field(5, "frame_caps", (2, 3, 4, 4))
    session.set_level_field(5, "wave_power", 300)
    session.set_level_field(5, "hud_flags", 1)
    session.set_level_field(5, "void_colour", (10, 20, 30))
    session.set_level_field(5, "voice_limit", 20)
    raw = session.current_asset(HEADERS, 5)
    assert struct.unpack_from(">f", raw, 8)[0] == 812.5 and raw[0xBC] == 1 and raw[0xB4:0xB7] == bytes((10, 20, 30))
    data = session.build_rom()
    sections = _sections(data)
    assert _entry(sections, HEADERS, 5) == raw
    before = _sections(rom.data)
    assert [i for i, (a, b) in enumerate(zip(before, sections)) if a != b] == [int(HEADERS)]
    while session.can_undo:
        session.undo()
    assert session.build_rom() == rom.data


def test_save_budgets_refuse_overflow_and_warn_on_layout_changes(rom: RomImage) -> None:
    session = EditSession(rom)
    with pytest.raises(EditError, match="progress save"):
        session.set_level_field(12, "race_type", 64)  # a hub becoming a battle needs a 35th progress slot
    narrow = next(i for i, raw in enumerate(_headers(rom)) if raw[0x4C] == 0 and time_record_slots(raw) < 3)
    with pytest.raises(EditError, match="time-record"):
        session.set_level_field(narrow, "available_vehicles", 7)  # every race/vehicle record slot is taken
    # Free a progress slot, then the hub may become a battle.
    battles = [i for i, raw in enumerate(_headers(rom)) if raw[0x4C] == 64]
    session.set_level_field(battles[0], "race_type", 6)
    session.set_level_field(12, "race_type", 64)
    warnings = session.export_report().warnings
    assert any("progress-save" in w for w in warnings)
    headers = tuple(session.current_asset(HEADERS, i) for i in range(rom.count(HEADERS)))
    assert save_layout(headers)[0] != save_layout(_headers(rom))[0]


def test_type_world_boss_sky_and_reference_rules(rom: RomImage) -> None:
    session = EditSession(rom)
    with pytest.raises(EditError, match="MISC 67"):
        session.set_level_field(4, "race_type", 8)
    with pytest.raises(EditError, match="world"):
        session.set_level_field(5, "world", 0)
    with pytest.raises(EditError, match="flat sky"):
        session.set_level_field(5, "sky_mode", -1)
    session.set_level_field(5, "flat_sky_texture", 63)
    session.set_level_field(5, "sky_mode", -1)
    with pytest.raises(EditError, match="outside"):
        session.set_level_field(5, "wave_texture", 0x8000 + 9999)
    with pytest.raises(EditError, match="0..9"):
        session.set_level_field(5, "ai_adv1", (10, 0, 0, 0, 0))
    users = [i for i, raw in enumerate(_headers(rom)) if struct.unpack_from(">i", raw, 0x74)[0] != -1]
    assert users
    cycles = list(struct.unpack_from(">7i", rom.read_asset(HEADERS, users[0]), 0x74))
    cycles[0] = -1
    with pytest.raises(EditError, match="cannot be removed"):
        session.set_level_field(users[0], "colour_cycles", tuple(cycles))
    session.set_level_field(5, "colour_cycles", (57, -1, -1, -1, -1, -1, -1))
    with pytest.raises(EditError):
        session.set_level_field(5, "colour_cycles", (40, -1, -1, -1, -1, -1, -1))
    assert session.level_header(5).raw_data[0x49] == 0xFF


def test_ai_preset_labels_follow_the_game_order() -> None:
    field = next(f for f in LEVEL_FIELDS if f.key == "ai_adv1")
    assert field.description.index("race won") < field.description.index("silver coins won")


# AI behaviour presets -------------------------------------------------------

def test_ai_presets_layout_and_edits(rom: RomImage) -> None:
    assert rom.count(AssetType.AI_BEHAVIOUR) == 10
    for index in range(10):
        raw = rom.read_asset(AssetType.AI_BEHAVIOUR, index)
        schema = schema_for(AssetType.AI_BEHAVIOUR, index)
        assert schema is AI_SCHEMA and len(raw) == 24 and not schema.problems(raw, raw)
        assert schema.records(raw) == 4
    nine = rom.read_asset(AssetType.AI_BEHAVIOUR, 9)
    assert AI_SCHEMA.header_value(nine, "rear") == 7 and AI_SCHEMA.header_value(nine, "lead") == 10
    session = EditSession(rom)
    raw = session.original_asset(AssetType.AI_BEHAVIOUR, 3)
    edited = AI_SCHEMA.with_value(AI_SCHEMA.with_header(raw, "lead", 6.5), 2, "max", 90)
    session.set_section_entry(AssetType.AI_BEHAVIOUR, 3, edited)
    out = _entry(_sections(session.build_rom()), AssetType.AI_BEHAVIOUR, 3)
    assert out == edited and out[8:16] == raw[8:16]
    for bad in (lambda r: AI_SCHEMA.with_header(r, "rear", -25), lambda r: AI_SCHEMA.with_value(r, 0, "min", 101),
                lambda r: AI_SCHEMA.with_value(r, 0, "min_step", -1)):
        with pytest.raises(ValueError):
            bad(raw)
    nan = bytearray(raw)
    struct.pack_into(">f", nan, 0, float("nan"))
    with pytest.raises(EditError):
        session.set_section_entry(AssetType.AI_BEHAVIOUR, 3, bytes(nan))


# Object headers -------------------------------------------------------------

def _named(rom: RomImage, name: str) -> tuple[int, bytes]:
    session = EditSession(rom)
    index = next(d.header_id for d in session.database.definitions if d.name == name)
    return index, rom.read_asset(AssetType.OBJECTS, index)


def test_stock_headers_pass_and_fields_are_grouped(rom: RomImage, resources: ObjectResources) -> None:
    for index in range(rom.count(AssetType.OBJECTS)):
        raw = rom.read_asset(AssetType.OBJECTS, index)
        validate_definition(raw, raw, resources)
        for field in all_fields(raw):
            assert field_group(field) != "Other", field.key
    _, car = _named(rom, "diddycar")
    assert car[0x57] and len([f for f in array_fields(car) if f.key.endswith("_behaviour")]) == car[0x57]


def test_object_header_edits_and_refusals(rom: RomImage, resources: ObjectResources) -> None:
    _, car = _named(rom, "diddycar")
    ok = {"misc_0": 40, "misc_1": 52, "cull_radius": 250, "flag_hidden": 1, "shadow_group": 1,
          "shadow_high": 40, "uv_u": 5, "particle_0_descriptor": 3, "water_speed": 8192}
    for key, value in ok.items():
        edited = edit_definition(car, key, value)
        validate_definition(car, edited, resources)
        assert field_for(car, key).read(edited) == value
    refused = {"misc_0": 51, "flag_no_mp": 1, "flag_no_tt": 1, "shadow_low": 50, "shadow_texture": 0x7FFF,
               "uv_model": 255}
    for key, value in refused.items():
        with pytest.raises(ValueError):
            validate_definition(car, edit_definition(car, key, value), resources)
    unknown = bytearray(car)
    unknown[0x31] ^= 0x04  # flag 0x04 has no known reader
    with pytest.raises(ValueError, match="protected"):
        validate_definition(car, bytes(unknown), resources)
    assert FLAG_MASK & 0x04 == 0
    for count in (0x55, 0x56, 0x57, 0x5A):  # array counts never change
        raw = bytearray(car)
        raw[count] ^= 1
        with pytest.raises(ValueError):
            validate_definition(car, bytes(raw), resources)


def test_object_header_edit_reaches_the_rom(rom: RomImage) -> None:
    index, car = _named(rom, "diddycar")
    session = EditSession(rom)
    edited = edit_definition(edit_definition(car, "misc_0", 40), "particle_0_descriptor", 3)
    session._replace_asset((AssetType.OBJECTS, index), edited, "test")
    out = _entry(_sections(session.build_rom()), AssetType.OBJECTS, index)
    assert out == edited and out[0x5C] == 40


# Object entries -------------------------------------------------------------

def test_ai_node_and_info_point_labels(rom: RomImage) -> None:
    labels = PARAMETER_LABELS[16]
    assert {"unk8", "elevation", "padF", "nodeID"} <= labels.keys() and 52 in PARAMETER_LABELS
    session = EditSession(rom)
    node = next(o for m in range(rom.count(AssetType.LEVEL_OBJECT_MAPS)) for o in session.original_map(m).objects
                if o.definition.behavior_id == 16)
    assert not entry_limits.entry_errors(node)
