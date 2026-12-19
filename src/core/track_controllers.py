"""Objects that move track geometry: animators and texture scrollers.

After a track import these objects still point at the old track's layout, so
they can slide an arbitrary road or wall batch. This module lists them and
picks a safe default per object: keep, retarget or remove.

Sources (local decomp):
- object_functions.c:1653-1690 obj_init_animator: the segment comes from the
  object's position (tracks.c:2079 get_level_segment_index_from_position);
  batchID (s8 at entry 0x08) is clamped to that segment's batch count; the loop
  scrolls the UVs of every face in that one batch.
- object_functions.c:5498-5600 texscroll: textureIndex (s16 at 0x08) is a
  level texture slot, clamped to the slot count; every batch in every segment
  that uses that slot scrolls.
No Qt or OpenGL.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
import struct

import numpy as np

from src.core.level_model import LevelModel
from src.core.objects import LevelObject

ObjectKey = tuple[int, int]

ANIMATOR = 4    # BHV_ANIMATOR
TEXSCROLL = 29  # BHV_TEXTURE_SCROLL
NO_SEGMENT = -1

KEEP, RETARGET, REMOVE = 'keep', 'retarget', 'remove'


@dataclass(frozen=True)
class Controller:
    key: ObjectKey
    kind: int                 # ANIMATOR or TEXSCROLL
    position: tuple[int, int, int]
    value: int                # Stored batchID (animator) or textureIndex (scroll).
    texture_id: int | None    # Texture it moves on the current track, if any.
    levels: tuple[str, ...]
    # Animators: centres of the faces they move on the current track, used to
    # find the imported batch that covers the same surface.
    centroids: tuple[tuple[float, float, float], ...] = ()

    @property
    def name(self) -> str:
        return 'Animator' if self.kind == ANIMATOR else 'Texture scroll'

    @property
    def label(self) -> str:
        target = f'batch {self.value}' if self.kind == ANIMATOR else f'slot {self.value}'
        return f'{self.name} (map {self.key[0]}, entry {self.key[1]}) · {target}'


@dataclass(frozen=True)
class Choice:
    action: str               # KEEP, RETARGET or REMOVE
    value: int | None = None  # New batchID / textureIndex for RETARGET.
    reason: str = ''


def segment_at(model: LevelModel, position: Sequence[float]) -> int:
    """tracks.c:2079: strictly inside a segment box on X/Z, nearest box centre in Y."""
    x, y, z = (int(v) for v in position)
    best, result = 1_000_000, NO_SEGMENT
    for segment in model.segments:
        low, high = segment.bounds.minimum, segment.bounds.maximum
        if low[0] < x < high[0] and low[2] < z < high[2]:
            difference = abs(y - ((int(high[1]) + int(low[1])) >> 1))
            if difference < best:
                best, result = difference, segment.index
    return result


def animator_batch(model: LevelModel, position: Sequence[float], batch_id: int) -> tuple[int, int] | None:
    """Segment and clamped batch an animator at this position would scroll."""
    segment = segment_at(model, position)
    if segment == NO_SEGMENT or not model.segments[segment].batches:
        return None
    count = len(model.segments[segment].batches)
    return segment, min(max(batch_id, 0), count - 1)


def scroll_slot(model: LevelModel, index: int) -> int:
    return min(max(index, 0), max(len(model.textures) - 1, 0))


def _batch_texture(model: LevelModel, segment: int, batch: int) -> int | None:
    slot = model.segments[segment].batches[batch].texture_index
    return model.textures[slot].texture_id if slot != 255 and slot < len(model.textures) else None


def controller(model: LevelModel, key: ObjectKey, behavior: int, position: tuple[int, int, int],
               raw: bytes, levels: tuple[str, ...]) -> Controller | None:
    if behavior not in (ANIMATOR, TEXSCROLL) or len(raw) < 12:
        return None
    if behavior == ANIMATOR:
        value = struct.unpack_from('>b', raw, 8)[0]
        target = animator_batch(model, position, value)
        texture = _batch_texture(model, *target) if target is not None else None
        centroids = tuple(map(tuple, _batch_centroids(model, *target).tolist())) if target is not None else ()
    else:
        value = struct.unpack_from('>h', raw, 8)[0]
        texture = model.textures[scroll_slot(model, value)].texture_id if model.textures else None
        centroids = ()
    return Controller(key, behavior, position, value, texture, levels, centroids)


def _batch_centroids(model: LevelModel, segment: int, batch: int) -> np.ndarray:
    s = model.segments[segment]
    end = (*s.batches[1:], s.terminal_batch)[batch]
    faces = s.indices[s.batches[batch].faces_offset:end.faces_offset]
    return s.vertices[faces].astype(np.float64).mean(axis=1) if len(faces) else np.zeros((0, 3))


def find_controllers(model: LevelModel, objects: Iterable[tuple[LevelObject, tuple[str, ...]]]) -> tuple[Controller, ...]:
    """Controllers among (LevelObject, level names) pairs for levels using this model."""
    result = []
    for obj, levels in objects:
        found = controller(model, obj.key, obj.definition.behavior_id, tuple(obj.position), obj.raw_data or b'', levels)
        if found is not None:
            result.append(found)
    return tuple(result)


def drawn_slots(model: LevelModel) -> set[int]:
    return {b.texture_index for s in model.segments for b in s.batches
            if not b.flags & 0x100 and b.texture_index != 255}


def _animator_scores(item: Controller, imported: LevelModel) -> tuple[int, dict[int, int]]:
    """Segment at the animator and, per batch there with its texture, how many
    of the faces it moved before lie nearest to that batch's faces."""
    segment = segment_at(imported, item.position)
    if segment == NO_SEGMENT:
        return segment, {}
    batches = imported.segments[segment].batches
    same = [i for i, b in enumerate(batches) if not b.flags & 0x100 and i <= 127
            and _batch_texture(imported, segment, i) == item.texture_id]
    scores = dict.fromkeys(same, 0)
    if item.centroids and same:
        old = np.asarray(item.centroids, np.float64)
        parts = [_batch_centroids(imported, segment, i) for i in same]
        owners = np.concatenate([np.full(len(p), i) for i, p in zip(same, parts)])
        new = np.concatenate(parts)
        if len(new):
            nearest = ((old[:, None, :]-new[None, :, :])**2).sum(axis=2).argmin(axis=1)
            for owner in owners[nearest]:
                scores[int(owner)] += 1
    return segment, scores


