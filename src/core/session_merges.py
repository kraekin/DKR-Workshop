"""Props merged into their track of an editing session. No Qt/OpenGL.

Part of EditSession (editing.py), which holds the data these methods use. A merged prop stays an
ordinary placed object in the project; only the export turns it into track triangles (prop_merge)
and leaves it out of the object map.
"""
from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import struct

from src.core.edit_changes import MergeChange
from src.core.edit_common import EditError, ObjectKey
from src.core.level_model import LevelModel
from src.core.object_models import model_instances
from src.core.object_structure import rebuild
from src.core.objects import LevelObject
from src.core.prop_merge import SCENERY, MergeError, MergeResult, Prop, merge_props
from src.core.render_batches import rebatch_track, rebatched_batches
from src.core.rom import AssetType
from src.core.track_controllers import (ANIMATOR, TEXSCROLL, Controller, animator_batch, retarget_entry, scroll_slot, segment_at)

LIT_OBJECT = 95  # BHV_DYNAMIC_LIGHT_OBJECT_2: only shows its model.
MERGEABLE = frozenset((SCENERY, LIT_OBJECT))


@dataclass(frozen=True)
class MergePlan:
    """What the export writes for merged props."""
    tracks: dict[int, MergeResult] = field(default_factory=dict)
    maps: dict[int, bytes] = field(default_factory=dict)   # Object maps without the merged props.
    notes: dict[int, tuple[str, ...]] = field(default_factory=dict)      # Report lines per track model.
    map_notes: dict[int, tuple[str, ...]] = field(default_factory=dict)  # Report lines per object map.
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


