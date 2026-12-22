"""T.T.'s staff ghosts (sections 48/49). No Qt/OpenGL.

A ghost is an 8-byte header (level, vehicle, character, finish time) and one 12-byte node for every half second
of the run (racer.c timetrial_ghost_write). The table finds a ghost by level and vehicle
(objects.c:6856 timetrial_load_staff_ghost); its rows are rebuilt from the headers. The ghosts are a "blocks"
section, so undo, projects and the export report treat them like the other data sections.
"""
from __future__ import annotations

from collections.abc import Mapping
import csv
from dataclasses import dataclass, replace
import io
import json
import math
import struct
from typing import TYPE_CHECKING, NamedTuple

import numpy as np
from numpy.typing import NDArray

from src.core.data_schema import format_time
from src.core.misc_tables import level_label
from src.core.rom import AssetError, AssetType
from src.core.section_writer import SectionSpec, register

if TYPE_CHECKING:
    from src.core.editing import EditSession

TABLE, GHOSTS = AssetType.TTGHOSTS_TABLE, AssetType.TTGHOSTS
UNLOCK_TIMES, MAIN_TRACKS = 24, 28  # MISC entries, one row per track in the same order.
HEADER, NODE, ROW = 8, 12, 8
NODE_FRAMES = 30  # The game records a node every half second.
MIN_NODES = 4  # Playback uses four nodes at a time.
MAX_TIME = 0x7FFF  # The finish time is a signed 16-bit frame count, about 9 minutes.
MAX_NODES = MAX_TIME // NODE_FRAMES + 60
PLAYER_NODES = 360  # Limit of the player's own ghosts (racer.c).
VEHICLES = ("Car", "Hovercraft", "Plane")
TT_OBJECTS = ("SWcar", "ticktockhover", "ticktockplane")  # objects.c:96 gRacerObjectTable
PAK_SIZE, PAK_PAGE = 0x8000, 0x100
PAK_SIGNATURE = b"GHSS"  # save_data.h


class GhostNode(NamedTuple):
    """Position in world units; angles in 1/65536 turns."""
    x: int
    y: int
    z: int
    roll: int
    pitch: int
    yaw: int


@dataclass(frozen=True)
class Ghost:
    level: int
    vehicle: int
    character: int
    unknown: int
    time: int  # Finish time in frames.
    nodes: tuple[GhostNode, ...]

    @property
    def end_frame(self) -> int:
        """First frame at which T.T. has disappeared."""
        return (len(self.nodes) - 2) * NODE_FRAMES


@dataclass(frozen=True)
class Pose:
    position: tuple[float, float, float]
    angles: tuple[float, float, float]  # yaw, pitch, roll in radians


# --- Stored form ---------------------------------------------------------------------

def parse(raw: bytes) -> Ghost:
    if len(raw) < HEADER:
        raise AssetError("A ghost needs its 8-byte header")
    level, vehicle, character, unknown, time, count = struct.unpack_from(">4B2h", raw)
    if count < 0 or HEADER + count * NODE > len(raw):
        raise AssetError(f"The ghost lists {count} nodes, more than it stores")
    nodes = tuple(GhostNode(*values) for values in struct.iter_unpack(">6h", raw[HEADER:HEADER + count * NODE]))
    return Ghost(level, vehicle, character, unknown, time, nodes)


def encode(ghost: Ghost, original: bytes = b"") -> bytes:
    """Stored bytes. The leftover bytes after the last node stay when the length does."""
    try:
        raw = struct.pack(">4B2h", ghost.level, ghost.vehicle, ghost.character, ghost.unknown, ghost.time, len(ghost.nodes))
        raw += b"".join(struct.pack(">6h", *node) for node in ghost.nodes)
    except struct.error as error:
        raise ValueError("Ghost positions must stay between -32768 and 32767") from error
    size = len(raw) + -len(raw) % 16
    return raw + (original[len(raw):] if len(original) == size else bytes(size - len(raw)))


