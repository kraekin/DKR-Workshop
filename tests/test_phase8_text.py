"""Phase 8: menu text, game text (textboxes and subtitles) and font metrics."""
from __future__ import annotations

from pathlib import Path
import struct

import pytest

from src.core import fonts, game_text, menu_text
from src.core.editing import EditError, EditSession
from src.core.rom import AssetType, RomImage
from src.core.section_writer import SECTION_SPECS, SectionSpec
from tests.test_section_writer import _sections

MENU, GAME, FONTS = AssetType.MENU_TEXT, AssetType.GAME_TEXT, AssetType.FONTS


@pytest.fixture(scope="module")
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob("*.z64")))


# Block sections ---------------------------------------------------------------------------------

def test_block_sections_need_split_and_join_and_cannot_grow() -> None:
    with pytest.raises(ValueError):
        SectionSpec(MENU, "blocks", "x", "y")
    with pytest.raises(ValueError):
        SectionSpec(MENU, "blocks", "x", "y", table=AssetType.MENU_TEXT_TABLE, split=menu_text.split,
                    join=menu_text.join, max_appends=1, validate_append=lambda *a: None)
    assert SECTION_SPECS[MENU].kind == SECTION_SPECS[GAME].kind == "blocks"


def test_stock_text_sections_split_and_rebuild_unchanged(rom: RomImage) -> None:
    for module, section, table in ((menu_text, MENU, AssetType.MENU_TEXT_TABLE), (game_text, GAME, AssetType.GAME_TEXT_TABLE)):
        assert module.join(rom.section(table), rom.section(section), {}) == (rom.section(table), rom.section(section))
    session = EditSession(rom)
    assert session.stored_count(MENU) == 4 and session.stored_count(GAME) == 340
    assert not session.dirty and session.build_rom() == rom.data


# Menu text --------------------------------------------------------------------------------------

def test_menu_blocks_are_canonical_and_named(rom: RomImage) -> None:
    session = EditSession(rom)
    for language in menu_text.EDITABLE:
        block = session.original_asset(MENU, language)
        strings = menu_text.parse_block(block)
        assert len(strings) == 192 and menu_text.build_block(strings) == block and strings[63] is None
    english = menu_text.parse_block(session.original_asset(MENU, 0))
    assert english[5] == b"RETURN" and menu_text.label(5) == "5 RETURN" and menu_text.label(190) == "190"


def test_menu_string_edits_follow_the_game_rules(rom: RomImage) -> None:
    session = EditSession(rom)
    english = session.original_asset(MENU, 0)
    assert session.set_section_entry(MENU, 0, menu_text.with_string(english, 5, "GO BACK"))
    with pytest.raises(ValueError, match="no string"):
        menu_text.with_string(english, 63, "X")
    with pytest.raises(ValueError, match="ASCII"):
        menu_text.with_string(english, 5, "RETOUR\u00e9")
    with pytest.raises(EditError, match="digit"):
        session.set_section_entry(MENU, 0, menu_text.with_string(english, 7, "MUSIC TEST"))
    with pytest.raises(EditError, match="space"):
        session.set_section_entry(MENU, 0, menu_text.with_string(english, 5, ""))
    with pytest.raises(EditError, match="5,120"):
        block = english
        for string in range(20):
            block = menu_text.with_string(block, string, "X" * 100)
        session.set_section_entry(MENU, 0, block)
    with pytest.raises(EditError, match="Japanese"):
        session.set_section_entry(MENU, 3, session.original_asset(MENU, 3) + bytes(8))
    gap = bytearray(english)
    struct.pack_into(">I", gap, 63 * 4, struct.unpack_from(">I", english, 62 * 4)[0])
    with pytest.raises(EditError):
        session.set_section_entry(MENU, 0, bytes(gap))


