"""Phase 4: declarative data schemas and the Game Data window."""
from __future__ import annotations

from pathlib import Path
import struct

import pytest
from PySide6.QtWidgets import QApplication

from src.core.data_schema import (SECTION_DESCRIPTIONS, Field, Schema, make_validator, register_schema,
                                  schema_for, section_title, unregister_schema)
from src.core.editing import EditError, EditSession
from src.core.rom import AssetType, RomImage
from src.core.section_writer import SectionSpec, register, unregister
from tests.test_section_writer import without_misc_layouts


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _schema(count: int | None = None) -> Schema:
    return Schema(AssetType.MISC, 0, "Test table", 4, (
        Field("speed", "Speed", 0, "s16", minimum=-100, maximum=100, note="Test speed", source="test.c"),
        Field("mode", "Mode", 2, "u8", enum=((0, "Off"), (1, "On"), (7, "Seven"))),
        Field("half", "Half", 3, "u8", scale=0.5, maximum=50, unit="m"),
    ), count=count, labels=lambda i: f"Row {i}")


@pytest.fixture
def misc_writer():
    with without_misc_layouts():
        register(SectionSpec(AssetType.MISC, "fixed", "Misc table", "objects.c", validate=make_validator(AssetType.MISC)))
        register_schema(_schema())
        yield


def test_fields_convert_check_and_preserve_other_bytes() -> None:
    schema = _schema()
    raw = struct.pack(">hBB", 5, 1, 10) * 3
    assert schema.records(raw) == 3 and schema.label(2) == "Row 2"
    assert schema.value(raw, 1, "speed") == 5 and schema.text(raw, 1, "mode") == "On"
    assert schema.value(raw, 0, "half") == 5.0 and schema.field("half").shown_range == (0, 50)
    edited = schema.with_value(raw, 1, "speed", "-42")
    assert edited[:4] == raw[:4] and edited[8:] == raw[8:] and schema.value(edited, 1, "speed") == -42
    assert schema.value(schema.with_value(raw, 0, "mode", "Seven"), 0, "mode") == 7
    assert schema.value(schema.with_value(raw, 0, "half", 12.5), 0, "half") == 12.5
    for key, value in (("speed", 101), ("speed", "abc"), ("mode", 3), ("half", 12.25), ("half", 51)):
        with pytest.raises(ValueError):
            schema.with_value(raw, 0, key, value)
    with pytest.raises(ValueError):
        schema.with_value(raw, 3, "speed", 1)
    with pytest.raises(ValueError, match="expected 4"):
        _schema(count=4).records(raw)
    assert "Unknown (3)" == Field("m", "M", 0, "u8", enum=((0, "A"),)).text(b"\x03")


def test_floats_store_the_value_the_game_reads() -> None:
    field = Field("f", "F", 0, "f32", minimum=0)
    raw = field.write(bytes(4), "0.1")
    assert field.read(raw) == struct.unpack(">f", struct.pack(">f", 0.1))[0]
    for bad in ("nan", "inf", -1):
        with pytest.raises(ValueError):
            field.write(raw, bad)


def test_bad_layouts_are_refused() -> None:
    with pytest.raises(ValueError, match="overlaps"):
        Schema(AssetType.MISC, 0, "x", 4, (Field("a", "A", 0, "u16"), Field("b", "B", 1, "u8")))
    with pytest.raises(ValueError, match="past"):
        Schema(AssetType.MISC, 0, "x", 2, (Field("a", "A", 1, "u16"),))
    with pytest.raises(ValueError):
        Field("a", "A", 0, "u8", enum=((300, "big"),))
    with pytest.raises(ValueError):
        Field("a", "A", 0, "u64")
    with pytest.raises(ValueError):
        Field("a", "A", 0, "u8", reference="nonsense")


