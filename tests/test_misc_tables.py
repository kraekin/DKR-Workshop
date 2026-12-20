"""Phase 5: MISC section (15/16) layouts, magic codes and the Game Data window pages."""
from __future__ import annotations

from pathlib import Path
import json
import re
import struct

import pytest

from src.core import magic_codes, misc_tables
from src.core.data_schema import format_initials, format_time, parse_initials, parse_time, schema_for
from src.core.editing import EditError, EditSession
from src.core.rom import AssetType, RomImage
from src.core.rom import AssetTable
from src.core.section_writer import SECTION_SPECS
from tests.test_section_writer import _entry, _sections

MISC = AssetType.MISC
DECOMP = Path("research/Diddy-Kong-Racing")


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


def _misc(data: bytes, index: int) -> bytes:
    return _entry(_sections(data), MISC, index, 4)


def _misc_offsets(data: bytes) -> tuple[int, ...]:
    sections = _sections(data)
    return AssetTable.parse(sections[int(AssetType.MISC_TABLE)], len(sections[int(MISC)]) // 4).offsets


def test_every_entry_has_a_title_and_stock_data_passes(rom: RomImage) -> None:
    assert MISC in SECTION_SPECS and SECTION_SPECS[MISC].kind == "fixed"
    assert sorted(misc_tables.TITLES) == list(range(70))
    covered = 0
    for index in range(70):
        raw = rom.read_asset(MISC, index)
        if index == magic_codes.ENTRY:
            assert not magic_codes.problems(raw, raw)
            continue
        schema = schema_for(MISC, index)
        assert schema is not None, index
        assert not schema.problems(raw, raw), index
        count = schema.records(raw)
        assert count > 0
        for record in range(count):
            for field in schema.fields:
                schema.text(raw, record, field.key)  # every stored value converts for display
            assert schema.label(record, raw)
        covered += 1
    assert covered == 69


def test_layouts_fit_their_entries_and_fields_do_not_overlap(rom: RomImage) -> None:
    sizes = {"u8": 1, "s8": 1, "u16": 2, "s16": 2, "u32": 4, "s32": 4, "f32": 4}
    for index in range(70):
        schema = schema_for(MISC, index)
        if schema is None:
            continue
        spans = sorted((f.offset, f.offset + sizes[f.kind]) for f in schema.fields)
        for (_, end), (start, _) in zip(spans, spans[1:]):
            assert end <= start, (index, spans)
        assert spans[-1][1] <= schema.record_size, index
        raw = rom.read_asset(MISC, index)
        last = max(schema.base(r, raw) for r in range(schema.records(raw)))
        assert last + schema.record_size <= len(raw) or schema.bases is not None, index


def test_decomp_cross_checks(rom: RomImage) -> None:
    raw = lambda i: rom.read_asset(MISC, i)  # noqa: E731
    # Acceleration curves are 16 floats; entry 33 starts at a plausible low speed.
    assert len(raw(34)) == 64 and 0 < struct.unpack(">f", raw(34)[:4])[0] < 1
    # Boost: 10 x 128-byte Object_Boost records; sprite/texture ids in range.
    boost = schema_for(MISC, 20)
    assert len(raw(20)) == 1280
    assert all(0 <= boost.value(raw(20), r, "sprite") < 193 for r in range(10))
    # Default records: u16[48][3][4]; ghost unlock times: u16[20].
    assert len(raw(23)) == 48 * 3 * 8 and len(raw(24)) == 40
    # Main track list: 20 levels then FF (objects.c:6904).
    assert raw(28)[20] == 0xFF and len(set(raw(28)[:20])) == 20
    tracks = [lvl for lvl in struct.unpack(">20b", raw(28)[:20])]
    assert tracks[:3] == [5, 3, 29]
    # Tracks menu: arena [4][5] is -1 and every trophy slot is level 34.
    menu = struct.unpack(">30b", raw(26)[:30])
    assert menu[29] == -1 and all(menu[r * 6 + 4] == 34 for r in range(5))
    # Hubs by world.
    assert list(struct.unpack(">6b", raw(27)[:6])) == [0, 12, 14, 24, 2, 35]
    # Title demos begin with the title level.
    assert raw(66)[0] == 23
    if (DECOMP / "include/structs.h").exists():
        text = (DECOMP / "include/structs.h").read_text(errors="replace")
        assert re.search(r"Object_Boost", text)


def test_level_lists_edit_in_place_and_refuse_bad_values(rom: RomImage) -> None:
    session = EditSession(rom)
    schema = schema_for(MISC, 26)
    original = session.original_asset(MISC, 26)
    edited = schema.with_value(original, 0, "c0", 3)  # Fossil Canyon as Dino Domain's first track
    session.set_section_entry(MISC, 26, edited)
    with pytest.raises(ValueError):
        schema.with_value(original, 0, "c0", 53)  # Tracks menu ids stop at 52
    with pytest.raises(ValueError):
        schema.with_value(original, 0, "c0", -1)  # only the arena column may be empty
    assert schema.value(schema.with_value(original, 3, "c5", -1), 3, "c5") == -1
    boss = schema_for(MISC, 67)
    raw = session.original_asset(MISC, 67)
    changed = bytearray(raw)
    changed[0] = 5
    with pytest.raises(EditError):
        session.set_section_entry(MISC, 67, bytes(changed))  # boss race levels are fixed
    session.set_section_entry(MISC, 67, boss.with_value(raw, 0, "scene", 44))
    data = session.build_rom()
    assert _misc(data, 26) == edited
    before, after = _sections(rom.data), _sections(data)
    assert [i for i, (a, b) in enumerate(zip(before, after)) if a != b] == [15]
    assert _misc_offsets(data) == _misc_offsets(rom.data)


def test_parsed_lists_keep_their_structure(rom: RomImage) -> None:
    for index, sequences in ((25, 10), (31, 15), (66, None), (69, None)):
        schema = schema_for(MISC, index)
        raw = rom.read_asset(MISC, index)
        bases = schema.bases(raw)
        assert bases and bases == tuple(schema.base(r, raw) for r in range(schema.records(raw)))
        broken = bytearray(raw)
        broken[bases[0]] = 0xFF  # turns the first record into a terminator
        assert schema.problems(bytes(broken), raw)
    credits = schema_for(MISC, 69)
    raw = rom.read_asset(MISC, 69)
    assert credits.records(raw) == 25
    edited = credits.with_value(raw, 3, "level", 5)
    assert not credits.problems(edited, raw) and credits.records(edited) == 25


def test_times_and_initials(rom: RomImage) -> None:
    assert format_time(10800) == "3:00.00" and parse_time("3:00.00") == 10800
    assert parse_time("1:07") == 67 * 60 and format_time(parse_time("0:27.36")) == "0:27.36"
    for bad in ("", "1:60.00", "abc", "-5"):
        with pytest.raises(ValueError):
            parse_time(bad)
    assert parse_initials("ABC") == 34 and format_initials(34) == "ABC"
    assert format_initials(parse_initials("DKR")) == "DKR"
    with pytest.raises(ValueError):
        parse_initials("AB1")
    session = EditSession(rom)
    records = schema_for(MISC, 23)
    raw = session.original_asset(MISC, 23)
    edited = records.with_value(raw, 15, "course", "1:20.50")
    edited = records.with_value(edited, 15, "course_by", "KAE")
    session.set_section_entry(MISC, 23, edited)
    out = _misc(session.build_rom(), 23)
    assert records.text(out, 15, "course") == "1:20.50" and records.text(out, 15, "course_by") == "KAE"
    ghost = schema_for(MISC, 24)
    assert ghost.text(rom.read_asset(MISC, 24), 0, "time") == "1:07.00"


def test_colour_cycles_and_footsteps_check_their_counts(rom: RomImage) -> None:
    session = EditSession(rom)
    cycle = schema_for(MISC, 58)
    raw = session.original_asset(MISC, 58)
    assert cycle.header_value(raw, "count") == 4
    with pytest.raises((ValueError, EditError)):
        session.set_section_entry(MISC, 58, cycle.with_header(raw, "count", 0))
    with pytest.raises((ValueError, EditError)):
        session.set_section_entry(MISC, 58, cycle.with_header(raw, "count", 99))
    red = cycle.with_value(raw, 0, "g", 200)
    session.set_section_entry(MISC, 58, red)
    assert cycle.value(session.current_asset(MISC, 58), 0, "g") == 200
    assert cycle.colours


def test_acceleration_curve_edits_round_trip(rom: RomImage) -> None:
    session = EditSession(rom)
    curve = schema_for(MISC, 34)
    raw = session.original_asset(MISC, 34)
    assert curve.plot and curve.plot_records == 13
    edited = curve.with_value(raw, 5, curve.plot[0], 0.5)
    session.set_section_entry(MISC, 34, edited)
    out = _misc(session.build_rom(), 34)
    assert curve.value(out, 5, curve.plot[0]) == pytest.approx(0.5)
    assert out[:20] == raw[:20] and out[24:] == raw[24:]
    with pytest.raises(ValueError):
        curve.with_value(raw, 5, curve.plot[0], "nan")


def test_magic_codes_decrypt_rebuild_and_edit(rom: RomImage) -> None:
    raw = rom.read_asset(MISC, magic_codes.ENTRY)
    assert magic_codes.crypt(magic_codes.crypt(raw)) == raw
    codes = magic_codes.parse(raw)
    assert len(codes) == len(magic_codes.EFFECTS) == 29
    assert codes[4].code == b"ARNOLD" and codes[6].code == b"JUKEBOX"
    assert magic_codes.build(codes, len(raw)) == raw
    edited = magic_codes.with_text(raw, 4, code="HUGEPALS", description="Huge Pals")
    assert not magic_codes.problems(raw, edited)
    parsed = magic_codes.parse(edited)
    assert parsed[4].code == b"HUGEPALS" and parsed[4].description == b"Huge Pals"
    assert parsed[5:] == codes[5:] and parsed[:4] == codes[:4]
    with pytest.raises(ValueError):
        magic_codes.with_text(raw, 4, code="abc1")
    try:
        duplicate = magic_codes.with_text(raw, 4, code="JUKEBOX")
    except ValueError:
        pass
    else:
        assert magic_codes.problems(raw, duplicate)
    with pytest.raises(ValueError):
        magic_codes.with_text(raw, 4, description="X" * (magic_codes.MAX_DESCRIPTION + 1))
    too_long = raw
    for slot in range(len(codes)):
        try:
            too_long = magic_codes.with_text(too_long, slot, description="Y" * magic_codes.MAX_DESCRIPTION)
        except ValueError:
            break
    else:
        pytest.fail("the strings should run out of space")
    session = EditSession(rom)
    session.set_section_entry(MISC, magic_codes.ENTRY, edited)
    out = session.build_rom()
    assert magic_codes.parse(_misc(out, magic_codes.ENTRY))[4].code == b"HUGEPALS"
    # The decryption length is the gap to entry 66, so the layout must not move.
    assert _misc_offsets(out) == _misc_offsets(rom.data)
    with pytest.raises(EditError):
        session.set_section_entry(MISC, magic_codes.ENTRY, magic_codes.crypt(b"\x00" * len(raw)))


def test_export_report_names_changed_fields(rom: RomImage) -> None:
    session = EditSession(rom)
    records = schema_for(MISC, 24)
    raw = session.original_asset(MISC, 24)
    session.set_section_entry(MISC, 24, records.with_value(raw, 0, "time", "1:00.00"))
    session.set_section_entry(MISC, magic_codes.ENTRY,
                              magic_codes.with_text(session.original_asset(MISC, 65), 6, code="MUSIC"))
    text = session.export_report().to_text()
    assert "Ancient Lake" in text and "1:07.00" in text and "1:00.00" in text
    assert "JUKEBOX" in text and "MUSIC" in text


def test_project_round_trip_with_misc_edits(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    schema = schema_for(MISC, 9)
    session.set_section_entry(MISC, 9, schema.with_value(session.original_asset(MISC, 9), 2, schema.fields[0].key, 1.5))
    session.set_section_entry(MISC, magic_codes.ENTRY,
                              magic_codes.with_text(session.original_asset(MISC, 65), 4, code="BIGHEADS"))
    path = session.save_project(tmp_path / "misc.dkrproj")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["version"] == 16 and len(document["section_edits"]) == 2
    loaded = EditSession.load_project(path, base_path=rom.source_path)
    assert loaded.build_rom() == session.build_rom()
    while session.can_undo:
        session.undo()
    assert session.build_rom() == rom.data


def test_game_data_window_misc_pages(rom: RomImage) -> None:
    from PySide6.QtWidgets import QApplication
    from src.ui.data_editor import GameDataWindow
    app = QApplication.instance() or QApplication([])
    session = EditSession(rom)
    window = GameDataWindow(session)
    window.select_entry(MISC, 65)
    assert window.pages.currentWidget() is window.codes_page and window.codes.rowCount() == 29
    assert window.commit_code(4, 2, "HUGEPALS")
    assert magic_codes.parse(session.current_asset(MISC, 65))[4].code == b"HUGEPALS"
    assert not window.commit_code(4, 2, "bad code") and "Not changed" in window.status.text()
    window.select_entry(MISC, 26)
    names = [name for _, name in window.choices(window.schema.field("c0"))]
    assert names[0].startswith("0: ") and all(not n.startswith("-1") for n in names)
    assert any(n.startswith("-1") for _, n in window.choices(window.schema.field("c5")))
    assert window.commit_cell(0, 0, names[3])
    assert window.schema.value(session.current_asset(MISC, 26), 0, "c0") == 3
    window.select_entry(MISC, 58)
    assert window.header_table.isVisibleTo(window) and window.table.columnCount() == 6
    assert window.commit_cell(0, 0, "3", header=True)
    assert not window.commit_cell(0, 0, "0", header=True)
    window.select_entry(MISC, 34)
    assert window.plot.isVisibleTo(window) and len(window.plot.values) == 13
    window.plot.point_moved.emit(2, 0.25)
    assert window.schema.value(session.current_asset(MISC, 34), 2, window.schema.plot[0]) == pytest.approx(0.25)
    window.select_entry(MISC, 67)
    assert not window.commit_cell(0, 0, "5")
    window.close()
    app.processEvents()
