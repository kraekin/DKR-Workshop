"""Phase 9: T.T.'s staff ghosts."""
from __future__ import annotations

from dataclasses import replace
import json
import math
from pathlib import Path
import struct

import numpy as np
import pytest

from src.core import tt_ghosts as tt
from src.core.editing import EditError, EditSession
from src.core.project_io import load_project
from src.core.rom import LUT_END, LUT_START, AssetError, RomImage, parse_asset_lut

FOSSIL, ANCIENT_LAKE = 0, 2  # Rows of the ghost table.


@pytest.fixture(scope='module')
def rom() -> RomImage:
    return RomImage.from_file(next(Path.cwd().glob('*.z64')))


@pytest.fixture()
def session(rom: RomImage) -> EditSession:
    return EditSession(rom)


def reload(raw: bytes) -> RomImage:
    return RomImage(raw, 'z64', parse_asset_lut(raw, LUT_START, LUT_END))


def test_stock_ghosts_round_trip(rom: RomImage, session: EditSession) -> None:
    table, data = rom.section(tt.TABLE), rom.section(tt.GHOSTS)
    chunks = tt.split(table, data)
    assert len(chunks) == 20 and b"".join(chunks) == data
    assert all(tt.encode(tt.parse(raw), raw) == raw for raw in chunks)
    assert tt.join(table, data, dict(enumerate(chunks))) == (table, data)
    fossil = tt.parse(chunks[FOSSIL])
    assert (fossil.level, fossil.vehicle, fossil.character, fossil.time, len(fossil.nodes)) == (3, 0, 9, 5411, 207)
    assert tt.export_warnings(session) == ()
    assert session.build_rom() == rom.data


def test_playback_matches_the_game(session: EditSession) -> None:
    ghost = tt.session_ghosts(session)[FOSSIL]
    for node in (0, 1, 57):
        pose = tt.pose(ghost, node * 30)
        assert pose is not None and pose.position == pytest.approx(ghost.nodes[node][:3])
        assert round(pose.angles[0] * 0x10000 / math.tau) == ghost.nodes[node].yaw
    middle = tt.pose(ghost, 57 * 30 + 15)
    points = np.array([node[:3] for node in ghost.nodes[56:60]], float)
    assert middle is not None and middle.position == pytest.approx((-points[0] + 9 * points[1] + 9 * points[2] - points[3]) / 16)
    assert tt.pose(ghost, ghost.end_frame - 1) is not None and tt.pose(ghost, ghost.end_frame) is None
    assert len(tt.path_points(ghost)) == 205 * 6 + 1


def test_angles_turn_the_short_way() -> None:
    nodes = tuple(tt.GhostNode(i * 10, 0, 0, 0, 0, yaw) for i, yaw in enumerate((32000, -32000, -31000, -30000, -29000)))
    pose = tt.pose(tt.Ghost(5, 0, 9, 0, 60, nodes), 15)
    assert pose is not None and abs(abs(pose.angles[0]) - math.pi) < .05


def test_edited_ghost_is_exported_alone(rom: RomImage, session: EditSession, tmp_path: Path) -> None:
    before = tt.session_ghosts(session)
    faster = tt.retimed(before[FOSSIL], 5000)
    assert len(faster.nodes) == round(206 * 5000 / 5411) + 1
    assert tt.set_ghost(session, FOSSIL, faster, "Retime")
    project = tmp_path / 'ghost.dkrproj'
    session.save_project(project)
    raw = session.build_rom()
    assert load_project(EditSession, project, base_rom=rom).build_rom() == raw
    after = reload(raw)
    chunks = tt.split(after.section(tt.TABLE), after.section(tt.GHOSTS))
    assert tt.parse(chunks[FOSSIL]) == faster
    assert chunks[1:] == tt.split(rom.section(tt.TABLE), rom.section(tt.GHOSTS))[1:]
    assert after.section(tt.TABLE)[-8:] == rom.section(tt.TABLE)[-8:]
    assert any("Finish time: 1:30.18 → 1:23.33" in line for diff in session.export_report().assets for line in diff.changes)
    session.undo()
    assert session.build_rom() == rom.data
    session.redo()
    assert session.build_rom() == raw


