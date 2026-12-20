"""Phase 4: shared table rebuilds, generic data-section writers, v16 projects and ROM growth."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct

from contextlib import contextmanager

import pytest

from src.core.editing import EditError, EditSession, n64_checksums
from src.core.patches import apply_bps, apply_generated_xdelta, encode_bps, encode_xdelta
from src.core.rom import INDEX_TABLES, LUT_END, LUT_START, AssetError, AssetTable, AssetType, RomImage, parse_asset_lut
from src.core.section_writer import (ROM_SIZES, SECTION_SPECS, SectionSpec, rebuild_indexed, register,
                                     required_rom_size, unregister)

MIB = 1024 * 1024


STAND_IN_SECTIONS = (AssetType.MISC, AssetType.PARTICLES, AssetType.WEATHER_PARTICLES)


@contextmanager
def without_misc_layouts(sections: tuple[AssetType, ...] = STAND_IN_SECTIONS):
    """Take the real writers and layouts of these sections out while a test installs stand-ins."""
    from src.core.data_schema import SCHEMAS
    specs = {section: SECTION_SPECS.pop(section) for section in sections if section in SECTION_SPECS}
    layouts = {key: value for key, value in SCHEMAS.items() if key[0] in sections}
    for key in layouts:
        del SCHEMAS[key]
    try:
        yield
    finally:
        for section in sections:
            SECTION_SPECS.pop(section, None)
        for key in [k for k in SCHEMAS if k[0] in sections]:
            del SCHEMAS[key]
        SCHEMAS.update(layouts)
        SECTION_SPECS.update(specs)


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


def _even_first_byte(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
    if raw and raw[0] % 2:
        raise ValueError("first byte must be even")


@pytest.fixture
def specs():
    """Temporary writers; the real ones arrive with each section's phase."""
    made = (SectionSpec(AssetType.MISC, "fixed", "Misc table", "objects.c get_misc_asset", validate=_even_first_byte),
            SectionSpec(AssetType.PARTICLES, "indexed", "Particle", "particles.h", max_appends=4,
                        validate_append=lambda s, i, o, r: None),
            SectionSpec(AssetType.WEATHER_PARTICLES, "record", "Weather particles", "weather.c"))
    with without_misc_layouts():
        for spec in made:
            register(spec)
        yield made
        for spec in made:
            unregister(spec.section)


def _sections(data: bytes) -> list[bytes]:
    return [data[s.start:s.end] for s in parse_asset_lut(data, LUT_START, LUT_END)]


