"""New object types: copies of existing object headers under unused object IDs.

objects.c:740 counts the header table (section 33) with a -1 scan at boot and
sizes the header caches from it, so headers can be appended. A map entry's
9-bit ID goes through the 512-entry translation table (section 35,
objects.c:1948); an index at or past the header count falls back to header 0.
208 IDs hold 512 ("unmapped"), so the table must stay at 512 headers or fewer
for those IDs to stay unmapped.

A new type reuses its source header's behaviour (behaviour code is compiled
into the game). It starts as a byte copy, so every relative offset inside the
header stays valid (load_object_header), and later edits follow the same rules
as the shared-property editor, checked against the source header. The name at
0x60 is free text: the game never reads it.
"""
from __future__ import annotations

from collections.abc import Sequence
import struct

UNMAPPED = 512
MAX_HEADERS = 512          # Keeps the stock "unmapped" value 512 past the end of the table.
HEADER_ALIGN = 8           # Every stock header offset is a multiple of 8.
NAME_OFFSET, NAME_SIZE = 0x60, 16
# Stock headers whose object ID the game checks (objects.c:2041/2048, object_functions.c:245/281/3639-3683).
# A copy keeps the behaviour but not these extras.
SPECIAL_HEADERS = {
    179: 'Adventure Two swaps this balloon\'s model by object ID; a copy does not get that swap.',
    75: 'Level doors pick their Adventure Two models and part of their opening check by object ID; a copy is an ordinary door that loads all ten models.',
    78: 'Boss doors are recognised by object ID; a copy opens like an ordinary door.',
    79: 'Boss doors are recognised by object ID; a copy opens like an ordinary door.',
    293: 'Octobombs are recognised by object ID; a copy loses that special case.',
}


# pigheadcolours: BHV_DYNAMIC_LIGHT_OBJECT_2 only shows its model, and the game collides with that
# model's triangles (objects.c:10544). Nothing on the placement is read, so its size is the shared
# scale and it can't be turned. It shows one of its five models, by Wizpig amulet pieces owned
# (objects.c:2015), so all five are the same in a solid type.
SOLID_HEADER = 143
SOLID_FIELDS = ('scale', 'ambient', 'diffuse', 'light_red', 'light_green', 'light_blue', 'light_intensity',
                'light_angle_y', 'light_angle_z')


MAX_MODELS = 1024          # Editor bound on the object-model table (stock: 390).


def extend_animation_ids(raw: bytes, models: int, added: int) -> bytes:
    """ANIMATION_IDS with `added` clip-less models after the stock `models` (object_models.c:905).

    The table holds a first-clip value per model plus the end value; a model with
    equal values at [id] and [id+1] has no clips. The stock tail after the end
    value (zero padding) is kept, and the result is padded to the 16-byte section step.
    """
    end = struct.unpack_from('>h', raw, 2 * models)[0]
    body = raw[:2 * models] + struct.pack(f'>{added + 1}h', *([end] * (added + 1)))
    tail = raw[2 * models + 2:]
    out = body + tail
    return out + bytes(-len(out) % 16)


def animation_id_table(raw: bytes, models: int, counts: Sequence[int]) -> bytes:
    """ANIMATION_IDS for a clip count per model (object_models.c:905), after the stock `models`.

    Holds each model's first clip and the end value; the stock tail after the
    end value is kept and the result is padded to the 16-byte section step.
    With stock counts this returns the stock bytes, and with clip-less new
    models it matches extend_animation_ids.
    """
    values = [0]
    for count in counts:
        values.append(values[-1] + count)
    if values[-1] > 0x7FFF:
        raise ValueError('More than 32767 animation clips in total')
    out = struct.pack(f'>{len(values)}h', *values) + raw[2 * models + 2:]
    return out + bytes(-len(out) % 16)


def read_translation(raw: bytes) -> tuple[int, ...]:
    if len(raw) != 2 * UNMAPPED:
        raise ValueError('The object translation table holds 512 signed 16-bit values')
    return struct.unpack(f'>{UNMAPPED}h', raw)


def write_translation(values: tuple[int, ...] | list[int]) -> bytes:
    return struct.pack(f'>{UNMAPPED}h', *values)


def free_ids(stock: tuple[int, ...], current: tuple[int, ...]) -> tuple[int, ...]:
    """IDs the game leaves unmapped and no new type uses yet."""
    return tuple(i for i, (a, b) in enumerate(zip(stock, current)) if a == UNMAPPED and b == UNMAPPED)


def _users(stock: bytes, raw: bytes, stock_headers: int) -> dict[int, list[int]]:
    before, after = read_translation(stock), read_translation(raw)
    users: dict[int, list[int]] = {}
    for object_id, (a, b) in enumerate(zip(before, after)):
        if a == b:
            continue
        if a != UNMAPPED:
            raise ValueError(f'Object ID {object_id} belongs to an original object and keeps its definition')
        if b != UNMAPPED and not stock_headers <= b < MAX_HEADERS:
            raise ValueError(f'Object ID {object_id} may only point at a new object type')
        if b != UNMAPPED:
            users.setdefault(b, []).append(object_id)
    return users


def validate_translation(stock: bytes, raw: bytes, stock_headers: int) -> None:
    """Only stock-unmapped IDs may change, to new header indices, one ID per header."""
    for header, ids in _users(stock, raw, stock_headers).items():
        if len(ids) > 1:
            raise ValueError(f'New object type {header} is reached by more than one object ID')


def check_object_types(stock: bytes, raw: bytes, stock_headers: int, total_headers: int) -> None:
    """The finished state: every new header has exactly one ID and no ID points past the table."""
    users = _users(stock, raw, stock_headers)
    for header in users:
        if header >= total_headers:
            raise ValueError(f'An object ID points at object type {header}, which does not exist')
    for header in range(stock_headers, total_headers):
        if len(users.get(header, [])) != 1:
            raise ValueError(f'New object type {header} needs exactly one object ID')


def header_name(raw: bytes) -> str:
    return raw[NAME_OFFSET:NAME_OFFSET + NAME_SIZE].split(b'\0', 1)[0].decode('ascii', 'replace')


def with_name(raw: bytes, name: str) -> bytes:
    data = name.encode('ascii') if name.isascii() else b''
    if not name or not name.isascii() or not name.isprintable() or len(data) >= NAME_SIZE:
        raise ValueError('Names are 1 to 15 printable ASCII characters')
    out = bytearray(raw)
    out[NAME_OFFSET:NAME_OFFSET + NAME_SIZE] = data.ljust(NAME_SIZE, b'\0')
    return bytes(out)


def padded(raw: bytes) -> bytes:
    """A header padded to the table's 8-byte step (the padding is never read)."""
    return raw + bytes(-len(raw) % HEADER_ALIGN)


def compare_base(source: bytes, raw: bytes) -> bytes:
    """The source header as the baseline for checking a new type: same name and padding as `raw`."""
    if len(raw) != len(padded(source)) or raw[len(source):] != bytes(len(raw) - len(source)):
        raise ValueError('A new object type keeps its source header’s size')
    base = bytearray(padded(source))
    base[NAME_OFFSET:NAME_OFFSET + NAME_SIZE] = raw[NAME_OFFSET:NAME_OFFSET + NAME_SIZE]
    return bytes(base)