def test_validator_refuses_changed_values_only(rom: RomImage, misc_writer) -> None:
    session = EditSession(rom)
    original = session.original_asset(AssetType.MISC, 0)
    schema = schema_for(AssetType.MISC, 0)
    assert schema is not None
    # Values the original already stores are never refused, even outside the schema.
    assert session.set_section_entry(AssetType.MISC, 0, schema.with_value(original, 0, "speed", 7))
    bad = bytearray(session.current_asset(AssetType.MISC, 0))
    struct.pack_into(">h", bad, 4, 1000)
    if bytes(bad) != session.current_asset(AssetType.MISC, 0):
        with pytest.raises(EditError, match="Speed"):
            session.set_section_entry(AssetType.MISC, 0, bytes(bad))
    # Entries without a layout cannot change at all.
    other = bytearray(session.original_asset(AssetType.MISC, 1))
    other[0] ^= 1
    with pytest.raises(EditError, match="no known layout"):
        session.set_section_entry(AssetType.MISC, 1, bytes(other))


def test_section_titles_and_descriptions() -> None:
    assert section_title(AssetType.HUD_ELEMENT_IDS) == "HUD element IDs"
    assert section_title(AssetType.TTGHOSTS) == "T.T. ghosts"
    assert section_title(AssetType.TEXTURES_3D) == "Textures 3D"
    assert AssetType.MISC in SECTION_DESCRIPTIONS


def test_window_lists_every_data_section_read_only(app, rom: RomImage) -> None:
    from src.ui.data_editor import GameDataWindow, hex_dump
    session = EditSession(rom)
    window = GameDataWindow(session)
    names = [window.tree.topLevelItem(i).text(0) for i in range(window.tree.topLevelItemCount())]
    # Plain index tables are browsed through the section they index; the other
    # table formats (text, audio, ghosts) are shown as their own sections.
    assert len(names) == 34 and names[0].startswith("00  AI behaviour")
    assert not any(name.startswith(("16 ", "01 ", "40 ")) for name in names)
    assert any(name.startswith("38  Audio table") for name in names)
    window.select_entry(AssetType.LEVEL_MODELS, 3)
    assert window.pages.currentWidget() is window.hex and window.hex.toPlainText().startswith("000000")
    assert "View only" in window.caption.text() and not window.revert.isEnabled()
    window.select_entry(AssetType.JAPANESE_FONTS)
    assert window.hex.toPlainText() == hex_dump(rom.section(AssetType.JAPANESE_FONTS))
    window.search.setText("particle")
    visible = [window.tree.topLevelItem(i).text(0) for i in range(window.tree.topLevelItemCount())
               if not window.tree.topLevelItem(i).isHidden()]
    assert visible and all("article" in name for name in visible)
    assert hex_dump(bytes(70000)).endswith("more bytes not shown")
    window.close()


def test_window_edits_schema_tables_with_undo(app, rom: RomImage, misc_writer) -> None:
    from src.ui.data_editor import GameDataWindow
    session = EditSession(rom)
    window = GameDataWindow(session)
    changed: list[bool] = []
    window.data_changed.connect(lambda: changed.append(True))
    window.select_entry(AssetType.MISC, 0)
    assert window.pages.currentWidget() is window.table_page and window.schema is not None
    assert window.table.rowCount() == 3 and window.table.columnCount() == 3
    assert window.table.verticalHeaderItem(1).text() == "Row 1"
    assert window.commit_cell(1, 0, "12")
    assert changed and session.can_undo and window.revert.isEnabled()
    assert window.schema.value(session.current_asset(AssetType.MISC, 0), 1, "speed") == 12
    assert window.table.item(1, 0).text() == "12" and window.table.item(1, 0).font().bold()
    assert not window.commit_cell(1, 0, "999") and "Not changed" in window.status.text()
    session.undo()
    window.refresh()
    assert window.table.item(1, 0).text() == window.schema.text(session.original_asset(AssetType.MISC, 0), 1, "speed")
    session.redo()
    window.refresh()
    window._revert()
    assert session.current_asset(AssetType.MISC, 0) == session.original_asset(AssetType.MISC, 0)
    window.close()