def _rows(table: bytes, size: int) -> list[tuple[int, int, int, int]]:
    """(level, vehicle, padding, offset) of each ghost and of the end row."""
    rows = []
    for position in range(0, len(table) - ROW + 1, ROW):
        row = struct.unpack_from(">BBHI", table, position)
        if row[3] > size or row[3] % 4 or (rows and row[3] < rows[-1][3]):
            raise AssetError("The ghost table has an offset outside the ghost data")
        rows.append(row)
        if row[0] == 0xFF:
            return rows
    raise AssetError("The ghost table has no end row")


def split(table: bytes, data: bytes) -> tuple[bytes, ...]:
    rows = _rows(table, len(data))
    return tuple(data[a[3]:b[3]] for a, b in zip(rows, rows[1:]))


def join(table: bytes, data: bytes, updates: Mapping[int, bytes]) -> tuple[bytes, bytes]:
    if not updates:
        return table, data
    rows, chunks = _rows(table, len(data)), list(split(table, data))
    if any(not 0 <= index < len(chunks) for index in updates):
        raise AssetError("Replacement ghost is outside the table")
    lookup, offset = bytearray(table), 0
    for index, chunk in enumerate(chunks):
        level, vehicle, padding, _ = rows[index]
        if index in updates:
            chunks[index] = chunk = updates[index]
            level, vehicle = chunk[0], chunk[1]
        struct.pack_into(">BBHI", lookup, index * ROW, level, vehicle, padding, offset)
        offset += len(chunk)
    struct.pack_into(">I", lookup, len(chunks) * ROW + 4, offset)
    return bytes(lookup), b"".join(chunks) + data[rows[-1][3]:]


def problems(ghost: Ghost) -> tuple[str, ...]:
    found = []
    if not 0 <= ghost.level < 0xFF:
        found.append("Choose a level for the ghost")
    if not 0 <= ghost.vehicle < len(VEHICLES):
        found.append("The vehicle must be the car, hovercraft or plane")
    if not 1 <= ghost.time <= MAX_TIME:
        found.append(f"The finish time must be between 0:00.02 and {format_time(MAX_TIME)}")
    if not MIN_NODES <= len(ghost.nodes) <= MAX_NODES:
        found.append(f"A ghost needs {MIN_NODES} to {MAX_NODES} nodes; this one has {len(ghost.nodes)}")
    return tuple(found)


def validate(session: EditSession, index: int, original: bytes, raw: bytes) -> None:
    ghost = parse(raw)
    found = problems(ghost)
    if len(raw) != HEADER + len(ghost.nodes) * NODE + -(HEADER + len(ghost.nodes) * NODE) % 16:
        found += ("Ghosts are padded to 16 bytes",)
    if found:
        raise ValueError("; ".join(found))


def ghost_label(ghost: Ghost) -> str:
    vehicle = VEHICLES[ghost.vehicle] if ghost.vehicle < len(VEHICLES) else f"Vehicle {ghost.vehicle}"
    return f"{level_label(ghost.level)} · {vehicle}"