def _texture_choice(item: Controller, imported: LevelModel, chosen_textures: set[int]) -> Choice | None:
    """REMOVE/KEEP/RETARGET decided without looking at other controllers, or
    None for an animator that has candidate batches."""
    if item.texture_id is None:
        return Choice(REMOVE, reason='It moves nothing on the current track.')
    if item.texture_id not in chosen_textures:
        return Choice(REMOVE, reason='No imported material uses the texture it moved.')
    if item.kind == TEXSCROLL:
        used = sorted(drawn_slots(imported))
        same = [slot for slot in used if imported.textures[slot].texture_id == item.texture_id]
        if not same:
            return Choice(REMOVE, reason='No imported face uses the texture it scrolled.')
        slot = scroll_slot(imported, item.value)
        if slot in same and slot == item.value:
            return Choice(KEEP, reason='Imported faces still use this slot and its texture.')
        return Choice(RETARGET, same[0], f'The texture it scrolled is now slot {same[0]}.')
    segment, scores = _animator_scores(item, imported)
    if segment == NO_SEGMENT:
        return Choice(REMOVE, reason='Its position is outside every imported segment.')
    if not scores:
        return Choice(REMOVE, reason=f'Segment {segment} at its position has no batch with the texture it animated.')
    return None


def _animator_choice(item: Controller, segment: int, scores: dict[int, int], batch: int) -> Choice:
    covered = f' It covers {scores[batch]} of the {len(item.centroids)} face(s) it moved before.' if item.centroids else ''
    extra = len(scores) - 1
    note = f' {extra} more batch(es) with that texture in this segment are not animated by it.' if extra else ''
    if batch == item.value:
        return Choice(KEEP, reason='Batch already matches.' + covered + note)
    return Choice(RETARGET, batch, f'Animates batch {batch} of segment {segment}.' + covered + note)


def default_choice(item: Controller, imported: LevelModel, chosen_textures: set[int]) -> Choice:
    """Default for one controller on its own; see default_choices."""
    return default_choices((item,), imported, chosen_textures)[0]