def test_menu_text_exports_and_survives_a_project(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    english = menu_text.with_string(session.original_asset(MENU, 0), 5, "GO BACK TO THE PREVIOUS MENU")
    french = menu_text.with_string(session.original_asset(MENU, 1), 5, "ARRIERE")
    session.set_section_entry(MENU, 0, english)
    session.set_section_entry(MENU, 1, french)
    data = session.build_rom()
    sections = _sections(data)
    table, text = sections[int(AssetType.MENU_TEXT_TABLE)], sections[int(MENU)]
    blocks = menu_text.split(table, text)
    assert blocks[0] == english and blocks[1] == french and blocks[2:] == tuple(session.original_asset(MENU, i) for i in (2, 3))
    assert struct.unpack_from(">I", table, 0)[0] == 192 and struct.unpack_from(">i", table, 24)[0] == -1
    assert len(text) % 16 == 0
    for section in range(50):
        if section not in (8, 9):
            assert sections[section] == _sections(rom.data)[section]
    report = session.export_report().to_text()
    assert "5 RETURN: 'RETURN' → 'GO BACK TO THE PREVIOUS MENU'" in report
    loaded = EditSession.load_project(session.save_project(tmp_path / "menu.dkrproj"), base_path=rom.source_path)
    assert loaded.build_rom() == data


# Game text --------------------------------------------------------------------------------------

def test_every_stock_entry_reads_as_a_script(rom: RomImage) -> None:
    session = EditSession(rom)
    table = rom.section(AssetType.GAME_TEXT_TABLE)
    subtitles = sum(game_text.is_subtitle(table, i) for i in range(255))
    assert subtitles > 50
    for index in range(255):
        raw = session.original_asset(GAME, index)
        subtitle = game_text.is_subtitle(table, index)
        script = game_text.script(raw, subtitle)
        assert game_text.from_script(raw, script, subtitle) == raw
        parsed = game_text.parse_subtitle_script(script) if subtitle else game_text.parse_textbox_script(script)
        rebuilt = game_text.encode_subtitles(parsed) if subtitle else game_text.encode_textbox(parsed)
        canonical = game_text.encode_subtitles(game_text.decode_subtitles(raw)) if subtitle else \
            game_text.encode_textbox(game_text.decode_textbox(raw))
        # Some stock entries keep leftover bytes after their end marker; the game never reads them.
        assert rebuilt == canonical and raw.startswith(canonical.rstrip(b"\0"))
    door = game_text.script(session.original_asset(GAME, 42), False)
    assert door.splitlines()[:2] == ["[box 40 30 270 200]", "[align centre]"] and "YOU NEED ~ " in door


def test_textbox_edits_are_checked_and_exported(rom: RomImage, tmp_path: Path) -> None:
    session = EditSession(rom)
    original = session.original_asset(GAME, 42)
    script = game_text.script(original, False).replace("GOOD LUCK!", "GOOD LUCK, HAVE FUN AND DRIVE SAFELY!")
    edited = game_text.from_script(original, script + "\n[page]\nSECOND PAGE", False)
    assert len(edited) > len(original) and session.set_section_entry(GAME, 42, edited)
    for bad, message in (("[font 2]\nHI", "not loaded"), ("[input off]\nHI", "timer"), ("[timer 200]\nHI", "0-127"),
                         ("[box 100 30 90 200]\nHI", "edges"), ("[gap 10]", "at least one line")):
        with pytest.raises(EditError, match=message):
            session.set_section_entry(GAME, 42, game_text.from_script(original, bad, False))
    with pytest.raises(ValueError, match="unknown command"):
        game_text.parse_textbox_script("[wobble 3]")
    with pytest.raises(EditError, match="952"):
        session.set_section_entry(GAME, 42, game_text.from_script(original, "\n".join(["A" * 60] * 16), False))
    with pytest.raises(EditError, match="Japanese"):
        session.set_section_entry(GAME, 255 + 42, original)
    data = session.build_rom()
    sections = _sections(data)
    entries = game_text.split(sections[int(AssetType.GAME_TEXT_TABLE)], sections[int(GAME)])
    assert entries[42] == edited and entries[43] == session.original_asset(GAME, 43)
    assert entries[84] == session.original_asset(GAME, 84)
    words = struct.unpack(">342I", sections[int(AssetType.GAME_TEXT_TABLE)][:342 * 4])
    assert words[84] & game_text.SUBTITLE_FLAG and not words[42] & game_text.SUBTITLE_FLAG and words[341] == 0xFFFFFFFF
    report = session.export_report().to_text()
    assert "+ GOOD LUCK, HAVE FUN AND DRIVE SAFELY!" in report and "- GOOD LUCK!" in report
    loaded = EditSession.load_project(session.save_project(tmp_path / "text.dkrproj"), base_path=rom.source_path)
    assert loaded.build_rom() == data


def test_subtitle_edits_are_checked(rom: RomImage) -> None:
    session = EditSession(rom)
    original = session.original_asset(GAME, 84)
    script = game_text.script(original, True)
    edited = game_text.from_script(original, script.replace("Now you can PICK me!", "Now pick me, if you dare!"), True)
    assert session.set_section_entry(GAME, 84, edited)
    lines = game_text.decode_subtitles(edited)
    assert [r.text for r in lines] == [b"You have beaten all my times!", b"Now pick me, if you dare!"]
    assert lines[0].header == game_text.decode_subtitles(original)[0].header
    three = "[screen font 1 1.5s]\nONE\n[line font 1 1.5s]\nTWO\n[line font 1 1.5s]\nTHREE"
    with pytest.raises(EditError, match="two lines"):
        session.set_section_entry(GAME, 84, game_text.from_script(original, three, True))
    with pytest.raises(EditError, match="Font 3"):
        session.set_section_entry(GAME, 84, game_text.from_script(original, "[screen font 3]\nHI", True))
    with pytest.raises(ValueError, match="no text"):
        game_text.parse_subtitle_script("[screen font 1]")
    shown = game_text.parse_subtitle_script("[screen colour 255 0 0 opacity 200 font 1 left 2.5s]\nRED")[0]
    assert shown.header == bytes((1, 255, 0, 0, 200, 1, 0, 25))


def test_text_warnings_point_at_missing_glyphs_and_wide_lines(rom: RomImage) -> None:
    session = EditSession(rom)
    original = session.original_asset(GAME, 42)
    wide = game_text.from_script(original, "[box 40 30 120 200]\nTHIS LINE IS FAR TOO WIDE FOR ITS BOX\nA {CURLY} LINE", False)
    found = " ".join(game_text.warnings(session, 42, wide))
    assert "wider than" in found and "FunFont has no '{}'" in found


# Fonts ------------------------------------------------------------------------------------------

def test_stock_fonts_parse_and_measure(rom: RomImage) -> None:
    session = EditSession(rom)
    raw = rom.section(FONTS)
    fonts.validate(session, 0, raw, raw)
    parsed = fonts.parse_fonts(raw)
    assert [f.name for f in parsed] == list(fonts.FONT_NAMES)
    assert parsed[0].textures == (89, 90, 91, 92, 93, 94) and parsed[2].has("A") and not parsed[2].has("1")
    assert fonts.SCHEMA.records(raw) == 4 * 96 and fonts.SCHEMA.label(33) == "FunFont 'A'"
    names = session.name_fonts
    assert parsed[0].width("HELLO WORLD") == names[0].width("HELLO WORLD")


def test_font_edits_are_checked_and_reach_course_name_checks(rom: RomImage) -> None:
    session = EditSession(rom)
    raw = rom.section(FONTS)
    a = 33  # FunFont 'A'
    wider = fonts.SCHEMA.with_value(raw, a, "advance", 20)
    assert session.set_section_entry(FONTS, 0, wider)
    assert session.name_fonts[0].width("A") == 20
    with pytest.raises(EditError, match="runs off"):
        session.set_section_entry(FONTS, 0, fonts.SCHEMA.with_value(raw, a, "u", 250))
    with pytest.raises(EditError, match="beyond"):
        session.set_section_entry(FONTS, 0, fonts.SCHEMA.with_value(raw, a, "slot", 9))
    renamed = bytearray(raw)
    renamed[4] ^= 1
    with pytest.raises(EditError, match="only metrics"):
        session.set_section_entry(FONTS, 0, bytes(renamed))
    line = fonts.SCHEMA.with_header(raw, "line_0", "20")
    assert session.set_section_entry(FONTS, 0, line)
    assert "FunFont: Line height: 16 → 20" in "\n".join(fonts.describe(0, raw, line))
    assert _sections(session.build_rom())[int(FONTS)] == line


# Window -----------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_window_edits_menu_and_game_text(app, rom: RomImage) -> None:
    from src.ui.data_editor import GameDataWindow
    session = EditSession(rom)
    window = GameDataWindow(session)
    window.select_entry(MENU, 0)
    assert window.pages.currentWidget() is window.menu_page and window.menu_page.table.rowCount() == 192
    assert window.commit_menu_string(5, "BACK")
    assert menu_text.parse_block(session.current_asset(MENU, 0))[5] == b"BACK"
    assert not window.commit_menu_string(7, "NO NUMBER") and "Not changed" in window.status.text()
    window.select_entry(MENU, 3)
    assert not window.menu_page.editable
    window.select_entry(GAME, 46)
    page = window.text_page
    assert window.pages.currentWidget() is page and page.page.count() == 2 and not page.apply_button.isEnabled()
    page.script.setPlainText(page.script.toPlainText().replace("PRESS A", "PRESS THE A BUTTON"))
    assert page.apply_button.isEnabled()
    page.apply_button.click()
    assert b"PRESS THE A BUTTON" in session.current_asset(GAME, 46)
    assert not window.apply_game_text("[font 7]\nHI") and "Not changed" in window.status.text()
    window.select_entry(GAME, 84)
    assert window.text_page.subtitle and window.text_page.page.count() == 2
    window.select_entry(GAME, 300)
    assert window.text_page.script.isReadOnly()
    window.close()