def test_retimed_run_keeps_its_line(session: EditSession) -> None:
    ghost = tt.session_ghosts(session)[ANCIENT_LAKE]
    for time in (ghost.time // 2, ghost.time * 2):
        changed = tt.retimed(ghost, time)
        for share in (.1, .5, .9):
            a, b = tt.pose(ghost, ghost.time * share), tt.pose(changed, time * share)
            assert a is not None and b is not None and math.dist(a.position, b.position) < 60
    assert tt.retimed(ghost, 100, change_speed=False).nodes == ghost.nodes
    for time in (0, tt.MAX_TIME + 1):
        with pytest.raises(ValueError):
            tt.retimed(ghost, time)


def test_moving_a_node(session: EditSession) -> None:
    ghost = tt.session_ghosts(session)[FOSSIL]
    x, y, z = ghost.nodes[50][:3]
    alone = tt.moved(ghost, 50, (x + 100, y, z))
    assert alone.nodes[50][:3] == (x + 100, y, z)
    assert [i for i, (a, b) in enumerate(zip(ghost.nodes, alone.nodes)) if a[:3] != b[:3]] == [50]
    assert alone.nodes[49].yaw != ghost.nodes[49].yaw
    soft = tt.moved(ghost, 50, (x + 100, y, z), 3)
    shifts = [b.x - a.x for a, b in zip(ghost.nodes, soft.nodes)][46:55]
    assert shifts[4] == 100 and shifts[0] == shifts[8] == 0 and shifts == shifts[::-1] and shifts[1] < shifts[2] < shifts[3]
    assert tt.moved(ghost, 50, (x, y, z), 3) == ghost
    with pytest.raises(ValueError):
        tt.moved(ghost, 50, (40000, y, z))


def test_files_round_trip(session: EditSession) -> None:
    ghosts = tt.session_ghosts(session)
    for index, ghost in enumerate(ghosts):
        target = ghosts[index - 1]
        expected = replace(target, time=ghost.time, nodes=ghost.nodes)
        assert tt.from_json(tt.to_json(ghost), target) == expected
        assert tt.from_csv(tt.to_csv(ghost), target) == expected


@pytest.mark.parametrize('text', ['', '{', '[]', '{"format": "dkr-tt-ghost", "version": 1}',
                                  '{"format": "dkr-tt-ghost", "version": 1, "finish_frames": 9, "nodes": [[1, 2]]}',
                                  '{"format": "dkr-tt-ghost", "version": 1, "finish_frames": 9, "nodes": [[1, 2, 3, 4, 5, 99999]]}',
                                  '{"format": "dkr-tt-ghost", "version": 1, "finish_frames": 9, "nodes": [[1, 2, 3, 4, 5, 6]]}'])
def test_bad_files_are_refused(session: EditSession, text: str) -> None:
    ghost = tt.session_ghosts(session)[0]
    for reader in (tt.from_json, tt.from_csv):
        with pytest.raises(ValueError):
            reader(text, ghost)


def controller_pak(ghosts: list[tt.Ghost]) -> bytes:
    """A pak whose ghost file is spread over pages in reverse order."""
    content = bytearray(b"GHSS" + bytes(0xFC))
    for slot in range(7):
        if slot < len(ghosts):
            ghost = ghosts[slot]
            struct.pack_into(">BBh", content, 4 + slot * 4, ghost.level, ghost.vehicle, len(content))
            raw = bytearray(tt.encode(replace(ghost, character=2)))
            struct.pack_into(">h", raw, 0, tt._checksum(bytes(raw[:8 + len(ghost.nodes) * 12])))
            content += raw + bytes(0x1100 - len(raw))
        else:
            struct.pack_into(">BBh", content, 4 + slot * 4, 0xFF, 0, len(content))
    count = len(content) // 256
    pages = list(range(100, 100 - count, -1))
    pak = bytearray(0x8000)
    struct.pack_into(">H", pak, 3 * 256 + 32 + 6, pages[0])
    for index, page in enumerate(pages):
        struct.pack_into(">H", pak, 256 + page * 2, pages[index + 1] if index + 1 < count else 1)
        pak[page * 256:page * 256 + 256] = content[index * 256:index * 256 + 256]
    return bytes(pak)


def test_controller_pak_ghosts(session: EditSession) -> None:
    ghosts = [replace(g, character=2) for g in tt.session_ghosts(session)[:2]]
    pak = controller_pak(ghosts)
    assert tt.pak_ghosts(pak) == tuple(ghosts)
    assert tt.pak_ghosts(bytes(0x8000) + pak) == tuple(ghosts)
    assert tt.pak_ghosts(bytes(0x1040) + pak) == tuple(ghosts)
    for bad in (b"", bytes(100), bytes(0x8000), b"\xff" * 0x8000, b"\x05" * 0x8000):
        with pytest.raises(ValueError):
            tt.pak_ghosts(bad)
    damaged = bytearray(pak)
    damaged[100 * 256 - 100] ^= 1  # Inside the first ghost.
    assert tt.pak_ghosts(bytes(damaged)) == (ghosts[1],)


def test_damaged_data_is_refused(rom: RomImage, session: EditSession) -> None:
    table, data = rom.section(tt.TABLE), rom.section(tt.GHOSTS)
    for bad in (b"", table[:16], table[:12] + b"\xff\xff\xff\xf0" + table[16:]):
        with pytest.raises(AssetError):
            tt.split(bad, data)
    raw = session.current_asset(tt.GHOSTS, 0)
    for change in (raw[:4], raw[:-16], raw + bytes(16), b"\xff" + raw[1:], raw[:1] + b"\x03" + raw[2:],
                   raw[:4] + b"\x00\x00" + raw[6:], raw[:6] + b"\xff\xff" + raw[8:]):
        with pytest.raises((EditError, ValueError)):
            session.set_section_entry(tt.GHOSTS, 0, change)
    assert not session.can_undo


def test_warnings(session: EditSession) -> None:
    ghosts = tt.session_ghosts(session)
    tt.set_unlock_time(session, ghosts[0].level, ghosts[0].time)
    tt.set_ghost(session, 1, replace(ghosts[1], nodes=ghosts[1].nodes[:100]), "Shorten")
    tt.set_ghost(session, 3, replace(ghosts[3], level=ghosts[2].level), "Copy")
    level = next(g.level for g in ghosts[4:] if g.vehicle and session.level_header(g.level).available_vehicles & 1)
    session.set_level_field(level, "vehicle", 0)
    text = "\n".join(session.export_report().warnings)
    assert "already beaten him" in text and "disappears at" in text and "never used" in text
    assert "default vehicle is the car" in text


def test_unlock_time_follows_the_track_list(session: EditSession) -> None:
    ghost = tt.session_ghosts(session)[FOSSIL]
    assert tt.unlock_time(session, ghost.level) == ghost.time + 409
    tt.set_unlock_time(session, ghost.level, 7000)
    assert tt.unlock_time(session, ghost.level) == 7000
    assert tt.unlock_time(session, 0) is None
    with pytest.raises(ValueError):
        tt.set_unlock_time(session, 0, 100)


def test_json_is_readable(session: EditSession) -> None:
    document = json.loads(tt.to_json(tt.session_ghosts(session)[0]))
    assert document["node_fields"] == ["x", "y", "z", "roll", "pitch", "yaw"] and len(document["nodes"]) == 207