def describe(index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
    before, after = parse(original), parse(raw)
    lines = [f"T.T. ghost for {ghost_label(after)}"]
    if ghost_label(before) != ghost_label(after):
        lines.append(f"Track: {ghost_label(before)} → {ghost_label(after)}")
    if before.time != after.time:
        lines.append(f"Finish time: {format_time(before.time)} → {format_time(after.time)}")
    if len(before.nodes) != len(after.nodes):
        lines.append(f"Nodes: {len(before.nodes)} → {len(after.nodes)}")
    else:
        lines.append(f"{sum(a != b for a, b in zip(before.nodes, after.nodes))} of {len(after.nodes)} nodes changed")
    return tuple(lines)


# --- Playback (racer.c:8446 timetrial_ghost_read) ------------------------------------

def _turn(a: int, b: int) -> int:
    """Shortest way from one stored angle to another, with the game's own rounding."""
    change = b - (a & 0xFFFF)
    if change > 0x8000:
        change -= 0xFFFF
    if change < -0x8000:
        change += 0xFFFF
    return change


def _s16(value: int) -> int:
    return (value + 0x8000 & 0xFFFF) - 0x8000


def angle_units(degrees: float) -> int:
    """Degrees as a stored angle."""
    return _s16(round(degrees * 0x10000 / 360))


def _between(nodes: tuple[GhostNode, ...], at: float) -> tuple[list[float], list[int]]:
    """Position and angles at a node position such as 12.25."""
    first = min(max(int(at), 0), len(nodes) - 2)
    x = at - first
    points = np.array([node[:3] for node in nodes[max(first - 1, 0):first + 3]], np.float64)
    if first == 0:
        points = np.vstack((2 * points[0] - points[1], points))
    if len(points) < 4:
        points = np.vstack((points, 2 * points[-1] - points[-2]))
    p0, p1, p2, p3 = points
    a, b, c = -.5 * p0 + 1.5 * p1 - 1.5 * p2 + .5 * p3, p0 - 2.5 * p1 + 2 * p2 - .5 * p3, .5 * (p2 - p0)
    return ((((a * x + b) * x) + c) * x + p1).tolist(), [
        _s16(n + int(_turn(n, m) * x)) for n, m in zip(nodes[first][3:], nodes[first + 1][3:])]


def pose(ghost: Ghost, frame: float) -> Pose | None:
    """Where T.T. is on a frame of the race, or None once the ghost has ended."""
    at = max(frame, 0) / NODE_FRAMES
    if int(at) >= len(ghost.nodes) - 2:
        return None
    position, (roll, pitch, yaw) = _between(ghost.nodes, at)
    unit = math.tau / 0x10000
    return Pose((position[0], position[1], position[2]), (yaw * unit, pitch * unit, roll * unit))


def path_points(ghost: Ghost, steps: int = 6) -> NDArray[np.float32]:
    """The driven line, up to where T.T. disappears."""
    return np.array([_between(ghost.nodes, step / steps)[0] for step in range((len(ghost.nodes) - 2) * steps + 1)], np.float32)


# --- Edits ---------------------------------------------------------------------------

def retimed(ghost: Ghost, time: int, *, change_speed: bool = True) -> Ghost:
    """A new finish time. T.T. drives the same line faster or slower to match, unless only the time changes."""
    if not 1 <= time <= MAX_TIME:
        raise ValueError(f"The finish time must be between 0:00.02 and {format_time(MAX_TIME)}")
    if not change_speed or time == ghost.time:
        return replace(ghost, time=time)
    if ghost.time < 1:
        raise ValueError("The ghost has no finish time to scale from")
    factor, last = time / ghost.time, len(ghost.nodes) - 1
    count = max(round(last * factor) + 1, MIN_NODES)
    if count > MAX_NODES:
        raise ValueError(f"The ghost would need {count} nodes; at most {MAX_NODES} fit")
    nodes = []
    for index in range(count):
        position, angles = _between(ghost.nodes, min(index / factor, last))
        nodes.append(GhostNode(*(round(v) for v in position), *angles))
    return replace(ghost, time=time, nodes=tuple(nodes))


def _heading(nodes: list[GhostNode], index: int) -> float | None:
    """Direction of travel at a node, in 1/65536 turns."""
    a, b = nodes[max(index - 1, 0)], nodes[min(index + 1, len(nodes) - 1)]
    return None if (a.x, a.z) == (b.x, b.z) else math.atan2(b.x - a.x, b.z - a.z) * 0x10000 / math.tau


def moved(ghost: Ghost, index: int, position: tuple[float, float, float], spread: int = 0) -> Ghost:
    """Move a node. ``spread`` nodes on each side follow, less with distance; T.T. keeps facing along the path."""
    if not 0 <= index < len(ghost.nodes):
        raise ValueError("Choose a node of this ghost")
    before = list(ghost.nodes)
    delta = [new - old for new, old in zip(position, before[index][:3])]
    after = list(before)
    for near in range(max(index - spread, 0), min(index + spread, len(before) - 1) + 1):
        share = .5 + .5 * math.cos(math.pi * (near - index) / (spread + 1))
        after[near] = before[near]._replace(**{axis: round(getattr(before[near], axis) + change * share)
                                               for axis, change in zip("xyz", delta)})
    if any(not -0x8000 <= value <= 0x7FFF for node in after for value in node[:3]):
        raise ValueError("Ghost positions must stay between -32768 and 32767")
    placed = list(after)
    for near in range(max(index - spread - 1, 0), min(index + spread + 1, len(before) - 1) + 1):
        old, new = _heading(before, near), _heading(placed, near)
        if old is not None and new is not None:
            after[near] = after[near]._replace(yaw=_s16(after[near].yaw + round(new - old)))
    return replace(ghost, nodes=tuple(after))


# --- Files ---------------------------------------------------------------------------

def to_json(ghost: Ghost) -> str:
    fields = {"format": "dkr-tt-ghost", "version": 1, "level": ghost.level, "vehicle": ghost.vehicle,
              "finish_frames": ghost.time, "node_fields": GhostNode._fields}
    text = json.dumps(fields, indent=2)[:-2]
    return text + ',\n  "nodes": [\n' + ",\n".join(f"    {json.dumps(node)}" for node in ghost.nodes) + "\n  ]\n}\n"


def to_csv(ghost: Ghost) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("finish_frames", ghost.time))
    writer.writerow(GhostNode._fields)
    writer.writerows(ghost.nodes)
    return out.getvalue()