def _entry(sections: list[bytes], section: AssetType, index: int, unit: int = 1) -> bytes:
    table = AssetTable.parse(sections[int(INDEX_TABLES[section])], len(sections[int(section)]) // unit)
    span = table.span(index)
    return sections[int(section)][span.start * unit:span.end * unit]


def test_every_plain_table_rebuilds_to_identical_bytes(rom: RomImage) -> None:
    for section, table_section in INDEX_TABLES.items():
        unit = 4 if section == AssetType.MISC else 1
        table, data = rom.section(table_section), rom.section(section)
        assert rebuild_indexed(table, data, {}, unit=unit, align_data=16) == (table, data)


def test_rebuild_keeps_other_entries_tails_and_terminators(rom: RomImage) -> None:
    table, data = rom.section(AssetType.PARTICLES_TABLE), rom.section(AssetType.PARTICLES)
    new_table, new_data = rebuild_indexed(table, data, {3: b"\x01" * 40}, (b"\x02" * 24,), align_data=16)
    old, new = AssetTable.parse(table, len(data)), AssetTable.parse(new_table, len(new_data))
    assert len(new) == len(old) + 1 and len(new_table) % 16 == 0 and len(new_data) % 16 == 0
    for index in range(len(old)):
        expected = b"\x01" * 40 if index == 3 else data[old.span(index).start:old.span(index).end]
        assert new_data[new.span(index).start:new.span(index).end] == expected
    assert new_data[new.span(len(old)).start:new.span(len(old)).end] == b"\x02" * 24
    assert struct.unpack_from(">I", new_table, 4 * len(new.offsets))[0] == 0xFFFFFFFF
    with pytest.raises(AssetError):
        rebuild_indexed(table, data, {len(old): b""})
    misc_table, misc = rom.section(AssetType.MISC_TABLE), rom.section(AssetType.MISC)
    with pytest.raises(AssetError, match="units"):
        rebuild_indexed(misc_table, misc, {0: b"\x00" * 6}, unit=4)


def test_misc_spans_are_word_offsets(rom: RomImage) -> None:
    table = rom.index_table(AssetType.MISC)
    words = struct.unpack_from(">71I", rom.section(AssetType.MISC_TABLE))
    assert len(table) == 70 and table.offsets == tuple(4 * w for w in words)
    assert rom.read_asset(AssetType.MISC, 69) == rom.section(AssetType.MISC)[4 * words[69]:4 * words[70]]


def test_unregistered_sections_cannot_be_written(rom: RomImage) -> None:
    session = EditSession(rom)
    glyphs = rom.section(AssetType.JAPANESE_FONTS)  # never loaded by the USA game, so never editable
    with pytest.raises(EditError, match="not enabled"):
        session.set_section_entry(AssetType.JAPANESE_FONTS, 0, bytes(len(glyphs)))
    assert session.original_asset(AssetType.JAPANESE_FONTS, 0) == glyphs
    with pytest.raises(EditError):
        session.original_asset(AssetType.JAPANESE_FONTS, 1)


def test_spec_rules_are_checked_when_registered() -> None:
    with pytest.raises(ValueError):
        SectionSpec(AssetType.HUD_ELEMENT_IDS, "fixed", "x", "y")
    with pytest.raises(ValueError):
        SectionSpec(AssetType.MISC, "record", "x", "y")
    with pytest.raises(ValueError):
        SectionSpec(AssetType.MISC, "fixed", "x", "y", max_appends=1)


def test_fixed_entries_write_in_place_with_undo(rom: RomImage, specs) -> None:
    session = EditSession(rom)
    original = session.original_asset(AssetType.MISC, 3)
    edited = bytes([(original[0] + 2) & 0xFE]) + original[1:]
    assert session.set_section_entry(AssetType.MISC, 3, edited)
    with pytest.raises(EditError, match="even"):
        session.set_section_entry(AssetType.MISC, 3, b"\x01" + original[1:])
    with pytest.raises(EditError, match="size"):
        session.set_section_entry(AssetType.MISC, 3, original + bytes(4))
    report = session.export_report()
    assert report.can_export and report.growth_bytes == 0
    diff, = report.assets
    assert (diff.section, diff.index) == (15, 3) and diff.changes
    data = session.build_rom()
    sections = _sections(data)
    assert _entry(sections, AssetType.MISC, 3, 4) == edited
    for index, (a, b) in enumerate(zip(sections, _sections(rom.data))):
        assert a == b or index == 15
    session.undo()
    assert not session.dirty and session.build_rom() == rom.data
    session.redo()
    assert session.revert_section_entry(AssetType.MISC, 3) and session.build_rom() == rom.data


def test_indexed_entries_resize_and_append(rom: RomImage, specs) -> None:
    session = EditSession(rom)
    count = rom.count(AssetType.PARTICLES)
    longer = session.original_asset(AssetType.PARTICLES, 5) + bytes(8)
    session.set_section_entry(AssetType.PARTICLES, 5, longer)
    added = session.append_section_entry(AssetType.PARTICLES, b"\x07" * 24)
    assert added == count and session.section_count(AssetType.PARTICLES) == count + 1
    assert session.asset_source.count(AssetType.PARTICLES) == count + 1
    assert session.asset_source.read_asset(AssetType.PARTICLES, added) == b"\x07" * 24
    session.set_section_entry(AssetType.PARTICLES, added, b"\x08" * 24)
    data = session.build_rom()
    sections = _sections(data)
    assert _entry(sections, AssetType.PARTICLES, 5) == longer
    assert _entry(sections, AssetType.PARTICLES, count) == b"\x08" * 24
    for index in range(count):
        if index != 5:
            assert _entry(sections, AssetType.PARTICLES, index) == rom.read_asset(AssetType.PARTICLES, index)
    assert [d.name for d in session.export_report().assets] == ["Particle 5", f"Particle {count} (new)"]
    with pytest.raises(EditError, match="at most"):
        session.set_section_appends(AssetType.PARTICLES, (b"\x00" * 24,) * 5, "too many")
    while session.can_undo:
        session.undo()
    assert session.section_count(AssetType.PARTICLES) == count and session.build_rom() == rom.data


def test_record_sections_replace_the_whole_section(rom: RomImage, specs) -> None:
    session = EditSession(rom)
    original = rom.section(AssetType.WEATHER_PARTICLES)
    edited = bytes(len(original))
    session.set_section_entry(AssetType.WEATHER_PARTICLES, 0, edited)
    assert session.asset_source.section(AssetType.WEATHER_PARTICLES) == edited
    with pytest.raises(EditError):
        session.set_section_entry(AssetType.WEATHER_PARTICLES, 1, edited)
    sections = _sections(session.build_rom())
    assert sections[19] == edited and sections[:19] == _sections(rom.data)[:19]


def test_v16_projects_round_trip_and_refuse_bad_records(rom: RomImage, specs, tmp_path: Path) -> None:
    session = EditSession(rom)
    misc = bytearray(session.original_asset(AssetType.MISC, 2))
    misc[-1] ^= 0xFF
    session.set_section_entry(AssetType.MISC, 2, bytes(misc))
    session.append_section_entry(AssetType.PARTICLES, b"\x05" * 24)
    session.set_rom_size(16 * MIB)
    path = session.save_project(tmp_path / "v16.dkrproj")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["version"] == 16 and document["rom_size"] == 16 * MIB
    assert document["section_edits"][0]["section"] == 15 and not document["asset_edits"]
    loaded = EditSession.load_project(path, base_path=rom.source_path)
    assert loaded.project_document() == session.project_document()
    assert loaded.build_rom() == session.build_rom() and not loaded.dirty and not loaded.can_undo

    def refused(change) -> None:
        bad = json.loads(json.dumps(document))
        change(bad)
        target = tmp_path / "bad.dkrproj"
        target.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(EditError):
            EditSession.load_project(target, base_path=rom.source_path)

    refused(lambda d: d.update(version=15))
    refused(lambda d: d["section_edits"][0].update(base_sha1="0" * 40))
    refused(lambda d: d["section_edits"][0].update(section=17))
    refused(lambda d: d["section_edits"].append(dict(d["section_edits"][0])))
    refused(lambda d: d["section_edits"][0].update(data="zz"))
    refused(lambda d: d.update(rom_size=20 * MIB))
    refused(lambda d: d["section_appends"][0].update(entries=["00" * 24] * 5))
    refused(lambda d: d["section_appends"][0].update(section=15))


def test_growing_the_rom_only_adds_padding(rom: RomImage) -> None:
    session = EditSession(rom)
    assert session.set_rom_size(16 * MIB) and session.dirty
    data = session.build_rom()
    assert len(data) == 16 * MIB and data[:len(rom.data)] == rom.data
    assert set(data[len(rom.data):]) == {0xFF}
    assert struct.unpack_from(">2I", data, 0x10) == n64_checksums(data)
    report = session.export_report()
    assert report.grown and report.remaining_bytes == 471088 + 4 * MIB and "12 MiB → 16 MiB" in report.to_text()
    with pytest.raises(EditError):
        session.set_rom_size(20 * MIB)
    session.set_rom_size(len(rom.data))
    assert not session.dirty and session.build_rom() == rom.data


def test_edits_that_do_not_fit_ask_for_a_bigger_rom(rom: RomImage) -> None:
    big = SectionSpec(AssetType.PARTICLES, "indexed", "Particle", "particles.h", max_appends=1,
                      validate_append=lambda s, i, o, r: None)
    with without_misc_layouts((AssetType.PARTICLES,)):
        register(big)
        session = EditSession(rom)
        session.append_section_entry(AssetType.PARTICLES, bytes(2 * MIB))
        report = session.export_report()
        assert not report.can_export and report.needs_growth and report.required_rom_bytes == 16 * MIB
        assert "ROM Size" in report.to_text()
        with pytest.raises(EditError):
            session.build_rom()
        session.set_rom_size(16 * MIB)
        report = session.export_report()
        assert report.can_export and not report.needs_growth
        data = session.build_rom()
        assert len(data) == 16 * MIB and struct.unpack_from(">2I", data, 0x10) == n64_checksums(data)
        sections = _sections(data)
        assert _entry(sections, AssetType.PARTICLES, rom.count(AssetType.PARTICLES)) == bytes(2 * MIB)
        for index in range(50):
            if index not in (40, 41):
                assert sections[index] == _sections(rom.data)[index]
        for encode, apply in ((encode_bps, apply_bps), (encode_xdelta, apply_generated_xdelta)):
            patch = encode(rom.data, data)
            assert apply(rom.data, patch) == data and len(patch) < MIB


def test_required_sizes() -> None:
    assert ROM_SIZES == (12 * MIB, 16 * MIB, 32 * MIB)
    assert required_rom_size(12 * MIB, 12 * MIB) == 12 * MIB
    assert required_rom_size(12 * MIB + 1, 12 * MIB) == 16 * MIB
    assert required_rom_size(33 * MIB, 12 * MIB) is None
