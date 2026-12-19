"""Door rotation, shared door/trigger/balloon IDs, AI-node IDs and checkpoint-set warnings."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.core import entry_limits
from src.core.editing import EditError, EditSession
from src.core.placement import rotated_entries
from src.core.rom import RomImage


@pytest.fixture(scope='module')
def rom() -> RomImage:
    paths = list(Path.cwd().glob('*.z64'))
    if not paths:
        pytest.skip('Original local Rev1 ROM absent')
    return RomImage.from_file(paths[0])


@pytest.fixture
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def first(session: EditSession, behavior: int):
    for map_id in range(138):
        for obj in session.current_map(map_id).objects:
            if obj.definition.behavior_id == behavior:
                return obj
    pytest.skip(f'No stock behaviour {behavior}')


def test_rotating_a_door_turns_its_absolute_open_angle(session: EditSession) -> None:
    door = first(session, entry_limits.BHV_DOOR)
    closed, opened = door.value('closedRotation'), door.value('openRotation')
    entries = rotated_entries((door,), 1, 90)
    session.apply_entries(entries, 'Rotate door')
    after = session.object(door.key)
    assert after.value('closedRotation') == (closed + 16) % 256
    assert after.value('openRotation') & 0x3F == (opened + 16) & 0x3F
    assert after.value('openRotation') & ~0x3F & 0xFF == opened & ~0x3F & 0xFF


@pytest.mark.parametrize('behavior,field', [(14, 'doorID'), (55, 'index'), (77, 'balloonID')])
def test_shared_slot_ids_are_limited_to_the_games_16_entry_table(session: EditSession, behavior: int, field: str) -> None:
    obj = first(session, behavior)
    for bad in (16, 100, -2):
        with pytest.raises(EditError, match='16-slot table'):
            session.set_parameter(obj.key, field, bad)
    assert session.set_parameter(obj.key, field, 15) or obj.value(field) == 15
    session.set_parameter(obj.key, field, -1)
    assert session.object(obj.key).value(field) == -1
    with pytest.raises(EditError):
        session.set_raw_byte(obj.key, entry_limits.SHARED_SLOT_FIELDS[behavior][1], 0x40)


def test_weapon_balloon_type_is_limited_to_its_models(session: EditSession) -> None:
    balloon = first(session, entry_limits.BHV_WEAPON_BALLOON)
    limit = entry_limits.balloon_type_limit(balloon)
    session.set_parameter(balloon.key, 'balloonType', limit)
    with pytest.raises(EditError, match='balloonType'):
        session.set_parameter(balloon.key, 'balloonType', limit + 1)


def test_duplicated_doors_get_an_unused_id_and_duplicates_warn(session: EditSession) -> None:
    door = first(session, entry_limits.BHV_DOOR)
    maps = session._level_maps_for(door.map_id)
    used = {entry_limits.shared_slot(o) for m in maps for o in session.current_map(m).objects}
    clone = session.duplicate_objects((door.key,))[0]
    value = session.object(clone).value('doorID')
    assert 0 <= value < 16 and value not in used
    assert not any('share door/trigger/balloon ID' in w for w in session.export_report().warnings)
    session.set_parameter(clone, 'doorID', door.value('doorID'))
    report = session.export_report()
    assert report.can_export
    assert any('share door/trigger/balloon ID' in w for w in report.warnings)


def test_deleting_every_checkpoint_warns_about_the_empty_set(session: EditSession) -> None:
    header = session.level_header(5)
    maps = [m for m in (header.object_map_id, header.secondary_object_map_id) if m >= 0]
    keys = tuple(obj.key for m in maps for obj in session.current_map(m).objects if obj.definition.behavior_id == 13)
    assert keys
    session.delete_objects(keys)
    report = session.export_report()
    assert report.can_export
    assert any('Level 5' in w and 'no longer has any main checkpoints' in w for w in report.warnings)
    assert 'warning(s)' in report.summary and 'WARNING:' in report.to_text()


def test_ai_node_overflow_is_an_export_error() -> None:
    class Definition:
        behavior_id = entry_limits.BHV_AINODE
        name = 'AiNode'

    class Node:
        definition = Definition()

        def __init__(self, node_id: int) -> None:
            self.node_id = node_id

        def value(self, name: str, default=None):
            return self.node_id if name == 'nodeID' else default

    errors, _ = entry_limits.level_issues(Node(i % 128) for i in range(129))
    assert errors and 'ainode_update' in errors[0]
    assert entry_limits.level_issues(Node(i) for i in range(128))[0] == ()
    assert entry_limits.level_issues([Node(200)] * 300)[0] == ()


def test_delete_warnings_name_id_links(session: EditSession) -> None:
    from src.core.structure import known_incoming
    switch = first(session, 39)
    objects = session.current_map(switch.map_id).objects
    bridges = [o for o in objects if o.definition.behavior_id == 38 and o.value('unkA') == switch.value('unk8')]
    if bridges:
        assert any('bridge timer' in line for line in known_incoming(objects, switch))
    key = first(session, 64)
    doors = [o for m in range(138) for o in session.current_map(m).objects
             if o.definition.behavior_id == 14 and o.value('keyID') == key.value('keyID') & 0xF]
    assert doors
    assert any('uses key' in line for line in known_incoming((*doors, key), key))
    door = first(session, entry_limits.BHV_DOOR)
    clone = session.duplicate_objects((door.key,))[0]
    session.set_parameter(clone, 'doorID', door.value('doorID'))
    objects = session.current_map(door.map_id).objects
    assert any('shares door/trigger/balloon ID' in line for line in known_incoming(objects, session.object(door.key)))


def test_preview_yaw_units_follow_the_game(session: EditSession) -> None:
    import math
    for behavior, turn in ((79, 256), (43, 65536), (47, 64), (14, 64)):
        obj = next((o for m in range(138) for o in session.current_map(m).objects
                    if o.definition.behavior_id == behavior and o.value('angleY', None) is not None), None)
        if obj is not None:
            assert obj.yaw == pytest.approx(obj.value('angleY') * math.tau / turn)


def test_undo_history_drops_oldest_steps_beyond_its_budget(session: EditSession) -> None:
    door = first(session, entry_limits.BHV_DOOR)
    session.history_budget = 1
    for value in (3, 4, 5):
        session.set_parameter(door.key, 'doorID', value)
    assert session.can_undo
    session.undo()
    assert not session.can_undo
    assert session.object(door.key).value('doorID') == 4
    session.history_budget = 1 << 30
    session.redo()
    assert session.object(door.key).value('doorID') == 5 and session.history_bytes > 0