def default_choices(items: Sequence[Controller], imported: LevelModel, chosen_textures: set[int]) -> tuple[Choice, ...]:
    """Keep or retarget only onto imported geometry that deliberately uses the
    texture the object moved before (chosen_textures: texture IDs the user's
    materials picked by name or explicitly); otherwise remove the object.

    Animators are matched to batches jointly: each imported batch (with the
    texture, in the segment at the animator) goes to the animator whose old
    faces it covers most, judged by face centres. One batch is never given to
    two animators, since that would scroll it twice as fast; an animator left
    without a batch of its own is removed, because the surface it moved is
    already animated by another one.
    """
    choices: list[Choice | None] = [_texture_choice(item, imported, chosen_textures) for item in items]
    pending = {k: _animator_scores(item, imported) for k, item in enumerate(items) if choices[k] is None}
    taken: dict[tuple[int, int], int] = {}
    while pending:
        k, batch = max(((k, batch) for k, (segment, scores) in pending.items() for batch in scores
                        if (segment, batch) not in taken),
                       key=lambda pair: (pending[pair[0]][1][pair[1]], -pair[0], -pair[1]), default=(None, None))
        if k is None:
            break
        segment, scores = pending.pop(k)
        if scores[batch] == 0 and items[k].centroids:
            pending[k] = (segment, scores)
            break
        taken[segment, batch] = k
        choices[k] = _animator_choice(items[k], segment, scores, batch)
    for k, (segment, scores) in pending.items():
        best = max(scores, key=lambda i: (scores[i], -i))
        owner = taken.get((segment, best))
        if owner is None:
            choices[k] = _animator_choice(items[k], segment, scores, best)
        else:
            choices[k] = Choice(REMOVE, reason=f'The faces it moved are now in batch {best} of segment {segment}, which '
                                f'{items[owner].label.split(" · ")[0]} already animates; two animators would scroll it twice as fast.')
    return tuple(choice for choice in choices if choice is not None)


def retarget_entry(raw: bytes, kind: int, value: int) -> bytes:
    """Entry bytes with a new batchID (s8) or textureIndex (s16)."""
    data = bytearray(raw)
    if len(data) < 12:
        raise ValueError('Controller entry is too short')
    if kind == ANIMATOR:
        if not 0 <= value <= 127:
            raise ValueError('Animator batch must be 0..127')
        struct.pack_into('>b', data, 8, value)
    elif kind == TEXSCROLL:
        if not 0 <= value <= 254:
            raise ValueError('Texture scroll slot must be 0..254')
        struct.pack_into('>h', data, 8, value)
    else:
        raise ValueError('Not a track controller')
    return bytes(data)


def options(item: Controller, imported: LevelModel, label: Callable[[int], str] = str) -> tuple[tuple[str, Choice], ...]:
    """All choices for one controller on an imported model: remove, keep, then retargets.

    label(texture_id) names a texture for display.
    """
    result: list[tuple[str, Choice]] = [('Remove the object', Choice(REMOVE))]
    if item.kind == TEXSCROLL:
        slot = scroll_slot(imported, item.value)
        result.append((f'Keep: scroll slot {item.value} ({label(imported.textures[slot].texture_id)})', Choice(KEEP)))
        for i in sorted(drawn_slots(imported)):
            if i != item.value:
                result.append((f'Scroll slot {i} ({label(imported.textures[i].texture_id)})', Choice(RETARGET, i)))
        return tuple(result)
    segment = segment_at(imported, item.position)
    if segment == NO_SEGMENT:
        result.append(('Keep (outside every segment: moves nothing)', Choice(KEEP)))
        return tuple(result)
    result.append((f'Keep: batch {item.value} of segment {segment}', Choice(KEEP)))
    for i, batch in enumerate(imported.segments[segment].batches):
        if batch.flags & 0x100 or i == item.value or i > 127:
            continue
        texture = _batch_texture(imported, segment, i)
        name = label(texture) if texture is not None else 'untextured'
        result.append((f'Animate batch {i} of segment {segment} ({name})', Choice(RETARGET, i)))
    return tuple(result)


def controller_edits(items: Iterable[tuple[Controller, Choice]], raw: Callable[[ObjectKey], bytes]
                     ) -> tuple[dict[ObjectKey, bytes], tuple[ObjectKey, ...]]:
    """Entry replacements and deletions for EditSession.import_track."""
    entries: dict[ObjectKey, bytes] = {}
    remove: list[ObjectKey] = []
    for item, choice in items:
        if choice.action == REMOVE:
            remove.append(item.key)
        elif choice.action == RETARGET:
            if choice.value is None:
                raise ValueError('Choose a retarget value')
            entries[item.key] = retarget_entry(raw(item.key), item.kind, choice.value)
        elif choice.action != KEEP:
            raise ValueError(f'Unknown controller action {choice.action!r}')
    return entries, tuple(remove)
