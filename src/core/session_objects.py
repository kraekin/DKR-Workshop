"""Placed objects of an editing session: single edits, groups, dragging and structure. No Qt/OpenGL.

Part of EditSession (editing.py), which holds the data these methods use.
"""
from __future__ import annotations

from dataclasses import replace
import struct
from src.core.edit_changes import CompoundChange, EditChange, GroupChange, GroupPreview, MergeChange, MovePreview
from src.core.edit_common import EditError, ObjectKey, checked_integer as _integer, raw_map as _raw_map
from src.core.objects import LevelObject, ObjectMap, load_object_map
from src.core.rom import AssetType
from src.core.level_header import LevelHeader
from src.core.level_settings import validate_header_edit
from src.core.object_structure import (ObjectTemplate, EntryIdentity, MapState, StructureChange,
    MAX_IDENTITY, base_identities, identify, rebuild, validate_state, validate_capacity,
    catalog as object_catalog, diagnostics as structural_diagnostics)
from src.core import entry_limits
from src.core.course import CoursePlan, preview_course_plan, validate_plan_current


class ObjectEdits:
    """Placed objects of an editing session: single edits, groups, dragging and structure."""

    def original_map(self, map_id: int) -> ObjectMap:
        _integer(map_id, 0, self.rom.count(AssetType.LEVEL_OBJECT_MAPS) - 1)
        if map_id not in self._originals:
            self._originals[map_id] = load_object_map(self.rom, map_id, self.database)
        return self._originals[map_id]

    def current_map(self, map_id: int) -> ObjectMap:
        if map_id not in self._modified:
            original = self.original_map(map_id)
            return identify(original, self._structures[map_id]) if map_id in self._structures else original
        if map_id not in self._parsed:
            parsed = ObjectMap.from_bytes(self._modified[map_id], self.database, map_id=map_id)
            self._parsed[map_id] = identify(parsed, self._structures[map_id]) if map_id in self._structures else parsed
        return self._parsed[map_id]

    def object(self, key: ObjectKey) -> LevelObject:
        model = self.current_map(key[0])
        _integer(key[1], 0, MAX_IDENTITY-1)
        obj = next((obj for obj in model.objects if obj.index == key[1]), None)
        if obj is None:
            raise EditError('Object identity is absent from this map')
        return obj

    @property
    def object_catalog(self) -> tuple[ObjectTemplate, ...]:
        if self._object_catalog is None:
            self._object_catalog = object_catalog(self)
        return self._object_catalog

    def _map_state(self, map_id: int) -> MapState:
        return MapState(map_id, _raw_map(self.current_map(map_id)),
            self._structures.get(map_id, base_identities(self, map_id)))

    def _install_states(self, states: tuple[MapState, ...]) -> None:
        models = tuple(validate_state(self, state) for state in states)
        for state, model in zip(states, models):
            self._validate_entry_limits(state.map_id, model)
        self._validate_map_references({state.map_id: model for state, model in zip(states, models)})
        for state, parsed in zip(states, models):
            if state.identities == base_identities(self, state.map_id):
                self._structures.pop(state.map_id, None)
            else:
                self._structures[state.map_id] = state.identities
            if state.raw == _raw_map(self.original_map(state.map_id)):
                self._modified.pop(state.map_id, None)
            else:
                self._modified[state.map_id] = state.raw
            self._parsed[state.map_id] = parsed
        self._image_uses = None
        self._definition_uses = None

    def _commit_structure(self, before: tuple[MapState, ...], after: tuple[MapState, ...],
            selection_before: tuple[ObjectKey, ...], selection_after: tuple[ObjectKey, ...], label: str) -> None:
        validate_capacity(self, after)
        notes_before = tuple(sorted(self._notes.items()))
        self._install_states(after)
        active = {obj.key for state in after for obj in self.current_map(state.map_id).objects}
        changed_maps = {state.map_id for state in after}
        self._notes = {key: value for key, value in self._notes.items() if key[0] not in changed_maps or key[:2] in active}
        self._history[self._cursor:] = [StructureChange(before, after, notes_before,
            tuple(sorted(self._notes.items())), selection_before, selection_after, label)]
        self._push_done()
        self.last_keys, self.last_key, self.last_asset_key = selection_after, next(iter(selection_after), None), None

    def add_object(self, map_id: int, template: ObjectTemplate, position: tuple[int, int, int]) -> ObjectKey:
        self._require_idle()
        if not isinstance(position, tuple) or len(position) != 3:
            raise EditError('Position needs three signed16 integers')
        point = tuple(_integer(value, -32768, 32767) for value in position)
        state = self._map_state(map_id)
        serial = self._next_identity.get(map_id, len(self.original_map(map_id).objects))
        if serial >= MAX_IDENTITY:
            raise EditError('Stable identity counter exhausted')
        raw = bytearray(template.raw(self))
        struct.pack_into('>3h', raw, 2, *point)
        entries = [obj.raw_data for obj in self.current_map(map_id).objects] + [bytes(raw)]
        self._assign_free_ids(map_id, entries, [len(entries) - 1])
        entry = EntryIdentity(serial, template, entries[-1])
        after = MapState(map_id, rebuild(self, map_id, tuple(entries)), (*state.identities, entry))
        key = map_id, serial
        self._commit_structure((state,), (after,), (), (key,), 'Add object')
        self._next_identity[map_id] = serial + 1
        self.structure_warnings = structural_diagnostics(self, (self.object(key),))
        return key

    def apply_course_plan(self, plan: CoursePlan, selection: tuple[ObjectKey,...] = ()) -> bool:
        self._require_idle()
        validate_plan_current(self,plan)
        preview_course_plan(self,plan)
        if plan.before==plan.after:return False
        self._commit_structure(plan.before,plan.after,selection,plan.selection,'Build course')
        self._next_identity.update(plan.counters)
        self.structure_warnings=tuple(issue.message for issue in plan.issues)
        return True

    def duplicate_objects(self, keys: tuple[ObjectKey, ...], delta: tuple[int, int, int] = (16, 0, 0)) -> tuple[ObjectKey, ...]:
        self._require_idle()
        if not keys or len(set(keys)) != len(keys) or len(delta) != 3:
            raise EditError('Select distinct objects and an XYZ offset')
        originals = tuple(self.object(key) for key in keys)
        before = tuple(self._map_state(m) for m in sorted({key[0] for key in keys}))
        after, created, counters = [], [], dict(self._next_identity)
        for state in before:
            entries = [obj.raw_data for obj in self.current_map(state.map_id).objects]
            identities = list(state.identities)
            for obj in originals:
                if obj.map_id != state.map_id:
                    continue
                identity = next(i for i in state.identities if i.value == obj.index)
                serial = counters.get(state.map_id, len(self.original_map(state.map_id).objects))
                if serial >= MAX_IDENTITY:
                    raise EditError('Stable identity counter exhausted')
                point = tuple(_integer(a + _integer(b, -65535, 65535), -32768, 32767) for a, b in zip(obj.position, delta))
                raw = bytearray(obj.raw_data)
                struct.pack_into('>3h', raw, 2, *point)
                identities.append(EntryIdentity(serial, identity.template, bytes(raw)))
                entries.append(bytes(raw))
                created.append((state.map_id, serial))
                counters[state.map_id] = serial + 1
            added = list(range(len(state.identities), len(entries)))
            self._assign_free_ids(state.map_id, entries, added)
            for position in added:
                identities[position] = replace(identities[position], initial=entries[position])
            after.append(MapState(state.map_id, rebuild(self, state.map_id, tuple(entries)), tuple(identities)))
        self._commit_structure(before, tuple(after), keys, tuple(created), f'Duplicate {len(keys)} object(s)')
        self._next_identity = counters
        copies = [new for new, obj in zip(created, (o for state in before for o in originals if o.map_id == state.map_id))
                  if obj.key in self._merges]
        if copies:  # Copies of merged props are merged too, in the same undo step.
            change = self._history[self._cursor - 1]
            merges = MergeChange(tuple(copies), self._merges, self._merges | set(copies), change.label)
            self._install_merges(merges.after)
            self._history[self._cursor - 1] = CompoundChange((change, merges), change.label)
        self.structure_warnings = structural_diagnostics(self, originals)
        return tuple(created)

    def delete_objects(self, keys: tuple[ObjectKey, ...]) -> None:
        self._require_idle()
        if not keys or len(set(keys)) != len(keys):
            raise EditError('Select distinct objects')
        originals = tuple(self.object(key) for key in keys)
        warnings = structural_diagnostics(self, originals, deleting=True)
        before = tuple(self._map_state(m) for m in sorted({key[0] for key in keys}))
        after = tuple(MapState(state.map_id,
            rebuild(self, state.map_id, tuple(obj.raw_data for obj in self.current_map(state.map_id).objects if obj.key not in keys)),
            tuple(i for i in state.identities if (state.map_id, i.value) not in keys)) for state in before)
        self._commit_structure(before, after, keys, (), f'Delete {len(keys)} object(s)')
        self.structure_warnings = warnings

    @property
    def modified_maps(self) -> tuple[int, ...]:
        return tuple(sorted(self._modified))

    def _validate_map_references(self, maps: dict[int, ObjectMap]) -> None:
        """Keep edited header references valid before installing any candidate map.

        Check the complete transaction: a group may move a set between the two
        loaded maps. Original unsupported header values retain their existing
        preservation rule; object types and checkpoint graph experiments remain
        available. Reassign the level header before removing its custom set.
        """
        for (section, index), raw in sorted(self._assets.items()):
            if section != AssetType.LEVEL_HEADERS:
                continue
            original = self.original_asset(section, index)
            if original[0x4F:0x52] == raw[0x4F:0x52]:
                continue
            header = LevelHeader.from_bytes(raw)
            if not maps.keys() & {header.object_map_id, header.secondary_object_map_id}:
                continue
            try:
                validate_header_edit(original, raw, self.level_references(index, maps=maps))
            except ValueError as error:
                raise EditError(f'Level {index}: {error}. Choose another checkpoint set in Level settings '
                    'before removing or reassigning the last main checkpoint.') from error

    def _validate_entry_limits(self, map_id: int, parsed: ObjectMap) -> None:
        """Refuse changed entries the game would use to index past a fixed array.

        Only entries whose bytes change are checked, so unrelated edits keep
        preserving any original out-of-range values.
        """
        from collections import Counter
        unchanged = Counter(obj.raw_data for obj in self.current_map(map_id).objects)
        for obj in parsed.objects:
            if unchanged[obj.raw_data] > 0:
                unchanged[obj.raw_data] -= 1
                continue
            errors = entry_limits.entry_errors(obj)
            if errors:
                raise EditError('; '.join(errors))

    def _level_maps_for(self, map_id: int) -> set[int]:
        """Every object map loaded together with this map by some level."""
        maps = {map_id}
        for level in self._catalog.levels:
            pair = (level.header.object_map_id, level.header.secondary_object_map_id)
            if map_id in pair:
                maps.update(m for m in pair if m >= 0)
        return maps

    def _entry_behavior(self, entry: bytes) -> int:
        object_id = entry[0] | ((entry[1] & 0x80) << 1)
        translation, definitions = self.database.translation, self.database.definitions
        header_id = translation[object_id] if object_id < len(translation) else -1
        return definitions[header_id].behavior_id if 0 <= header_id < len(definitions) else -1

    def _assign_free_ids(self, map_id: int, entries: list[bytes], new: list[int]) -> None:
        """Give newly created doors/triggers/balloons/AI nodes an unused ID.

        Copies otherwise keep the source ID; a repeated door/trigger/balloon ID
        shares the saved course flag 0x10000 << ID (object_functions.c:3576) and
        a repeated AI node replaces the first in gAINodes (objects.c:7356).
        Explicit -1 (automatic) is kept.
        """
        others = [obj.raw_data for m in self._level_maps_for(map_id) - {map_id}
                  for obj in self.current_map(m).objects]
        for position in new:
            raw = bytearray(entries[position])
            behavior = self._entry_behavior(raw)
            pool = [e for i, e in enumerate(entries) if i != position] + others
            if behavior in entry_limits.SHARED_SLOT_FIELDS:
                offset = entry_limits.SHARED_SLOT_FIELDS[behavior][1]
                if raw[offset] != 0xFF:
                    used = [e[entry_limits.SHARED_SLOT_FIELDS[b][1]] for e in pool
                            if (b := self._entry_behavior(e)) in entry_limits.SHARED_SLOT_FIELDS]
                    free = entry_limits.free_value(used, entry_limits.SLOT_COUNT)
                    raw[offset] = 0xFF if free is None else free  # -1: the game picks a free slot.
            elif behavior == entry_limits.BHV_AINODE and raw[9] < entry_limits.AINODE_LIMIT:
                used = [e[9] for e in pool if self._entry_behavior(e) == entry_limits.BHV_AINODE]
                free = entry_limits.free_value(used, entry_limits.AINODE_LIMIT)
                if free is not None:
                    raw[9] = free
            entries[position] = bytes(raw)

    def _install(self, map_id: int, raw: bytes, *, check_references: bool = True) -> None:
        parsed = ObjectMap.from_bytes(raw, self.database, map_id=map_id)
        self._validate_existing_map(map_id, parsed, raw)
        self._validate_entry_limits(map_id, parsed)
        if check_references:
            self._validate_map_references({map_id: parsed})
        if map_id in self._structures:
            parsed = identify(parsed, self._structures[map_id])
        if (self._image_uses is not None or self._definition_uses is not None) and any(a.value("objectIdToSpawn", -1) != b.value("objectIdToSpawn", -1)
                for a, b in zip(self.current_map(map_id).objects, parsed.objects)):
            self._image_uses = None
            self._definition_uses = None
        if raw == _raw_map(self.original_map(map_id)):
            self._modified.pop(map_id, None)
            self._parsed.pop(map_id, None)
        else:
            self._modified[map_id] = raw
            self._parsed[map_id] = parsed

    def _validate_existing_map(self, map_id: int, parsed: ObjectMap, raw: bytes) -> None:
        if map_id in self._structures:
            validate_state(self, MapState(map_id, raw, self._structures[map_id]))
            return
        original = self.original_map(map_id)
        if (len(raw) != len(_raw_map(original)) or parsed.header != original.header or parsed.padding != original.padding
                or len(parsed.objects) != len(original.objects)
                or any(a.raw_data[:2] != b.raw_data[:2] for a, b in zip(original.objects, parsed.objects))):
            raise EditError('Structural object-map editing is not enabled in editor projects')

    def _replace_entry(self, key: ObjectKey, entry: bytes, label: str) -> bool:
        self._require_idle()
        obj = self.object(key)
        assert obj.raw_data is not None and obj.offset is not None
        if len(entry) != obj.byte_size or entry[:2] != obj.raw_data[:2]:
            raise EditError("Object ID and entry length must stay unchanged")
        before = _raw_map(self.current_map(key[0]))
        if entry == obj.raw_data:
            return False
        after = before[:obj.offset] + entry + before[obj.offset + obj.byte_size:]
        self._install(key[0], after)
        self._history[self._cursor:] = [EditChange(key, before, after, label)]
        self._push_done()
        self.last_key = key
        self.last_asset_key = None
        self.last_keys = (key,)
        return True

    @property
    def moving_key(self) -> ObjectKey | None:
        return self._move.key if self._move is not None else self._group.keys[0] if self._group else None

    @property
    def group_active(self) -> bool:
        return self._group is not None

    def begin_group(self, keys: tuple[ObjectKey, ...], label: str) -> None:
        self._require_idle()
        if not keys or len(set(keys)) != len(keys):
            raise EditError("Select distinct existing objects")
        for key in keys:
            self.object(key)
        before = tuple((i, _raw_map(self.current_map(i))) for i in sorted({key[0] for key in keys}))
        self._group = GroupPreview(keys, before, label)

    def _install_maps(self, maps: tuple[tuple[int, bytes], ...]) -> None:
        # Validate the whole transaction before installing any member map.
        candidates: dict[int, ObjectMap] = {}
        for map_id, raw in maps:
            parsed = ObjectMap.from_bytes(raw, self.database, map_id=map_id)
            self._validate_existing_map(map_id, parsed, raw)
            candidates[map_id] = parsed
        self._validate_map_references(candidates)
        for map_id, raw in maps:
            self._install(map_id, raw, check_references=False)

    def preview_group(self, entries: dict[ObjectKey, bytes]) -> bool:
        group = self._group
        if group is None or set(entries) != set(group.keys):
            raise EditError("Preview must update exactly the active object selection")
        buffers = {map_id: bytearray(raw) for map_id, raw in group.before}
        for key, entry in entries.items():
            obj = self.object(key)
            assert obj.offset is not None and obj.raw_data is not None
            if len(entry) != obj.byte_size or entry[:2] != obj.raw_data[:2]:
                raise EditError("Object ID and entry length must stay unchanged")
            buffers[key[0]][obj.offset:obj.offset + obj.byte_size] = entry
        maps = tuple((map_id, bytes(raw)) for map_id, raw in sorted(buffers.items()))
        changed = any(raw != _raw_map(self.current_map(map_id)) for map_id, raw in maps)
        self._install_maps(maps)
        return changed

    def finish_group(self, *, cancel: bool = False) -> bool:
        group = self._group
        if group is None:
            return False
        self._group = None
        if cancel:
            self._install_maps(group.before)
            return False
        after = tuple((map_id, _raw_map(self.current_map(map_id))) for map_id, _ in group.before)
        if after == group.before:
            return False
        self._history[self._cursor:] = [GroupChange(group.keys, group.before, after, group.label)]
        self._push_done()
        self.last_keys, self.last_key, self.last_asset_key = group.keys, group.keys[0], None
        return True

    def apply_entries(self, entries: dict[ObjectKey, bytes], label: str) -> bool:
        self.begin_group(tuple(entries), label)
        try:
            self.preview_group(entries)
        except Exception:
            self.finish_group(cancel=True)
            raise
        return self.finish_group()

    def begin_move(self, key: ObjectKey) -> None:
        self._require_idle()
        self.object(key)
        self._move = MovePreview(key, _raw_map(self.current_map(key[0])))

    def preview_move(self, position: tuple[int, int, int]) -> bool:
        if self._move is None:
            raise EditError("No mouse move is active")
        if len(position) != 3:
            raise EditError("Position needs X, Y and Z")
        values = tuple(_integer(value, -32768, 32767) for value in position)
        obj = self.object(self._move.key)
        assert obj.raw_data is not None and obj.offset is not None
        if values == obj.position:
            return False
        raw = bytearray(obj.raw_data)
        struct.pack_into(">hhh", raw, 2, *values)
        model = _raw_map(self.current_map(self._move.key[0]))
        self._install(self._move.key[0], model[:obj.offset] + raw + model[obj.offset+obj.byte_size:])
        return True

    def finish_move(self, *, cancel: bool = False) -> bool:
        move = self._move
        if move is None:
            return False
        self._move = None
        if cancel:
            self._install(move.key[0], move.before)
            return False
        after = _raw_map(self.current_map(move.key[0]))
        if after == move.before:
            return False
        self._history[self._cursor:] = [EditChange(move.key, move.before, after, "Drag object")]
        self._push_done()
        self.last_key = move.key
        self.last_asset_key = None
        return True

    def set_position(self, key: ObjectKey, position: tuple[int, int, int]) -> bool:
        if len(position) != 3:
            raise EditError("Position needs X, Y and Z")
        values = tuple(_integer(value, -32768, 32767) for value in position)
        raw = bytearray(self.object(key).raw_data or b"")
        struct.pack_into(">hhh", raw, 2, *values)
        return self._replace_entry(key, bytes(raw), "Move object")

    def set_parameter(self, key: ObjectKey, name: str, value: int | tuple[int, ...]) -> bool:
        obj = self.object(key)
        parameter = next((p for p in obj.parameters if p.name == name), None)
        if parameter is None:
            raise EditError(f"Unknown parameter {name}")
        count = len(parameter.value) if isinstance(parameter.value, tuple) else 1
        values = value if isinstance(value, tuple) else (value,)
        if len(values) != count or any(type(v) is not int for v in values):
            raise EditError(f"{name} needs {count} integer value(s)")
        raw = bytearray(obj.raw_data or b"")
        try:
            struct.pack_into(">" + str(count) + parameter.format, raw, parameter.offset, *values)
        except struct.error as error:
            raise EditError(str(error)) from error
        return self._replace_entry(key, bytes(raw), f"Change {name}")

    def set_raw_byte(self, key: ObjectKey, offset: int, value: int) -> bool:
        obj = self.object(key)
        _integer(offset, 8, obj.byte_size - 1)
        raw = bytearray(obj.raw_data or b"")
        raw[offset] = _integer(value, 0, 255)
        return self._replace_entry(key, bytes(raw), f"Change byte 0x{offset:02X}")

    def revert_object(self, key: ObjectKey) -> bool:
        self.object(key)
        if key[0] in self._structures:
            initial = next(i.initial for i in self._structures[key[0]] if i.value == key[1])
            return self._replace_entry(key, initial, 'Revert object')
        original = self.original_map(key[0]).objects[key[1]]
        assert original.raw_data is not None
        return self._replace_entry(key, original.raw_data, "Revert object")
