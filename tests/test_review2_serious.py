"""The serious bugs of the second code review (2026-12-22). Every test failed before its fix."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.core import audio_edit, game_text, magic_codes, texture_editing
from src.core.editing import EditError, EditSession
from src.core.global_objects import edit_definition, plan_global_objects
from src.core.materials import MaterialEdit
from src.core.rom import AssetType, RomImage
from src.ui.audio_browser import AudioBrowser
from src.ui.data_editor import ROLE, GameDataWindow

OBJECTS, AI, MISC = AssetType.OBJECTS, AssetType.AI_BEHAVIOUR, AssetType.MISC


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def _reopens(session: EditSession, path: Path) -> None:
    assert session.export_report().can_export
    session.save_project(path)  # Refuses a project that would not open again.
    loaded = EditSession.load_project(path)
    assert loaded._signature() == session._signature() and loaded.build_rom() == session.build_rom()


# 1. Audio Browser ---------------------------------------------------------------------------------

def test_audio_values_are_stored_after_a_pause(session: EditSession) -> None:
    QApplication.instance() or QApplication([])
    browser = AudioBrowser(session, lambda: [])
    browser.show()
    browser.select(0, 10)
    volume = browser.song_fields.widgets['volume']
    volume.setValue(12)
    QTest.qWait(browser.song_fields.timer.interval() + 150)
    assert session.audio.song_settings[10].volume == 12 and volume.value() == 12
    session.undo()
    browser.refresh()
    QTest.qWait(browser.song_fields.timer.interval() + 150)
    assert volume.value() != 12 and not session.can_undo  # Showing a value is not an edit.
    browser.close()
    browser.shutdown()


# 2. Undo of object types --------------------------------------------------------------------------

def test_undo_restores_the_source_of_an_object_type(session: EditSession, rom: RomImage) -> None:
    session.add_object_type(42, 'A')
    header = session.object_header_count - 1
    session.set_object_type(header, edit_definition(session.current_asset(OBJECTS, header), 'scale', 2.0))
    first = session._signature()
    session.remove_last_object_type()
    session.add_object_type(113, 'B')
    last = session._signature()
    session.undo()
    session.undo()
    assert session.object_type_source(header) == 42 and session._signature() == first
    assert session.export_report().can_export
    while session.can_undo:
        session.undo()
    assert session.build_rom() == rom.data
    while session.can_redo:
        session.redo()
    assert session.object_type_source(header) == 113 and session._signature() == last


def test_a_refused_object_type_keeps_the_sources(session: EditSession, monkeypatch: pytest.MonkeyPatch) -> None:
    session.add_object_type(42, 'A')
    session.remove_last_object_type()
    before = dict(session._object_type_sources)

    def refuse() -> None:
        raise EditError('refused')
    monkeypatch.setattr(session, 'check_object_types', refuse)
    with pytest.raises(EditError, match='refused'):
        session.add_object_type(113, 'B')
    assert session._object_type_sources == before


# 3. Projects whose edits depend on each other -----------------------------------------------------

def test_moved_level_types_can_be_saved(session: EditSession, tmp_path: Path) -> None:
    session.set_level_field(33, 'race_type', 6)
    session.set_level_field(2, 'race_type', 0)
    _reopens(session, tmp_path / 'levels.dkrproj')


def test_a_course_name_with_a_new_glyph_can_be_saved(session: EditSession, tmp_path: Path) -> None:
    raw = bytearray(session.current_asset(AssetType.FONTS, 0))
    for number in range(len(session.name_fonts)):
        glyphs = 4 + number * 0x400 + 0x100
        mark, letter = glyphs + (ord('!') - 32) * 8, glyphs + (ord('A') - 32) * 8
        if raw[mark] == 255:
            raw[mark:mark + 8] = raw[letter:letter + 8]
    session.set_section_entry(AssetType.FONTS, 0, bytes(raw))
    session.set_course_names(5, {'english': 'LAKE!'})
    _reopens(session, tmp_path / 'names.dkrproj')


def test_a_header_that_relies_on_a_shorter_clip_list_can_be_saved(session: EditSession, tmp_path: Path) -> None:
    models = [d for d in session.database.definitions if d.model_type == 0 and len(d.model_ids) == 1]
    ones = [d for d in models if session.clip_count(d.model_ids[0]) == 1]
    two = next(d for d in models if session.clip_count(d.model_ids[0]) == 2)
    session.remove_clip(two.model_ids[0], 1)
    for one in ones:
        raw = edit_definition(session.current_asset(OBJECTS, one.header_id), 'model_0', two.model_ids[0])
        try:
            session.apply_global_objects(plan_global_objects(session, {one.header_id: raw}))
            break
        except ValueError:
            continue
    else:
        pytest.fail('No header can use the model')
    _reopens(session, tmp_path / 'clips.dkrproj')


def test_a_resized_texture_its_track_stopped_using_can_be_saved(session: EditSession, tmp_path: Path) -> None:
    section = AssetType.TEXTURES_3D
    assert len(session.texture_model_users(section, 0)) == 1  # Track 18, slot 16.
    session.edit_track_materials(18, (MaterialEdit('texture', (16,), 72),))
    raw = session.current_asset(section, 0)
    layout = texture_editing.layout_of(raw)
    small = replace(layout, width=layout.width // 2, height=layout.height // 2)
    session.rebuild_texture(section, 0, texture_editing.build_texture(
        small, tuple(frame[::2, ::2] for frame in texture_editing.decoded_frames(raw))))
    _reopens(session, tmp_path / 'texture.dkrproj')


def test_damaged_dependent_edits_are_still_refused(session: EditSession, tmp_path: Path) -> None:
    import json
    path = tmp_path / 'bad.dkrproj'
    session.set_level_field(33, 'race_type', 6)
    session.set_level_field(2, 'race_type', 0)
    session.save_project(path)
    document = json.loads(path.read_text(encoding='utf-8'))
    document['asset_edits'] = [row for row in document['asset_edits'] if row['index'] != 33]
    path.write_text(json.dumps(document), encoding='utf-8')
    with pytest.raises(EditError, match='progress save'):
        EditSession.load_project(path)


# 4. Sound effect pitch ----------------------------------------------------------------------------

def test_a_playing_effect_needs_a_pitch(session: EditSession) -> None:
    """sndp_handle_event divides the decay time by the pitch and stores it as a 32-bit integer (audiosfx.c:408)."""
    audio = session.audio
    index = next(i for i, row in enumerate(audio.effects)
                 if row.sound and audio.sounds[row.sound - 1].envelope.decay > 0)
    row = audio.effects[index]
    with pytest.raises(ValueError, match='pitch'):
        session.set_audio(audio_edit.set_effect(audio, index, replace(row, pitch=0)), 'Pitch')
    assert session.set_audio(audio_edit.set_effect(audio, index, replace(row, pitch=1)), 'Pitch')
    empty = next(i for i, r in enumerate(audio.effects) if not r.sound)
    session.set_audio(audio_edit.set_effect(session.audio, empty, replace(audio.effects[empty], pitch=0)), 'Empty')


# 5. Textboxes that never close --------------------------------------------------------------------

@pytest.mark.parametrize(('script', 'closes'), [
    ('[input off]\nHello\n[page]\n[timer 3]\nBye', False),
    ('[input off]\nHello\n[page]\n[input on]\n[timer 3]\nBye', False),
    ('[input off]\nHello', False),
    ('[input off]\n[timer 0]\nHello', False),
    ('[input off]\n[timer 3]\nHello', True),
    ('[timer 3]\n[input off]\nHello\n[page]\nBye', True),
    ('Hello\n[page]\n[input off]\n[timer 3]\nBye', True),
    ('[input off]\n[input on]\nHello', True),
    ('Hello\n[page]\nBye', True),
])
def test_every_textbox_page_can_close(session: EditSession, script: str, closes: bool) -> None:
    """The game was run on these scripts: it reads commands up to the shown page only (dialogue_challenge_loop)."""
    table = session.rom.section(AssetType.GAME_TEXT_TABLE)
    index = next(i for i in range(game_text.PER_LANGUAGE) if not game_text.is_subtitle(table, i))
    original = session.current_asset(AssetType.GAME_TEXT, index)
    raw = game_text.from_script(original, script, False)
    if closes:
        game_text.validate(session, index, original, raw)
    else:
        with pytest.raises(ValueError, match='never closes'):
            game_text.validate(session, index, original, raw)


# 6 and 7. Game Data cells -------------------------------------------------------------------------

@pytest.fixture()
def data(session: EditSession):
    app = QApplication.instance() or QApplication([])
    window = GameDataWindow(session)
    window.show()
    window.activateWindow()
    app.processEvents()
    yield window
    window.close()


def _click_entry(window: GameDataWindow, section: AssetType, index: int) -> None:
    tree = window.tree
    top = next(tree.topLevelItem(i) for i in range(tree.topLevelItemCount()) if tree.topLevelItem(i).data(0, ROLE)[0] == int(section))
    item = top.child(index)
    tree.scrollToItem(item)
    QApplication.processEvents()
    QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton,
                     pos=QPoint(tree.columnViewportPosition(0) + 10, tree.visualItemRect(item).center().y()))
    QTest.qWait(30)


def _type(table, row: int, column: int, text: str):
    table.setFocus()
    table.setCurrentCell(row, column)
    table.editItem(table.item(row, column))
    editor = QApplication.focusWidget()
    editor.selectAll()
    QTest.keyClicks(editor, text)
    return editor


def test_a_cell_edit_goes_to_the_entry_it_was_typed_in(data: GameDataWindow, session: EditSession) -> None:
    data.select_entry(AI, 0)
    before = session.current_asset(AI, 0), session.current_asset(AI, 1)
    _type(data.table, 0, 0, '11')
    _click_entry(data, AI, 1)
    assert data.index == 1 and session.current_asset(AI, 1) == before[1] and session.current_asset(AI, 0) != before[0]
    shown = [data.table.item(0, c).text() for c in range(data.table.columnCount())]
    session.undo()
    data.refresh()
    assert session.current_asset(AI, 0) == before[0]
    assert shown == [data.table.item(0, c).text() for c in range(data.table.columnCount())]


def test_a_refused_cell_edit_says_so_after_leaving_the_entry(data: GameDataWindow, session: EditSession) -> None:
    data.select_entry(AI, 0)
    _type(data.table, 0, 0, '99999')
    _click_entry(data, AI, 1)
    assert not session.can_undo and 'Not changed' in data.status.text()


def test_a_magic_code_is_kept_when_another_entry_is_clicked(data: GameDataWindow, session: EditSession) -> None:
    data.select_entry(MISC, magic_codes.ENTRY)
    _type(data.codes, 3, 2, 'ZZTOP')
    _click_entry(data, MISC, magic_codes.ENTRY - 1)
    assert magic_codes.parse(session.current_asset(MISC, magic_codes.ENTRY))[3].code == b'ZZTOP'


def test_tab_moves_to_the_next_cell_and_keeps_typing(data: GameDataWindow, session: EditSession) -> None:
    data.select_entry(AI, 0)
    table = data.table
    read = lambda: [[table.item(r, c).text() for c in range(table.columnCount())] for r in range(table.rowCount())]  # noqa: E731
    expected = read()
    editor = _type(table, 0, 0, '11')
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    QTest.qWait(30)
    assert (table.currentRow(), table.currentColumn()) == (0, 1)
    QTest.keyClicks(QApplication.focusWidget(), '22')
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Return)
    QTest.qWait(30)
    expected[0][:2] = ['11', '22']
    assert read() == expected and (table.currentRow(), table.currentColumn()) == (0, 1)


def test_tab_works_in_the_magic_code_table(data: GameDataWindow, session: EditSession) -> None:
    data.select_entry(MISC, magic_codes.ENTRY)
    editor = _type(data.codes, 3, 2, 'ZZTOP')
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    QTest.qWait(30)
    QTest.keyClicks(QApplication.focusWidget(), 'NEW NAME')
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Return)
    QTest.qWait(30)
    code = magic_codes.parse(session.current_asset(MISC, magic_codes.ENTRY))[3]
    assert (code.code, code.description) == (b'ZZTOP', b'NEW NAME')