def _run(target: Ghost, time: object, nodes: list[list[object]]) -> Ghost:
    """The target track's ghost with another run."""
    if type(time) is not int or any(len(node) != len(GhostNode._fields) or any(
            type(v) is not int or not -0x8000 <= v <= 0x7FFF for v in node) for node in nodes):
        raise ValueError("Every node needs six whole numbers between -32768 and 32767, and the finish time is a frame count")
    ghost = replace(target, time=time, nodes=tuple(GhostNode(*node) for node in nodes))  # type: ignore[arg-type]
    if found := problems(ghost):
        raise ValueError("; ".join(found))
    return ghost


def from_json(text: str, target: Ghost) -> Ghost:
    try:
        document = json.loads(text)
        if not isinstance(document, dict) or document.get("format") != "dkr-tt-ghost" or document.get("version") != 1:
            raise ValueError("This is not a ghost file exported by DKR Workshop")
        nodes = document["nodes"]
        if not isinstance(nodes, list) or any(not isinstance(node, list) for node in nodes):
            raise ValueError("The ghost file has no node list")
        return _run(target, document["finish_frames"], nodes)
    except (KeyError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError(f"The ghost file cannot be read: {error}") from error


def from_csv(text: str, target: Ghost) -> Ghost:
    rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]
    try:
        if rows[0][0].strip() != "finish_frames" or tuple(cell.strip() for cell in rows[1]) != GhostNode._fields:
            raise ValueError("The table must start with the finish_frames and column name rows")
        return _run(target, int(rows[0][1]), [[int(cell) for cell in row] for row in rows[2:]])
    except (IndexError, csv.Error) as error:
        raise ValueError("The table must start with the finish_frames and column name rows") from error


def _pak_file(pak: bytes, page: int) -> bytes:
    """A Controller Pak file, following its page list (libultra osPfs)."""
    data, seen = bytearray(), set()
    while 5 <= page < PAK_SIZE // PAK_PAGE and page not in seen:
        seen.add(page)
        data += pak[page * PAK_PAGE:(page + 1) * PAK_PAGE]
        page = struct.unpack_from(">H", pak, PAK_PAGE + page * 2)[0]
    return bytes(data)


def _checksum(raw: bytes) -> int:
    return _s16(sum(raw[2:]))  # save_data.c:1130, over everything after the checksum itself.


def pak_ghosts(data: bytes) -> tuple[Ghost, ...]:
    """The player ghosts saved on a Controller Pak image (save_data.c:1159, 1310)."""
    if len(data) % PAK_SIZE == 0x1040:  # DexDrive files start with a comment block.
        data = data[0x1040:]
    if not data or len(data) % PAK_SIZE:
        raise ValueError("This is not a Controller Pak file: its size is not a multiple of 32 KiB")
    found = []
    for base in range(0, len(data), PAK_SIZE):
        pak = data[base:base + PAK_SIZE]
        for note in range(16):
            content = _pak_file(pak, struct.unpack_from(">H", pak, 3 * PAK_PAGE + note * 32 + 6)[0])
            if content[:4] != PAK_SIGNATURE:
                continue
            for slot in range(6):
                level, vehicle, offset = struct.unpack_from(">BBh", content, 4 + slot * 4)
                if level == 0xFF or not 0 < offset <= len(content) - HEADER:
                    continue
                checksum, character, unknown, time, count = struct.unpack_from(">hBBhh", content, offset)
                raw = content[offset:offset + HEADER + max(count, 0) * NODE]
                if count < 1 or len(raw) < HEADER + count * NODE or _checksum(raw) != checksum:
                    continue
                ghost = parse(bytes((level, vehicle)) + raw[2:])
                if not problems(ghost):
                    found.append(ghost)
    if not found:
        raise ValueError("No saved Diddy Kong Racing ghosts were found on this Controller Pak")
    return tuple(found)


