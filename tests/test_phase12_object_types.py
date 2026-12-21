"""Phase 12: new object types (copied headers under unused object IDs) and new object models."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from src.core import object_types
from src.core.editing import EditError, EditSession
from src.core.global_objects import edit_definition, plan_global_objects
from src.core.object_models import ObjectLibrary
from src.core.objects import load_object_database
from src.core.project_io import load_project
from src.core.rom import LUT_END, LUT_START, AssetType, RomImage, parse_asset_lut

OBJECTS, MODELS, TABLE = AssetType.OBJECTS, AssetType.OBJECT_MODELS, AssetType.LEVEL_OBJECT_TRANSLATION_TABLE
COIN = 126          # Billboard banana-behaviour header placed in many courses.
PIRATE_SHIP = 69    # 3D header with one static model (331) placed in a course.
FIRST_FREE_ID = 301  # Lowest object ID the stock table leaves unmapped.


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def reload(raw: bytes) -> RomImage:
    return RomImage(raw, 'z64', parse_asset_lut(raw, LUT_START, LUT_END))


def changed_sections(before: RomImage, after: RomImage) -> list[int]:
    return [int(s) for s in AssetType if before.section(s) != after.section(s)]


def base(rom: RomImage) -> Path:
    assert rom.source_path is not None
    return Path(rom.source_path).resolve()


def save_and_load(session: EditSession, rom: RomImage, tmp_path: Path) -> EditSession:
    path = tmp_path / 'p.dkrproj'
    path.write_text(json.dumps(session.project_document()))
    return load_project(EditSession, path, base_path=base(rom))


def test_translation_helpers() -> None:
    stock = struct.pack('>512h', *([0] * 300 + [object_types.UNMAPPED] * 212))
    table = list(struct.unpack('>512h', stock))
    table[300] = 304
    object_types.validate_translation(stock, object_types.write_translation(table), 304)
    object_types.check_object_types(stock, object_types.write_translation(table), 304, 305)
    with pytest.raises(ValueError, match='needs exactly one'):
        object_types.check_object_types(stock, stock, 304, 305)
    table[301] = 304
    with pytest.raises(ValueError, match='more than one'):
        object_types.validate_translation(stock, object_types.write_translation(table), 304)
    table[301], table[5] = object_types.UNMAPPED, 304
    with pytest.raises(ValueError, match='original object'):
        object_types.validate_translation(stock, object_types.write_translation(table), 304)
    table[5], table[300] = 0, 7
    with pytest.raises(ValueError, match='new object type'):
        object_types.validate_translation(stock, object_types.write_translation(table), 304)
    with pytest.raises(ValueError):
        object_types.with_name(bytes(0x78), 'x' * 16)
    with pytest.raises(ValueError):
        object_types.with_name(bytes(0x78), 'caf\u00e9')
    assert object_types.header_name(object_types.with_name(bytes(0x78), 'Fizz')) == 'Fizz'
    ids = struct.pack('>4h', 0, 2, 5, 0) + bytes(8)
    extended = object_types.extend_animation_ids(ids, 2, 2)
    assert struct.unpack_from('>5h', extended) == (0, 2, 5, 5, 5) and len(extended) % 16 == 0


def test_add_object_type_exports_three_sections_and_undoes(session: EditSession, rom: RomImage) -> None:
    object_id = session.add_object_type(COIN, 'GoldBanana')
    header = rom.count(OBJECTS)
    assert object_id == FIRST_FREE_ID and session.object_header_count == header + 1
    assert session.database.resolve(object_id).name == 'GoldBanana'
    assert session.database.resolve(object_id).behavior_id == session.database.definitions[COIN].behavior_id
    assert session.object_type_source(header) == COIN and session.object_type_id(header) == object_id
    assert len(session.free_object_ids()) == 207
    out = reload(session.build_rom())
    assert changed_sections(rom, out) == [33, 34, 35]
    database = load_object_database(out)
    assert out.count(OBJECTS) == header + 1 and database.translation[object_id] == header
    # The copy is the source header byte for byte except the name and 8-byte padding.
    copy, source = out.read_asset(OBJECTS, header), rom.read_asset(OBJECTS, COIN)
    assert object_types.compare_base(source, copy) == copy
    session.undo()
    assert session.object_header_count == header and session.object_translation[object_id] == object_types.UNMAPPED
    assert session.build_rom() == rom.data
    session.redo()
    assert session.database.resolve(object_id).name == 'GoldBanana'


def test_object_type_edits_follow_source_rules(session: EditSession) -> None:
    session.add_object_type(COIN, 'BigBanana')
    header = session.object_header_count - 1
    raw = session.current_asset(OBJECTS, header)
    assert session.set_object_type(header, edit_definition(raw, 'scale', 2.5))
    assert session.database.definitions[header].scale == 2.5
    behaviour = bytearray(raw)
    behaviour[0x54] ^= 1
    with pytest.raises(EditError, match='protected'):
        session.set_object_type(header, bytes(behaviour))
    with pytest.raises(EditError, match='size'):
        session.set_object_type(header, raw + bytes(8))
    with pytest.raises(EditError, match='15'):
        session.rename_object_type(header, 'A' * 16)
    assert session.rename_object_type(header, 'Huge banana')
    assert session.database.definitions[header].name == 'Huge banana'
    # The shared-properties plan accepts new types alongside stock headers.
    draft = edit_definition(session.current_asset(OBJECTS, header), 'scale', 3.0)
    plan = plan_global_objects(session, {header: draft})
    assert any(d.section == 34 and d.index == header for d in plan.report.assets)
    session.apply_global_objects(plan)
    assert session.database.definitions[header].scale == 3.0


def test_free_ids_and_limits(session: EditSession) -> None:
    with pytest.raises(EditError, match='in use'):
        session.add_object_type(COIN, 'Taken', 0)
    with pytest.raises(EditError, match='1 to 15'):
        session.add_object_type(COIN, '')
    chosen = session.free_object_ids()[5]
    assert session.add_object_type(COIN, 'Chosen', chosen) == chosen
    with pytest.raises(EditError, match='in use'):
        session.add_object_type(COIN, 'Again', chosen)
    # A copy of a new type copies its current bytes but keeps the stock source.
    session.add_object_type(session.object_header_count - 1, 'Chosen2')
    assert session.object_type_source(session.object_header_count - 1) == COIN
    with pytest.raises(EditError, match='No object types'):
        EditSession(session.rom).remove_last_object_type()


def test_placed_type_cannot_be_removed_and_catalog_uses_source_template(session: EditSession) -> None:
    object_id = session.add_object_type(COIN, 'GoldBanana')
    template = next(t for t in session.object_catalog if t.object_id == object_id)
    stock = next(t for t in session.object_catalog if session.database.translation[t.object_id] == COIN)
    assert (template.map_id, template.entry_index) == (stock.map_id, stock.entry_index) and template.map_id is not None
    raw = template.raw(session)
    assert raw[0] | ((raw[1] & 0x80) << 1) == object_id  # 9-bit ID: bit 8 lives in the size byte.
    key = session.add_object(template.map_id, template, (0, 0, 0))
    assert session.object(key).object_id == object_id
    with pytest.raises(EditError, match='places this type'):
        session.remove_last_object_type()
    out = reload(session.build_rom())
    from src.core.objects import load_object_map
    placed = load_object_map(out, template.map_id, load_object_database(out))
    assert any(obj.object_id == object_id and obj.definition.name == 'GoldBanana' for obj in placed.objects)
    session.delete_objects((key,))
    assert session.remove_last_object_type()


def test_project_round_trip_and_version_gate(session: EditSession, rom: RomImage, tmp_path: Path) -> None:
    session.add_object_type(COIN, 'GoldBanana')
    session.add_object_type(PIRATE_SHIP, 'GhostShip', 450)
    header = session.object_header_count - 1
    session.set_object_type(header, edit_definition(session.current_asset(OBJECTS, header), 'scale', 0.5))
    document = session.project_document()
    assert document['version'] == 19 and [r['object_id'] for r in document['object_types']] == [FIRST_FREE_ID, 450]
    loaded = save_and_load(session, rom, tmp_path)
    assert loaded.build_rom() == session.build_rom() and loaded._signature() == session._signature()
    document['version'] = 18
    path = tmp_path / 'old.dkrproj'
    path.write_text(json.dumps(document))
    with pytest.raises(EditError, match='version 19'):
        load_project(EditSession, path, base_path=base(rom))
    document['version'] = 19
    document['object_types'][0]['object_id'] = 0
    path.write_text(json.dumps(document))
    with pytest.raises(EditError, match='in use'):
        load_project(EditSession, path, base_path=base(rom))


def test_new_model_exports_clip_less_row_and_round_trips(session: EditSession, rom: RomImage, tmp_path: Path) -> None:
    source_model = session.database.definitions[PIRATE_SHIP].model_ids[0]
    model = session.add_object_model(source_model)
    stock = rom.count(MODELS)
    assert model == stock and session.object_model_source(model) == source_model
    assert session.current_asset(MODELS, model) == session.original_asset(MODELS, source_model)
    session.add_object_type(PIRATE_SHIP, 'GhostShip')
    header = session.object_header_count - 1
    raw = bytearray(session.current_asset(OBJECTS, header))
    struct.pack_into('>i', raw, struct.unpack_from('>I', raw, 0x10)[0], model)
    session.set_object_type(header, bytes(raw))
    with pytest.raises(EditError, match='uses model'):
        session.remove_last_object_model()
    out = reload(session.build_rom())
    assert changed_sections(rom, out) == [28, 29, 30, 33, 34, 35]
    library = ObjectLibrary(out)
    assert out.count(MODELS) == stock + 1 and library.clip_count(model) == 0
    assert library.model(model).mesh.vertex_count == ObjectLibrary(rom).model(source_model).mesh.vertex_count
    assert load_object_database(out).definitions[header].model_ids == (model,)
    loaded = save_and_load(session, rom, tmp_path)
    assert loaded.build_rom() == session.build_rom()
    for _ in range(3):
        session.undo()
    assert session.object_model_count == stock and session.build_rom() == rom.data


def test_animated_model_copies_take_their_clips(session: EditSession, rom: RomImage) -> None:
    # Phase 13 allows animated copies: the original clips come along as new clips.
    library = ObjectLibrary(rom)
    animated = next(i for i in range(rom.count(MODELS)) if library.clip_count(i))
    copy = session.add_object_model(animated)
    assert session.clip_count(copy) == library.clip_count(animated)
    assert session.clip_raw(copy, 0) == library.clip(animated, 0).raw_data
    session.remove_last_object_model()
    assert not session.clips_relaid
    with pytest.raises(EditError, match='No object models'):
        session.remove_last_object_model()


def test_global_objects_window_and_dialog(session: EditSession) -> None:
    from PySide6.QtWidgets import QApplication
    from src.ui.global_objects import GlobalObjectsDialog
    from src.ui.object_type_dialog import NewObjectTypeDialog
    app = QApplication.instance() or QApplication([])
    dialog = NewObjectTypeDialog(session, 179)
    name, object_id = dialog.chosen
    assert name == 'PolyGoldBaloon2' and object_id == FIRST_FREE_ID and dialog.create_button.isEnabled()
    dialog.name.setText('')
    assert not dialog.create_button.isEnabled()
    dialog.deleteLater()
    window = GlobalObjectsDialog(session, COIN)
    assert window.new_type.isEnabled() and not window.rename_type.isEnabled() and not window.remove_type.isEnabled()
    session.add_object_type(COIN, 'GoldBanana')
    window.current = session.object_header_count - 1
    window.reload()
    assert window.rename_type.isEnabled() and window.remove_type.isEnabled()
    assert 'copied from Coin' in window.caption.text()
    window._remove_type()
    assert session.object_header_count == session.rom.count(OBJECTS)
    window.deleteLater()
    app.processEvents()


def test_opening_a_project_draws_new_models(session: EditSession, rom: RomImage, tmp_path: Path) -> None:
    """Opening a project must not keep the model library built for the plain ROM (Phase 12 regression)."""
    from PySide6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    model = session.add_object_model(session.database.definitions[PIRATE_SHIP].model_ids[0])
    session.add_object_type(163, 'LeaningTower')  # Lighthouse scenery: drawn as a 3D model.
    header = session.object_header_count - 1
    raw = bytearray(session.current_asset(OBJECTS, header))
    struct.pack_into('>i', raw, struct.unpack_from('>I', raw, 0x10)[0], model)
    session.set_object_type(header, bytes(raw))
    template = next(t for t in session.object_catalog if t.object_id == session.object_type_id(header))
    map_id = session.level_header(5).object_map_id
    session.add_object(map_id, template, (-1150, 30, -7050))
    session.selected_level = 5
    path = tmp_path / 'p.dkrproj'
    path.write_text(json.dumps(session.project_document(5)))
    window = MainWindow()
    try:
        assert window.load_rom(base(rom), show_errors=False)
        window.level_panel.select_level(5)
        app.processEvents()
        assert window.load_project(path, show_errors=False)
        app.processEvents()
        assert any(i.model_id == model for i in window.viewport.model_instances)
    finally:
        window.edit_session = None
        window.viewport._timer.stop()
        window.viewport.cleanup()
        window.deleteLater()
        app.processEvents()
