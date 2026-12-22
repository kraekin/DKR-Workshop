"""New object types and shared object properties of an editing session. No Qt/OpenGL.

Part of EditSession (editing.py), which holds the data these methods use.
"""
from __future__ import annotations

import numpy as np

from src.core.edit_changes import AssetChange, CompoundChange, ObjectTypeSourceChange, SectionAppendChange
from src.core.edit_common import TRANSLATION, EditError, checked_integer as _integer
from src.core.object_dependencies import DefinitionUse, definition_dependencies
from src.core.materials import collidable_batch
from src.core.prop_merge import thin_posts
from src.core.rom import AssetType
from src.core.section_writer import rebuild_indexed
from src.core.export_report import AssetDiff
from src.core import object_types
from src.core.global_objects import ObjectResources, GlobalObjectPlan, edit_definition, field_for, validate_definition
from src.core.objects import ObjectDatabase, ObjectDefinition


class ObjectTypeEdits:
    """New object types and shared object properties of an editing session."""

    # New object types (object_types) ------------------------------------------------
    @property
    def object_header_count(self) -> int:
        return self.rom.count(AssetType.OBJECTS) + len(self._section_appends.get(AssetType.OBJECTS, ()))

    @property
    def object_translation(self) -> tuple[int, ...]:
        return object_types.read_translation(self.current_asset(TRANSLATION, 0))

    def object_type_source(self, header: int) -> int:
        """The stock header a header was copied from (itself for stock headers)."""
        return header if header < self.rom.count(AssetType.OBJECTS) else self._object_type_sources[header]

    def object_type_id(self, header: int) -> int:
        return self.object_translation.index(header)

    def free_object_ids(self) -> tuple[int, ...]:
        return object_types.free_ids(object_types.read_translation(self.rom.section(TRANSLATION)), self.object_translation)

    def _validate_object_type(self, header: int, raw: bytes) -> None:
        source = self._object_type_sources.get(header)
        if source is None or not 0 <= source < self.rom.count(AssetType.OBJECTS):
            raise EditError(f'New object type {header} has no source definition')
        try:
            object_types.with_name(raw, object_types.header_name(raw))
            original = self.rom.read_asset(AssetType.OBJECTS, source)
            base = object_types.compare_base(original, raw)
            if source == object_types.SOLID_HEADER:
                base = self._solid_base(base, raw)
            if original in self.object_resources.attachment_headers:
                self.object_resources.attachment_headers.add(base)  # Same rules as the header it copies.
            validate_definition(base, raw, self.object_resources)
        except ValueError as error:
            raise EditError(f'New object type {header}: {error}') from error

    def _solid_base(self, base: bytes, raw: bytes) -> bytes:
        """A solid type shows any model that isn't animated, not only ones like the original's."""
        for slot, model in enumerate(ObjectDefinition.from_bytes(raw, 0).model_ids):
            if self.object_resources.signature(0, model)[0]:
                raise EditError(f'model {model} is animated; a solid type needs a model without clips')
            base = edit_definition(base, f'model_{slot}', model)
        return base

    def solid_type_problem(self, source: int) -> str:
        """Why a type copied from this one can't collide with its real shape, or ''."""
        definition = self.database.definitions[source]
        if definition.model_type != 0 or not definition.model_ids:
            return 'This type has no 3D model.'
        if self.object_resources.signature(0, definition.model_ids[0])[0]:
            return 'Its model is animated.'
        if self._thin_model(definition):
            return ('Parts of its model are too thin at this size: racers would get stuck on them. '
                    'Place it as scenery and use Merge into track instead.')
        return ''

    def _thin_model(self, definition: ObjectDefinition) -> bool:
        """Whether racers can get stuck on a model that collides with its real shape."""
        segment = self.object_resources.library.model(definition.model_ids[0]).mesh.segments[0]
        faces = [segment.vertices[segment.indices[batch.faces_offset:end.faces_offset]]
                 for batch, end in zip(segment.batches, (*segment.batches[1:], segment.terminal_batch))
                 if collidable_batch(batch.flags)]
        return bool(faces) and bool(thin_posts(np.concatenate(faces) * definition.scale))

    def thin_solid_types(self) -> tuple[str, ...]:
        """Names of new solid types racers can get stuck on, at their current size."""
        return tuple(d.name for d in self.database.definitions[self.rom.count(AssetType.OBJECTS):]
                     if self.object_type_source(d.header_id) == object_types.SOLID_HEADER and self._thin_model(d))

    def _solid_header(self, source: int) -> bytes:
        """The solid stand-in header with the look of `source`."""
        problem = self.solid_type_problem(source)
        if problem:
            raise EditError(f'{self.database.definitions[source].name} can\'t be a solid type. {problem}')
        look = self.current_asset(AssetType.OBJECTS, source)
        raw = self.rom.read_asset(AssetType.OBJECTS, object_types.SOLID_HEADER)
        for key in object_types.SOLID_FIELDS:
            raw = edit_definition(raw, key, field_for(look, key).read(look))
        for slot in range(len(ObjectDefinition.from_bytes(raw, 0).model_ids)):
            raw = edit_definition(raw, f'model_{slot}', self.database.definitions[source].model_ids[0])
        return raw

    def _refresh_object_types(self) -> None:
        """Rebuild the object database from the current translation table and headers."""
        stock = self.rom.count(AssetType.OBJECTS)
        added = self._section_appends.get(AssetType.OBJECTS, ())
        definitions = self.database.definitions[:stock] + tuple(
            ObjectDefinition.from_bytes(raw, stock + i) for i, raw in enumerate(added))
        self.database = ObjectDatabase(self.object_translation, definitions)
        self._originals.clear()
        self._parsed.clear()
        self._object_catalog = None
        self._object_resources = None
        self._image_uses = None
        self._definition_uses = None

    def add_object_type(self, source: int, name: str, object_id: int | None = None, *, solid: bool = False) -> int:
        """Copy a definition into a new object type with an unused object ID; returns the ID. One undo step.

        A solid type keeps only the look of `source`: it becomes a copy of SOLID_HEADER, which the
        game collides with using the model's own triangles.
        """
        self._require_idle()
        _integer(source, 0, self.object_header_count - 1)
        if self.object_header_count >= object_types.MAX_HEADERS:
            raise EditError(f'The game has room for {object_types.MAX_HEADERS} object definitions')
        free = self.free_object_ids()
        if object_id is None:
            if not free:
                raise EditError('No unused object IDs are left')
            object_id = free[0]
        if object_id not in free:
            raise EditError(f'Object ID {object_id} is in use')
        root = object_types.SOLID_HEADER if solid else self.object_type_source(source)
        header_raw = self._solid_header(source) if solid else self.current_asset(AssetType.OBJECTS, source)
        try:
            raw = object_types.padded(object_types.with_name(header_raw, name))
        except ValueError as error:
            raise EditError(str(error)) from error
        header = self.object_header_count
        appends = self._section_appends.get(AssetType.OBJECTS, ()) + (raw,)
        table = list(self.object_translation)
        table[object_id] = header
        self._record_object_types(appends, object_types.write_translation(table), f'New object type {name}', source=root)
        return object_id

    def set_object_type(self, header: int, raw: bytes, label: str = '') -> bool:
        _integer(header, self.rom.count(AssetType.OBJECTS), self.object_header_count - 1)
        return self._replace_asset((AssetType.OBJECTS, header), raw, label or f'Edit object type {header}')

    def rename_object_type(self, header: int, name: str) -> bool:
        try:
            raw = object_types.with_name(self.current_asset(AssetType.OBJECTS, header), name)
        except ValueError as error:
            raise EditError(str(error)) from error
        return self.set_object_type(header, raw, f'Rename object type {header}')

    def check_object_types(self) -> None:
        try:
            object_types.check_object_types(self.rom.section(TRANSLATION), self.current_asset(TRANSLATION, 0),
                                            self.rom.count(AssetType.OBJECTS), self.object_header_count)
        except ValueError as error:
            raise EditError(str(error)) from error

    def remove_last_object_type(self) -> bool:
        """Remove the newest object type (earlier IDs never move); refused while anything uses it."""
        stock = self.rom.count(AssetType.OBJECTS)
        appends = self._section_appends.get(AssetType.OBJECTS, ())
        if not appends:
            raise EditError('No object types have been added')
        header = stock + len(appends) - 1
        object_id = self.object_type_id(header)
        for map_id in range(self.rom.count(AssetType.LEVEL_OBJECT_MAPS)):
            if any(obj.object_id == object_id for obj in self.current_map(map_id).objects):
                raise EditError(f'Object map {map_id} places this type; delete those objects first')
            if any(obj.definition.behavior_id == 49 and int(obj.value('objectIdToSpawn', -1)) == object_id
                   for obj in self.current_map(map_id).objects):
                raise EditError(f'An animation in object map {map_id} spawns this type')
        for level in self._catalog.levels:
            if self.level_header(level.index).skybox_id == header:
                raise EditError(f'{level.name} uses this type as its sky')
        table = list(self.object_translation)
        table[object_id] = object_types.UNMAPPED
        return self._record_object_types(appends[:-1], object_types.write_translation(table),
                                         f'Remove object type {header}')

    def _install_object_type_sources(self, sources: tuple[tuple[int, int], ...]) -> None:
        self._object_type_sources = dict(sources)

    def _record_object_types(self, appends: tuple[bytes, ...], translation: bytes, label: str, *,
                             source: int | None = None) -> bool:
        """`source` is the stock header that the newest type in `appends` was copied from."""
        self._require_idle()
        before_appends = self._section_appends.get(AssetType.OBJECTS, ())
        before_table = self.current_asset(TRANSLATION, 0)
        if appends == before_appends and translation == before_table:
            return False
        before_sources = tuple(self._object_type_sources.items())
        stock = self.rom.count(AssetType.OBJECTS)
        sources = tuple((h, s) for h, s in before_sources if h < stock + len(appends) - (source is not None))
        if source is not None:
            sources += (stock + len(appends) - 1, source),
        try:
            self._install_object_type_sources(sources)
            self._install_section_appends(AssetType.OBJECTS, appends)
            for i, raw in enumerate(appends):
                self._validate_object_type(self.rom.count(AssetType.OBJECTS) + i, raw)
            self._install_asset((TRANSLATION, 0), translation)
            self.check_object_types()
        except (EditError, ValueError) as error:
            self._assets[(TRANSLATION, 0)] = before_table
            if before_table == self.rom.section(TRANSLATION):
                self._assets.pop((TRANSLATION, 0), None)
            self._install_object_type_sources(before_sources)
            self._install_section_appends(AssetType.OBJECTS, before_appends)
            raise EditError(str(error)) from error
        changes = (SectionAppendChange(AssetType.OBJECTS, before_appends, appends, label),
                   ObjectTypeSourceChange(before_sources, sources, label),
                   AssetChange((TRANSLATION, 0), before_table, translation, label))
        self._history[self._cursor:] = [CompoundChange(changes, label)]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = (AssetType.OBJECTS, self.object_header_count - 1), None, ()
        return True

    def object_type_diff(self, header: int, raw: bytes, uses: dict) -> AssetDiff:
        from src.core.global_objects import definition_changes
        source = self._object_type_sources[header]
        base = object_types.compare_base(self.rom.read_asset(AssetType.OBJECTS, source), raw)
        use = uses.get(header)
        return AssetDiff(34, header, f'New object type {header}: {object_types.header_name(raw)} (new)', 0, len(raw), 0, len(raw),
            use.levels if use else (),
            (f'Object ID {self.object_type_id(header)}; copy of {source}: {self.database.definitions[source].name} '
             f'(behaviour {self.database.definitions[source].behavior}).',)
            + definition_changes(base, raw)
            + ((f'Placed instances: {use.instances}; maps: ' + ', '.join(map(str, use.maps))) if use and use.instances else 'Not placed yet.',))

    def _export_object_types(self, sections: list[bytes], diffs: list[AssetDiff], uses: dict) -> None:
        """Append new object headers to sections 33/34 and write the translation table (35)."""
        appended = self._section_appends.get(AssetType.OBJECTS, ())
        table = self.current_asset(TRANSLATION, 0)
        if not appended and table == self.rom.section(TRANSLATION):
            return
        self.check_object_types()
        stock = self.rom.count(AssetType.OBJECTS)
        if not uses:
            uses = self.definition_uses
        for offset, raw in enumerate(appended):
            self._validate_object_type(stock + offset, raw)
            diffs.append(self.object_type_diff(stock + offset, raw, uses))
        if appended:
            sections[33], sections[34] = rebuild_indexed(sections[33], sections[34], {}, appended, align_data=16)
        sections[int(TRANSLATION)] = table
        before = object_types.read_translation(self.rom.section(TRANSLATION))
        after = object_types.read_translation(table)
        diffs.append(AssetDiff(int(TRANSLATION), 0, 'Object ID table', len(table), len(table), len(table), len(table), (),
            tuple(f'Object ID {i}: unused → object type {b}' for i, (a, b) in enumerate(zip(before, after)) if a != b)))

    @property
    def definition_uses(self) -> dict[int, DefinitionUse]:
        if self._definition_uses is None:
            self._definition_uses = definition_dependencies(self.asset_source, self.database)
        return self._definition_uses

    @property
    def object_resources(self) -> ObjectResources:
        if self._object_resources is None:
            self._object_resources = ObjectResources(self.asset_source)
        return self._object_resources

    def apply_global_objects(self, plan: GlobalObjectPlan) -> bool:
        self._require_idle()
        if self._signature() != plan.signature or any(self.current_asset(AssetType.OBJECTS, i) != raw for i, raw in plan.before):
            raise EditError('Global-object preview is stale; preview again')
        for i, raw in plan.after:
            self._validate_asset((AssetType.OBJECTS, i), raw)
        # Exact final-layout preflight includes all existing project edits.
        from src.core.global_objects import plan_global_objects
        verified = plan_global_objects(self, dict(plan.after))
        return self._replace_assets({(AssetType.OBJECTS, i): raw for i, raw in verified.after}, 'Edit global object properties')