# --- Session -------------------------------------------------------------------------

def session_ghosts(session: EditSession) -> tuple[Ghost, ...]:
    return tuple(parse(session.current_asset(GHOSTS, index)) for index in range(session.section_count(GHOSTS)))


def set_ghost(session: EditSession, index: int, ghost: Ghost, label: str) -> bool:
    """One undo step."""
    return session.set_section_entry(GHOSTS, index, encode(ghost, session.current_asset(GHOSTS, index)), label)


def unlock_row(session: EditSession, level: int) -> int | None:
    """Row of a level in the unlock times, or None if it is not one of the Time Trial tracks."""
    tracks = session.current_asset(AssetType.MISC, MAIN_TRACKS)[:20]
    return tracks.index(level) if level in tracks else None


def unlock_time(session: EditSession, level: int) -> int | None:
    row = unlock_row(session, level)
    return None if row is None else struct.unpack_from(">H", session.current_asset(AssetType.MISC, UNLOCK_TIMES), row * 2)[0]


def set_unlock_time(session: EditSession, level: int, time: int) -> bool:
    row = unlock_row(session, level)
    if row is None:
        raise ValueError("This level is not one of the 20 Time Trial tracks")
    if not 0 <= time <= 0xFFFF:
        raise ValueError(f"The unlock time must be below {format_time(0x10000)}")
    raw = bytearray(session.current_asset(AssetType.MISC, UNLOCK_TIMES))
    struct.pack_into(">H", raw, row * 2, time)
    return session.set_section_entry(AssetType.MISC, UNLOCK_TIMES, bytes(raw), f"Set the ghost unlock time of {level_label(level)}")


def ghost_warnings(session: EditSession, index: int, ghosts: tuple[Ghost, ...]) -> tuple[str, ...]:
    """Why a ghost would not appear, or would look wrong, in the game."""
    ghost, found = ghosts[index], []
    if any((g.level, g.vehicle) == (ghost.level, ghost.vehicle) for g in ghosts[:index]):
        found.append("An earlier ghost has the same track and vehicle, so this one is never used.")
    try:
        header = session.level_header(ghost.level)
    except ValueError:
        return (*found, "Its level does not exist.")
    if header.vehicle != ghost.vehicle:
        default = VEHICLES[header.vehicle] if 0 <= header.vehicle < len(VEHICLES) else "another vehicle"
        found.append(f"The track's default vehicle is the {default.lower()}, so this ghost never appears.")
    unlock = unlock_time(session, ghost.level)
    if unlock is None:
        found.append("The track is not one of the 20 Time Trial tracks, so this ghost never appears.")
    elif unlock <= ghost.time:
        found.append("The unlock time is not slower than T.T.'s time, so players have already beaten him when he appears.")
    if ghost.end_frame < ghost.time:
        found.append(f"T.T. disappears at {format_time(ghost.end_frame)}, before his finish time.")
    if header.geometry_id in session._track_imports and session.current_asset(GHOSTS, index) == session.original_asset(GHOSTS, index):
        found.append("The track was rebuilt, but the ghost still drives the original route.")
    return tuple(found)


def export_warnings(session: EditSession) -> tuple[str, ...]:
    ghosts = session_ghosts(session)
    return tuple(f"T.T. ghost for {ghost_label(ghost)}: {text}" for index, ghost in enumerate(ghosts)
                 for text in ghost_warnings(session, index, ghosts))


SPEC = SectionSpec(GHOSTS, "blocks", "T.T. ghost", "objects.c:6856 timetrial_load_staff_ghost", validate=validate,
                   describe=describe, table=TABLE, split=split, join=join)


def register_tt_ghosts() -> None:
    register(SPEC)