class MergeEdits:
    """Props merged into their track of an editing session."""

    @property
    def merged_objects(self) -> tuple[ObjectKey, ...]:
        """Merged props that are still placed (deleting a prop keeps its mark for undo)."""
        placed = {m: {obj.index for obj in self.current_map(m).objects} for m in {key[0] for key in self._merges}}
        return tuple(key for key in sorted(self._merges) if key[1] in placed[key[0]])

    def is_merged(self, key: ObjectKey) -> bool:
        return key in self._merges

    def merge_problem(self, obj: LevelObject) -> str:
        """Why this object can't become part of the track, or '' if it can."""
        definition = obj.definition
        if definition.model_type == 1:
            return 'Its artwork is a flat picture that always faces the camera, so it has no shape to make solid.'
        if definition.model_type != 0 or not definition.model_ids:
            return 'It has no 3D model.'
        if definition.behavior_id not in MERGEABLE:
            return 'It moves or reacts to the player, which track geometry can\'t do.'
        if self.object_resources.library.clip_count(model_instances((obj,), self.database)[0].model_id):
            return 'Its model is animated, which track geometry can\'t be.'
        if not self._merge_levels(obj.map_id):
            return 'No level loads its object map together with a track.'
        return ''

    def _merge_levels(self, map_id: int) -> dict[int, list[str]]:
        """Track models shown together with this object map, and the levels that do so."""
        result: dict[int, list[str]] = {}
        for level in self._catalog.levels:
            header = level.header
            if map_id in (header.object_map_id, header.secondary_object_map_id) and header.geometry_id >= 0:
                result.setdefault(header.geometry_id, []).append(level.name)
        return result

    def _install_merges(self, merges: Iterable[ObjectKey]) -> None:
        self._merges = frozenset(merges)

    def set_merged(self, keys: tuple[ObjectKey, ...], merged: bool) -> bool:
        """Mark props as part of their track, or make them objects again. One undo step."""
        self._require_idle()
        if not keys:
            raise EditError('Select at least one object')
        if merged:
            for key in keys:
                obj = self.object(key)
                problem = self.merge_problem(obj)
                if problem:
                    raise EditError(f'{obj.definition.name} can\'t be merged into the track. {problem}')
        before = self._merges
        after = before | set(keys) if merged else before - set(keys)
        if after == before:
            return False
        known = self.merge_plan().errors if merged else ()
        self._install_merges(after)
        if merged:
            fresh = [e for e in self.merge_plan().errors if e not in known]
            if fresh:
                self._install_merges(before)
                raise EditError(fresh[0])
        label = f'{"Merge" if merged else "Separate"} {len(keys)} object(s) {"into" if merged else "from"} the track'
        self._history[self._cursor:] = [MergeChange(tuple(keys), before, after, label)]
        self._push_done()
        self.last_keys, self.last_key, self.last_asset_key = tuple(keys), keys[0], None
        return True

    def _merge_prop(self, obj: LevelObject) -> Prop:
        instance = model_instances((obj,), self.database)[0]
        header = self.current_asset(AssetType.OBJECTS, obj.definition.header_id)
        ambient, diffuse = struct.unpack_from('>2f', header, 0x28)
        angle_y, angle_z = struct.unpack_from('>2h', header, 0x3E)
        return Prop(obj.key, obj.definition.name, instance.transform, self.object_resources.library.model(instance.model_id),
                    ambient, diffuse, angle_y, angle_z)

    def export_track(self, index: int) -> bytes:
        """A track model as it is exported, before any prop is merged."""
        raw = self.current_asset(AssetType.LEVEL_MODELS, index)
        if index not in self._track_imports:
            return raw
        cached = self._export_track_cache.get(index)
        if cached is None or cached[0] != raw:
            cached = self._export_track_cache[index] = raw, rebatch_track(raw, segmented=self.track_import_version(index) == 10)
        return cached[1]

    def merge_plan(self) -> MergePlan:
        """Every merge applied to the current tracks. Always starts from the unmerged track.

        Also moves the animators of old imported tracks whose batches the export has to split.
        """
        if not self._merges and not self._track_imports:
            return MergePlan()
        signature = self._signature()
        if self._merge_cache is None or self._merge_cache[0] != signature:
            self._merge_cache = signature, self._build_merge_plan()
        return self._merge_cache[1]

    def _build_merge_plan(self) -> MergePlan:
        errors: list[str] = []
        warnings: list[str] = []
        by_track: dict[int, list[LevelObject]] = {}
        removed: dict[int, set[int]] = {}
        for key in self.merged_objects:
            obj = self.object(key)
            problem = self.merge_problem(obj)
            if problem:
                errors.append(f'{obj.definition.name} (map {key[0]}, object {key[1]}) can\'t be merged into the track. {problem}')
                continue
            for index in self._merge_levels(key[0]):
                by_track.setdefault(index, []).append(obj)
            removed.setdefault(key[0], set()).add(key[1])
        tracks: dict[int, MergeResult] = {}
        notes: dict[int, tuple[str, ...]] = {}
        entries: dict[ObjectKey, bytes] = {}
        for index in sorted(by_track.keys() | self._track_imports.keys()):
            objects = by_track.get(index, [])
            raw = self.export_track(index)
            split = raw != self.current_asset(AssetType.LEVEL_MODELS, index)
            if not objects and not split:
                continue
            model = LevelModel.from_bytes(raw, model_id=index)
            controllers = self.track_controllers(index)
            before = self.track_model(index) if split else model
            moved = rebatched_batches(before, model) if split else {}
            if split:
                warnings += self._split_warnings(index, controllers, before, model, moved)
            if not objects:
                try:
                    self._retarget_controllers(controllers, before, model, moved, False, entries)
                except MergeError as error:
                    errors.append(f'Track model {index}: {error}.')
                continue
            scrolled = {scroll_slot(model, c.value) for c in controllers if c.kind == TEXSCROLL}
            try:
                merged = merge_props(raw, [self._merge_prop(obj) for obj in objects], self.material_references, scrolled)
                for segment, numbers in merged.batch_map.items():
                    moved[segment] = tuple(numbers[b] for b in moved.get(segment, range(len(numbers))))
                self._retarget_controllers(controllers, before, LevelModel.from_bytes(merged.raw), moved, bool(merged.new_textures), entries)
            except MergeError as error:
                errors.append(f'Track model {index}: {error}.')
                continue
            tracks[index] = merged
            by_level = {name for obj in objects for name in self._merge_levels(obj.map_id)[index]}
            others = sorted({level.name for level in self._catalog.levels if level.header.geometry_id == index} - by_level)
            if others:
                warnings.append(f'Track model {index} is also used by {", ".join(others)}, so the merged props show there too.')
            lines = [f'Merged {obj.definition.name} (map {obj.map_id}, object {obj.index}): {merged.faces[obj.key]} triangles in '
                     f'segment(s) {", ".join(map(str, merged.segments[obj.key]))}' for obj in objects]
            if merged.new_textures:
                lines.append(f'Texture slots: {merged.old_textures} → {merged.old_textures + merged.new_textures}')
            notes[index] = (*lines, *merged.notes)
        maps: dict[int, bytes] = {}
        map_notes: dict[int, tuple[str, ...]] = {}
        for map_id in sorted(removed.keys() | {key[0] for key in entries}):
            objects = self.current_map(map_id).objects
            gone = removed.get(map_id, set())
            maps[map_id] = rebuild(self, map_id, tuple(entries.get(obj.key, obj.raw_data) for obj in objects if obj.index not in gone))
            map_notes[map_id] = (
                *(f'{obj.index}: {obj.definition.name} is part of the track instead of an object' for obj in objects if obj.index in gone),
                *(f'{obj.index}: {obj.definition.name} follows its surface in the exported track' for obj in objects if obj.key in entries))
        return MergePlan(tracks, maps, notes, map_notes, tuple(dict.fromkeys(errors)), tuple(dict.fromkeys(warnings)))

    def _split_warnings(self, index: int, controllers: Sequence[Controller], before: LevelModel, after: LevelModel,
                        moved: Mapping[int, tuple[int, ...]]) -> list[str]:
        """One animator moves one batch, so the rest of a batch that had to be split stands still."""
        found = []
        for item in controllers:
            target = animator_batch(before, item.position, item.value) if item.kind == ANIMATOR else None
            if target is None:
                continue
            segment, batch = target
            numbers = (*moved[segment], len(after.segments[segment].batches))
            if numbers[batch + 1] - numbers[batch] > 1:
                found.append(f'Track model {index}: {item.label} moves only part of its surface, because this older import has '
                             'draw batches that are too large for the game. Import the track again.')
        return found

    def _retarget_controllers(self, controllers: Sequence[Controller], before: LevelModel, after: LevelModel,
                              moved: Mapping[int, tuple[int, ...]], new_textures: bool, entries: dict[ObjectKey, bytes]) -> None:
        """Keep every animator and texture scroller on the surface it moves in the editor."""
        for item in controllers:
            if item.kind == ANIMATOR:
                target = animator_batch(before, item.position, item.value)
                if target is None:
                    if segment_at(after, item.position) < 0:
                        continue
                    raise MergeError(f'{item.label} would start moving a surface')
                if segment_at(after, item.position) != target[0]:
                    raise MergeError(f'{item.label} would move another surface, because the prop makes segment {target[0]} larger')
                value = moved[target[0]][target[1]] if target[0] in moved else target[1]
                if value == item.value:
                    continue
                if value > 127:
                    raise MergeError(f'{item.label} can\'t reach its surface any more')
            else:
                value = scroll_slot(before, item.value)
                if value == item.value or not new_textures:
                    continue
            raw = retarget_entry(self.object(item.key).raw_data or b'', item.kind, value)
            if entries.setdefault(item.key, raw) != raw:
                raise MergeError(f'{item.label} is shared by tracks that need different values')
