"""Game-side limits on object-entry values that the engine does not check itself.

Sources (local decomp):
- objects.c:261 ``Object *D_8011AE08[16]``, indexed without bounds by
  func_8000CBF0 (objects.c:1028). Doors (object_functions.c:3513), triggers
  (:3881) and golden balloons (:3379) all register there; -1 asks the game to
  pick a free slot (func_8000CC20). One table per loaded level. Each ID also
  selects the saved per-course flag ``0x10000 << ID`` (object_functions.c:3440,
  :3576, :3931), so a shared ID makes the objects share that flag.
- object_functions.c:4674-4679: a weapon balloon's ``balloonType`` becomes its
  model index without a bounds check.
- objects.c:7341-7363 ``ainode_update`` stores every node whose ID is below 128
  into ``nodeIDs[128]``; duplicates still count.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from src.core.objects import LevelObject

SLOT_COUNT = 16
AINODE_LIMIT = 128
BHV_DOOR, BHV_AINODE, BHV_WEAPON_BALLOON, BHV_TRIGGER, BHV_GOLDEN_BALLOON = 14, 16, 17, 55, 77
# Behaviour -> (field, entry offset) of IDs registered in the shared 16-slot table.
SHARED_SLOT_FIELDS: dict[int, tuple[str, int]] = {
    BHV_DOOR: ('doorID', 12), BHV_TRIGGER: ('index', 9), BHV_GOLDEN_BALLOON: ('balloonID', 8)}
SLOT_KIND = {BHV_DOOR: 'door', BHV_TRIGGER: 'trigger', BHV_GOLDEN_BALLOON: 'golden balloon'}


def shared_slot(obj: LevelObject) -> int | None:
    field = SHARED_SLOT_FIELDS.get(obj.definition.behavior_id)
    value = obj.value(field[0]) if field else None
    return value if isinstance(value, int) else None


def balloon_type_limit(obj: LevelObject) -> int:
    models = len(getattr(obj.definition, 'model_ids', ()) or ())
    return (models or 5) - 1


def entry_errors(obj: LevelObject) -> tuple[str, ...]:
    """Values that would make the game write outside a fixed array."""
    errors: list[str] = []
    slot = shared_slot(obj)
    if slot is not None and not -1 <= slot < SLOT_COUNT:
        field = SHARED_SLOT_FIELDS[obj.definition.behavior_id][0]
        errors.append(f'{obj.definition.name} {field} must be -1 (automatic) or 0..{SLOT_COUNT - 1}; '
                      f'the game stores it in a {SLOT_COUNT}-slot table (objects.c:261)')
    if obj.definition.behavior_id == BHV_AINODE:
        tag, layer = obj.value('unk8'), obj.value('elevation')
        if isinstance(tag, int) and tag > 7:
            errors.append(f'{obj.definition.name} destination tag must be 0..7; deposit tags index racer slots (objects.c:7777)')
        if isinstance(layer, int) and not -1 <= layer <= 3:
            errors.append(f'{obj.definition.name} elevation layer must be -1..3 (objects.c:7361)')
    if obj.definition.behavior_id == BHV_WEAPON_BALLOON:
        value, limit = obj.value('balloonType'), balloon_type_limit(obj)
        if isinstance(value, int) and not 0 <= value <= limit:
            errors.append(f'{obj.definition.name} balloonType must be 0..{limit}; the game uses it as a model index')
    return tuple(errors)


def level_issues(objects: Iterable[LevelObject]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(errors, warnings) for every object loaded together in one level."""
    objects = tuple(objects)
    errors: list[str] = []
    warnings: list[str] = []
    slots = Counter(slot for obj in objects if (slot := shared_slot(obj)) is not None and slot >= 0)
    for slot, count in sorted(slots.items()):
        if count > 1:
            kinds = sorted({SLOT_KIND[o.definition.behavior_id] for o in objects if shared_slot(o) == slot})
            warnings.append(f'{count} objects ({", ".join(kinds)}) share door/trigger/balloon ID {slot}; '
                            'they share one saved course flag (0x10000 << ID), so opening, triggering or '
                            'collecting one also sets it for the others')
    nodes = sum(1 for obj in objects if obj.definition.behavior_id == BHV_AINODE
                and isinstance(obj.value('nodeID'), int) and obj.value('nodeID') < AINODE_LIMIT)
    if nodes > AINODE_LIMIT:
        errors.append(f'{nodes} AI nodes with IDs below {AINODE_LIMIT}; ainode_update has room for '
                      f'{AINODE_LIMIT} (objects.c:7341) and would overflow')
    return tuple(errors), tuple(warnings)


def free_value(used: Iterable[int], limit: int) -> int | None:
    taken = set(used)
    return next((value for value in range(limit) if value not in taken), None)
