"""Lossless object/header/material edits, projects and ROM rebuilding, without Qt/GL.

Layouts: include/level_object_entries.h, buildObjectMap.cpp, asset_loading.c.
Compression: DKRCompression.cpp. Checksums: local tools/n64crc.c:92-163.
"""
from __future__ import annotations

# SHA-1 preserves legacy ROM/project identifiers, never authentication. See docs/HASHING_SAFETY.md.

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import os
import struct
import tempfile
from typing import Any
from collections.abc import Callable

import numpy as np
import zlib

from src.core.objects import LevelObject, ObjectDatabase, ObjectMap, load_object_database, load_object_map
from src.core.object_models import AnimationClip, ObjectModel
from src.core import animation_clips
from src.core.object_dependencies import DefinitionUse, definition_dependencies
from src.core.rom import INDEX_TABLES, AssetTable, AssetType, LUT_END, LUT_START, REV1_SHA1, RomImage, parse_asset_lut
from src.core.section_writer import ROM_SIZES, SECTION_SPECS, SectionSpec, rebuild_indexed
from src.core.misc_tables import register_misc

register_misc()  # Phase 5: the MISC tables (src/core/misc_tables.py).
from src.core.ai_behaviour import register_ai_behaviour
register_ai_behaviour()  # Phase 6: AI behaviour presets (section 0).
from src.core.id_lists import register_id_lists
from src.core.particles import register_particles
register_id_lists()  # Phase 7: HUD, menu, weather and particle-sprite ID lists.
register_particles()  # Phase 7: particle descriptors and emitters (sections 41/43).
from src.core.fonts import register_fonts
from src.core.game_text import register_game_text
from src.core.menu_text import register_menu_text
register_fonts()  # Phase 8: font metrics (section 44).
register_menu_text()  # Phase 8: menu strings (sections 8/9).
register_game_text()  # Phase 8: textboxes and subtitles (sections 6/7).
from src.core.misc_tables import set_level_names
from src.core.export_report import AssetDiff, ExportReport, make_export_report
from src.core.level_header import LevelHeader, LevelNames, load_level_catalog
from src.core.level_settings import (LEVEL_FIELDS, FIELD_BY_KEY, LevelReferences,
                                     SettingValue, base_references, validate_header_edit, write_field, save_layout)
from src.core.research import FieldNote, RESULTS, research_fields
from src.core.level_model import LevelModel
from src.core.geometry import (VertexKey, Position, move_vertices, copy_geometry,
    geometry_changed, geometry_changes, runtime_track_bytes, verify_geometry_stream)
from src.core.materials import (MaterialEdit, TextureReference, texture_references,
                                edit_materials, material_changes)
from src.core.minimap import (SpriteReference, sprite_references, edit_minimap,
                              validate_model_edit, copy_minimap, minimap_changes)
from src.core.image_assets import (TEXTURE_SECTIONS, IMAGE_SECTIONS, unpack_texture, pack_texture,
    store_uncompressed, stored_uncompressed,
    texture_from_raw, replace_frame, validate_texture_edit, validate_sprite_edit, edit_anchor,
    edit_timing, sprite_canvas, split_sprite_png)
from src.core.image_usage import ImageUses, build_image_uses
from src.core import texture_editing
from src.core.materials import header_requirements
from src.core import object_types
from src.core.track_visibility import BakeOptions, BakeResult, bake_track, read_visibility, write_visibility
from src.core.textures import Texture, Pixels, SpriteAsset
from src.core.object_structure import (ObjectTemplate, EntryIdentity, MapState, StructureChange,
    MAX_IDENTITY, base_identities, identify, rebuild, validate_state, validate_capacity,
    catalog as object_catalog, diagnostics as structural_diagnostics)
from src.core.track_import import COMPILER_VERSION, validate_import_runtime
from src.core.track_controllers import Controller, find_controllers
from src.core import entry_limits
from src.core.track_segments import (import_project_version, validate_segmented_runtime, compress_segmented_track,
    track_budget_issues)
from src.core.track_artwork import texture_pool_refs, validate_custom_texture
from src.core.course import CoursePlan, preview_course_plan, validate_plan_current
from src.core.course_names import (NameFont, NamePlan, NameRecord, EDITABLE_LANGUAGES,
    load_name_fonts, validate_name_edit, plan_names, prepare_name_sections)
from src.core.global_objects import (ObjectResources, GlobalObjectPlan,
    validate_definition, definition_uses, global_diff)
from src.core.model_editing import (MODEL_ASSETS, ModelPlan, validate_asset as validate_object_art,
    prepare_sections as prepare_object_art, plan_models)

ObjectKey = tuple[int, int]
AssetKey = tuple[AssetType, int]
# Writable assets require format-specific validation before installation.
WRITABLE_FIXED_ASSETS: frozenset[AssetType] = frozenset({AssetType.LEVEL_HEADERS, AssetType.OBJECTS})
# Sections that take new entries through the image editor (not SECTION_SPECS).
IMAGE_APPEND_SECTIONS = frozenset((AssetType.TEXTURES_2D, AssetType.SPRITES))
TRANSLATION = AssetType.LEVEL_OBJECT_TRANSLATION_TABLE  # Object IDs of new object types (object_types).
WRITABLE_ASSETS = WRITABLE_FIXED_ASSETS | {AssetType.LEVEL_MODELS, AssetType.LEVEL_NAMES} | IMAGE_SECTIONS | MODEL_ASSETS


class EditError(ValueError):
    """Invalid edit, project or export destination."""


def _integer(value: object, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise EditError(f"Value must be an integer in {minimum}..{maximum}")
    return value


def compress_asset(raw: bytes) -> bytes:
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = struct.pack("<IB", len(raw), 9) + compressor.compress(raw) + compressor.flush()
    return packed + bytes((-len(packed)) % 16)


def compress_object_map(raw: bytes) -> bytes:
    return compress_asset(raw)


def n64_checksums(data: bytes | bytearray) -> tuple[int, int]:
    """Unsigned32 port of local n64crc.c; detect CIC from the preserved bootcode."""
    if len(data) < 0x101000:
        raise EditError("ROM is too short for N64 checksum verification")
    cic = {0x6170A4A1: 6101, 0x90BB6CB5: 6102, 0x0B050EE0: 6103,
           0x98BC2C86: 6105, 0xACC8580A: 6106}.get(zlib.crc32(data[0x40:0x1000]))
    seeds = {6101: 0xF8CA4DDC, 6102: 0xF8CA4DDC, 6103: 0xA3886759,
             6105: 0xDF26F436, 6106: 0x1FEA617A}
    if cic not in seeds:
        raise EditError("Unrecognized N64 bootcode/CIC")
    mask = 0xFFFFFFFF
    t1 = t2 = t3 = t4 = t5 = t6 = seeds[cic]
    for index, (word,) in enumerate(struct.iter_unpack(">I", data[0x1000:0x101000])):
        total = t6 + word
        if total > mask:
            t4 = (t4 + 1) & mask
        t6 = total & mask
        t3 ^= word
        shift = word & 31
        rotated = ((word << shift) | (word >> ((32 - shift) & 31))) & mask
        t5 = (t5 + rotated) & mask
        t2 ^= rotated if t2 > word else t6 ^ word
        extra = struct.unpack_from(">I", data, 0x750 + ((0x1000 + index * 4) & 255))[0] if cic == 6105 else t5
        t1 = (t1 + (extra ^ word)) & mask
    if cic == 6103:
        return ((t6 ^ t4) + t3) & mask, ((t5 ^ t2) + t1) & mask
    if cic == 6106:
        return ((t6 * t4) + t3) & mask, ((t5 * t2) + t1) & mask
    return t6 ^ t4 ^ t3, t5 ^ t2 ^ t1


def _raw_map(model: ObjectMap) -> bytes:
    return model.header + b"".join(obj.raw_data or b"" for obj in model.objects) + model.padding


def _assemble_rom(rom: RomImage, sections: tuple[bytes, ...], report: ExportReport) -> bytes:
    """Shared bounded byte assembly; callers separately authorize asset changes.

    The result has the report's ROM size. Growing past the original size adds
    0xFF bytes after the original end, matching the original padding.
    """
    if not report.can_export:
        raise EditError('; '.join(report.errors))
    size = report.rom_bytes or len(rom.data)
    if size < len(rom.data) or size % 4:
        raise EditError("Invalid exported ROM size")
    blob = b''.join(sections)
    end = LUT_END+len(blob)
    old_end = rom.sections[-1].end
    if end > size or any(value not in (0, 255) for value in rom.data[old_end:end]):
        raise EditError("Edited assets exceed the ROM's available padding")
    if size > len(rom.data) and any(value not in (0, 255) for value in rom.data[old_end:]):
        raise EditError("The original ROM has data after its assets; it cannot be grown")
    result = bytearray(rom.data) + b'\xff' * (size - len(rom.data))
    result[LUT_END:end] = blob
    if end < old_end:
        # Shrunk assets: refill the freed tail with the ROM's own padding byte.
        fill = rom.data[old_end] if old_end < len(rom.data) else 0xFF
        result[end:old_end] = bytes([fill]) * (old_end - end)
    relative = [0]
    for section in sections:
        relative.append(relative[-1]+len(section))
    struct.pack_into('>'+str(len(relative))+'I', result, LUT_START+4, *relative)
    struct.pack_into('>2I', result, 0x10, *n64_checksums(result))
    spans = parse_asset_lut(result, LUT_START, LUT_END)
    for span, expected in zip(spans, sections):
        if result[span.start:span.end] != expected:
            raise EditError('ROM export section validation failed')
    return bytes(result)


def _atomic_write(path: Path, payload: bytes, base_path: Path | None,
                  check: Callable[[Path], object] | None = None) -> Path:
    destination = path.resolve()
    if base_path is not None and destination == base_path.resolve():
        raise EditError("Choose a new file; the original ROM is read-only")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".dkr-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            # Reach the disk before the swap so a crash cannot leave a truncated file.
            stream.flush()
            os.fsync(stream.fileno())
        if check is not None:
            check(temporary)  # Raises to keep the file that is already there.
        temporary.replace(destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination


@dataclass(frozen=True)
class EditChange:
    key: ObjectKey
    before: bytes
    after: bytes
    label: str


@dataclass(frozen=True)
class MovePreview:
    key: ObjectKey
    before: bytes


@dataclass(frozen=True)
class AssetChange:
    key: AssetKey
    before: bytes
    after: bytes
    label: str


@dataclass(frozen=True)
class AssetGroupChange:
    keys: tuple[AssetKey, ...]
    before: tuple[bytes, ...]
    after: tuple[bytes, ...]
    label: str


@dataclass(frozen=True)
class TrackImportChange:
    index: int
    before: bytes
    before_base: bytes | None
    after: bytes
    after_base: bytes | None
    label: str
    before_textures: tuple[bytes, ...] | None = None
    after_textures: tuple[bytes, ...] | None = None
    removed_texture_edits: tuple[tuple[AssetKey, bytes], ...] = ()


@dataclass(frozen=True)
class SectionAppendChange:
    """New entries appended to a registered data section (section_writer)."""
    section: AssetType
    before: tuple[bytes, ...]
    after: tuple[bytes, ...]
    label: str


@dataclass(frozen=True)
class ModelAppendChange:
    """New object models: each a copy of the stock static model at that position (object_types)."""
    before: tuple[int, ...]
    after: tuple[int, ...]
    label: str


ClipRef = int | bytes  # A stock clip (animation asset ID) or new clip data.


@dataclass(frozen=True)
class ClipLayoutChange:
    """One model's clip list (animation_clips); None is the stock list."""
    model: int
    before: tuple[ClipRef, ...] | None
    after: tuple[ClipRef, ...] | None
    label: str


@dataclass(frozen=True)
class AnimatedModelChange:
    """New topology and vertex groups of an animated model together with its clips."""
    model: int
    before: bytes
    before_clips: tuple[ClipRef, ...] | None
    clip_edits: tuple[tuple[int, bytes], ...]  # In-place edits of the model's stock clips, dropped by the rebuild.
    after: bytes
    after_clips: tuple[ClipRef, ...] | None
    label: str


@dataclass(frozen=True)
class CompoundChange:
    """Several recorded changes undone and redone as one step (first change leads)."""
    changes: tuple[object, ...]
    label: str


@dataclass(frozen=True)
class GroupChange:
    keys: tuple[ObjectKey, ...]
    before: tuple[tuple[int, bytes], ...]
    after: tuple[tuple[int, bytes], ...]
    label: str


@dataclass(frozen=True)
class GroupPreview:
    keys: tuple[ObjectKey, ...]
    before: tuple[tuple[int, bytes], ...]
    label: str


@dataclass(frozen=True)
class ResearchChange:
    key: ObjectKey | None
    field: str
    before: FieldNote | str
    after: FieldNote | str
    label: str


# Undo history keeps whole asset copies; drop the oldest steps beyond this many bytes.
HISTORY_BUDGET = 256 * 1024 * 1024


def _change_size(change: object) -> int:
    """Approximate bytes held by one history entry (shared buffers counted once)."""
    seen: set[int] = set()
    total = 0
    stack = [change]
    while stack:
        item = stack.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, (bytes, bytearray)):
            total += len(item)
        elif isinstance(item, (tuple, list)):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif hasattr(item, '__dataclass_fields__'):
            stack.extend(getattr(item, name) for name in item.__dataclass_fields__)
    return total


class EditSession:
    """Verified base ROM, reversible existing-asset overlays and shared history."""

    def __init__(self, rom: RomImage, database: ObjectDatabase | None = None) -> None:
        if hashlib.sha1(rom.data, usedforsecurity=False).hexdigest() != REV1_SHA1:
            raise EditError("Editing requires the verified original USA Rev 1 base ROM")
        self.rom = rom
        self.database = database if database is not None else load_object_database(rom)
        self._originals: dict[int, ObjectMap] = {}
        self._modified: dict[int, bytes] = {}
        self._assets: dict[AssetKey, bytes] = {}
        self._track_imports: dict[int, bytes] = {}
        # Compiler version of imported baselines made by another compiler
        # version (from projects). Missing entries are COMPILER_VERSION.
        self._baseline_compilers: dict[bytes, int] = {}
        self._track_budget_cache: dict[bytes, tuple[tuple[str, ...], tuple[str, ...]]] = {}
        self._custom_textures: tuple[bytes, ...] = ()
        # Entries appended to registered data sections, after the ROM's own.
        self._section_appends: dict[AssetType, tuple[bytes, ...]] = {}
        self._object_type_sources: dict[int, int] = {}  # New header index -> stock header it was copied from.
        self._new_models: tuple[int, ...] = ()  # Stock model each new object model started as.
        # Models whose clip list differs from the stock one: stock clip IDs and new clip data, in order.
        self._clip_layouts: dict[int, tuple[ClipRef, ...]] = {}
        self._clip_table_cache: tuple[tuple[int, ...], tuple[ClipRef, ...]] | None = None
        self._current_models: dict[int, tuple[bytes, ObjectModel]] = {}
        # Bumped whenever a texture or sprite changes, so picture caches know to refresh.
        self.image_revision = 0
        # Size of the exported ROM; growing it is opt-in (section_writer.ROM_SIZES).
        self.rom_size = len(rom.data)
        self._custom_refs: tuple[TextureReference, ...] = ()
        self._model_originals: dict[int, bytes] = {}
        self._model_parsed: dict[int, tuple[bytes, LevelModel]] = {}
        self._material_refs: tuple[TextureReference, ...] | None = None
        self._minimap_refs: tuple[SpriteReference, ...] | None = None
        self._asset_packed_cache: dict[AssetKey, tuple[bytes, bytes]] = {}
        self._image_originals: dict[AssetKey, bytes] = {}
        self._image_uses: ImageUses | None = None
        self._definition_uses: dict[int, DefinitionUse] | None = None
        self._original_object_models: dict[int, ObjectModel] = {}
        self._parsed: dict[int, ObjectMap] = {}
        self._notes: dict[tuple[int, int, str], FieldNote] = {}
        self._structures: dict[int, tuple[EntryIdentity, ...]] = {}
        self._next_identity: dict[int, int] = {}
        self._object_catalog: tuple[ObjectTemplate, ...] | None = None
        self._name_fonts: tuple[bytes, tuple[NameFont,...]] | None = None
        self._block_cache: dict[AssetType, tuple[bytes, ...]] = {}
        self._object_resources: ObjectResources | None = None
        self.structure_warnings: tuple[str, ...] = ()
        self.experiment_name = ""
        self._history: list[EditChange | AssetChange | AssetGroupChange | TrackImportChange | CompoundChange | GroupChange | ResearchChange | StructureChange] = []
        self._cursor = 0
        self.history_budget = HISTORY_BUDGET
        self._move: MovePreview | None = None
        self._group: GroupPreview | None = None
        self._saved_signature = self._signature()
        self.last_key: ObjectKey | None = None
        self.last_asset_key: AssetKey | None = None
        self.last_keys: tuple[ObjectKey, ...] = ()
        # True after undo/redo of a step that changed both a track and object maps.
        self.last_maps_changed = False
        self.project_path: Path | None = None
        self.selected_level = 0
        self._report_cache: tuple[str, tuple[bytes, ...], ExportReport] | None = None
        self._packed_cache: dict[int, tuple[bytes, bytes]] = {}
        self._catalog = load_level_catalog(rom)
        self._share_level_names()
        self._level_references = base_references(rom, self._catalog, self.database)
        self.asset_source = EditedRom(self)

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

    @property
    def can_undo(self) -> bool:
        return self._cursor > 0

    @property
    def can_redo(self) -> bool:
        return self._cursor < len(self._history)

    @property
    def undo_label(self) -> str:
        return self._history[self._cursor - 1].label if self.can_undo else ""

    @property
    def redo_label(self) -> str:
        return self._history[self._cursor].label if self.can_redo else ""

    def _signature(self) -> str:
        digest = hashlib.sha256()
        for map_id, raw in sorted(self._modified.items()):
            digest.update(struct.pack(">I", map_id))
            digest.update(raw)
        for (section, index), raw in sorted(self._assets.items()):
            digest.update(struct.pack(">III", 0xFFFFFFFF, int(section), index))
            digest.update(raw)
        for index, baseline in sorted(self._track_imports.items()):
            digest.update(struct.pack('>II',0xFFFFFFFE,index))
            digest.update(baseline)
        for raw in self._custom_textures:
            digest.update(struct.pack('>II',0xFFFFFFFD,len(raw)))
            digest.update(raw)
        for section, entries in sorted(self._section_appends.items()):
            for raw in entries:
                digest.update(struct.pack('>III', 0xFFFFFFFC, int(section), len(raw)))
                digest.update(raw)
        if self.rom_size != len(self.rom.data):
            digest.update(struct.pack('>II', 0xFFFFFFFB, self.rom_size))
        if self._new_models:
            digest.update(struct.pack(f'>I{len(self._new_models)}I', 0xFFFFFFF9, *self._new_models))
        for model, layout in sorted(self._clip_layouts.items()):
            digest.update(struct.pack('>III', 0xFFFFFFF8, model, len(layout)))
            for ref in layout:
                digest.update(struct.pack('>Ii', 0, ref) if isinstance(ref, int) else struct.pack('>II', 1, len(ref)) + ref)
        for header in range(self.rom.count(AssetType.OBJECTS), self.object_header_count):
            digest.update(struct.pack('>III', 0xFFFFFFFA, header, self._object_type_sources.get(header, -1)))
        for map_id in sorted(self._structures):
            digest.update(struct.pack('>II', map_id, self._next_identity.get(map_id, len(self.original_map(map_id).objects))))
            for identity in self._structures[map_id]:
                template = identity.template
                digest.update(struct.pack('>4i', identity.value, template.object_id,
                    template.map_id if template.map_id is not None else -1,
                    template.entry_index if template.entry_index is not None else -1))
                digest.update(identity.initial)
        digest.update(json.dumps([self.experiment_name, [(key, note.text, note.result) for key, note in sorted(self._notes.items())]], ensure_ascii=True).encode())
        return digest.hexdigest()

    def note(self, key: ObjectKey, field: str) -> FieldNote:
        return self._notes.get((*key, field), FieldNote())

    def _install_research(self, key: ObjectKey | None, field: str, value: FieldNote | str) -> None:
        if key is None:
            self.experiment_name = str(value)
        elif isinstance(value, FieldNote):
            if value == FieldNote():
                self._notes.pop((*key, field), None)
            else:
                self._notes[(*key, field)] = value

    def set_note(self, key: ObjectKey, field: str, text: str, result: str = "Untested") -> bool:
        self._require_idle()
        if field not in {item.key for item in research_fields(self.object(key))}:
            raise EditError("Parameter does not exist on this object")
        if not isinstance(text, str) or len(text) > 20000 or result not in RESULTS:
            raise EditError("Notes require at most 20000 characters and a supported observation result")
        return self._change_research(key, field, FieldNote(text, result), "Edit parameter note")

    def set_experiment_name(self, name: str) -> bool:
        self._require_idle()
        if not isinstance(name, str) or len(name) > 200:
            raise EditError("Project label must be at most 200 characters")
        return self._change_research(None, "experiment", name, "Rename project label")

    def _change_research(self, key: ObjectKey | None, field: str, value: FieldNote | str, label: str) -> bool:
        before = self.note(key, field) if key is not None else self.experiment_name
        if before == value:
            return False
        self._install_research(key, field, value)
        self._history[self._cursor:] = [ResearchChange(key, field, before, value, label)]
        self._push_done()
        self.last_key, self.last_asset_key, self.last_keys = key, None, (key,) if key is not None else ()
        return True

    def current_asset(self, section: AssetType, index: int) -> bytes:
        original = self.original_asset(section, index)
        return self._assets.get((section, index), original)

    def stored_count(self, section: AssetType) -> int:
        """Entries the ROM itself stores for a registered section (no appended ones)."""
        if section in IMAGE_APPEND_SECTIONS:
            return self.rom.count(section)
        spec = self.section_spec(section)
        if spec.kind == "record":
            return 1
        if spec.kind == "blocks":
            return len(self._blocks(spec))
        return self.rom.count(section)

    def _blocks(self, spec: SectionSpec) -> tuple[bytes, ...]:
        cached = self._block_cache.get(spec.section)
        if cached is None:
            assert spec.split is not None and spec.table is not None
            cached = spec.split(self.rom.section(spec.table), self.rom.section(spec.section))
            self._block_cache[spec.section] = cached
        return cached

    def original_asset(self, section: AssetType, index: int) -> bytes:
        spec = SECTION_SPECS.get(section)
        if spec is not None and spec.kind == "blocks":
            blocks = self._blocks(spec)
            return blocks[_integer(index, 0, len(blocks) - 1)]
        if (spec is not None and spec.kind != "record" or section in IMAGE_APPEND_SECTIONS
                or section == AssetType.OBJECTS) and index >= self.rom.count(section):
            appended = self._section_appends.get(section, ())
            return appended[_integer(index - self.rom.count(section), 0, len(appended) - 1)]
        if section not in INDEX_TABLES:
            # Sections without a plain index table are one whole-section record.
            _integer(index, 0, 0)
            return self.rom.section(section)
        if section == AssetType.OBJECT_MODELS and index >= self.rom.count(section):
            # A new model's baseline is the stock model it was copied from.
            return self.original_asset(section, self._new_models[_integer(index - self.rom.count(section), 0, len(self._new_models) - 1)])
        if section in MODEL_ASSETS:
            key = section, index
            if key not in self._image_originals:
                self._image_originals[key] = self.rom.read_asset(section, index, decompress=True)
            return self._image_originals[key]
        if section == AssetType.TEXTURES_3D and index >= self.rom.count(section):
            offset = _integer(index-self.rom.count(section),0,len(self._custom_textures)-1)
            return self._custom_textures[offset]
        if section in TEXTURE_SECTIONS:
            key = section, index
            if key not in self._image_originals:
                self._image_originals[key] = unpack_texture(self.rom.read_asset(section, index))
            return self._image_originals[key]
        if section == AssetType.LEVEL_MODELS:
            if index not in self._model_originals:
                self._model_originals[index] = self.rom.read_asset(section, index, decompress=True)
            return self._model_originals[index]
        return self.rom.read_asset(section, index)

    @property
    def material_references(self) -> tuple[TextureReference, ...]:
        if self._material_refs is None:
            self._material_refs = texture_references(self.rom)
        return self._material_refs + self._custom_refs

    @property
    def custom_textures(self) -> tuple[bytes, ...]:
        return self._custom_textures

    def _set_texture_pool(self, textures: tuple[bytes, ...]) -> None:
        refs = texture_pool_refs(self.rom.count(AssetType.TEXTURES_3D),textures)
        self._custom_textures,self._custom_refs = textures,refs
        self._image_uses = None
        self._definition_uses = None

    def track_model(self, index: int) -> LevelModel:
        raw = self.current_asset(AssetType.LEVEL_MODELS, index)
        cached = self._model_parsed.get(index)
        if cached is None or cached[0] != raw:
            cached = raw, LevelModel.from_bytes(raw, model_id=index)
            self._model_parsed[index] = cached
        return cached[1]

    def track_base(self, index: int) -> bytes:
        return self._track_imports.get(index, self.original_asset(AssetType.LEVEL_MODELS,index))

    def imported_track(self, index: int) -> bool:
        return index in self._track_imports

    def track_import_version(self, index: int) -> int:
        baseline = self._track_imports.get(index)
        return self._baseline_version(index, baseline) if baseline is not None else 0

    def track_controllers(self, index: int) -> tuple[Controller, ...]:
        """Animators and texture scrollers in every level that uses this track model."""
        maps: dict[int, list[str]] = {}
        for level in self._catalog.levels:
            header = self.level_header(level.index)
            if header.geometry_id != index:
                continue
            for map_id in dict.fromkeys((header.object_map_id, header.secondary_object_map_id)):
                if map_id >= 0:
                    maps.setdefault(map_id, []).append(f'{level.index}: {level.name}')
        objects = [(obj, tuple(levels)) for map_id, levels in sorted(maps.items())
                   for obj in self.current_map(map_id).objects]
        return find_controllers(self.track_model(index), objects)

    def baseline_compiler(self, baseline: bytes) -> int:
        """Compiler version that produced an imported baseline."""
        return self._baseline_compilers.get(baseline, COMPILER_VERSION)

    def _baseline_version(self, index: int, baseline: bytes) -> int:
        # Baselines from another compiler version are checked structurally
        # when they are no longer byte-identical to today's compiler output.
        return import_project_version(self.original_asset(AssetType.LEVEL_MODELS,index),baseline,
            self.material_references,self.minimap_references,self.baseline_compiler(baseline)!=COMPILER_VERSION)

    def track_budget(self, raw: bytes) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Draw-command and main-memory errors/warnings for an imported track."""
        cached = self._track_budget_cache.get(raw)
        if cached is None:
            model = LevelModel.from_bytes(raw)
            cached = track_budget_issues(model, validate_import_runtime(model).byte_size)
            if len(self._track_budget_cache) > 8:
                self._track_budget_cache.clear()
            self._track_budget_cache[raw] = cached
        return cached

    def preview_track_import(self, index: int, raw: bytes, *, textures: tuple[bytes, ...] = ()) -> ExportReport:
        self._require_idle()
        if textures:
            previous = self._custom_textures
            try:
                self._set_texture_pool(previous+textures)
                report = self.preview_track_import(index,raw)
                uses = tuple(f'{l.index}: {l.name}' for l in self._catalog.levels if l.header.geometry_id==index)
                first = self.rom.count(AssetType.TEXTURES_3D)+len(previous)
                return replace(report,assets=tuple(replace(d,levels=uses) if d.section==2 and d.index>=first else d for d in report.assets))
            finally:
                self._set_texture_pool(previous)
        version=self._baseline_version(index,raw)
        from src.core.render_batches import rebatch_track
        raw = rebatch_track(raw, segmented=version == 10)
        sections,current_report = self._prepare_export()
        previous_layout_errors = make_export_report(self.rom, sections, current_report.assets, rom_size=self.rom_size).errors
        sections = list(sections)
        table = AssetTable.parse(sections[26],len(sections[27]))
        chunks: list[bytes] = []
        offsets = [0]
        packed = compress_segmented_track(raw) if version==10 else compress_asset(raw)
        verify_geometry_stream(raw, packed)
        for i in range(len(table)):
            span = table.span(i)
            chunk = packed if i==index else sections[27][span.start:span.end]
            chunks.append(chunk)
            offsets.append(offsets[-1]+len(chunk))
        chunks.append(sections[27][table.offsets[-1]:])
        lookup = bytearray(sections[26])
        struct.pack_into('>'+str(len(offsets))+'I',lookup,0,*offsets)
        sections[26],sections[27] = bytes(lookup),b''.join(chunks)
        original = self.rom.read_asset(AssetType.LEVEL_MODELS,index)
        uses = tuple(f'{l.index}: {l.name}' for l in self._catalog.levels if l.header.geometry_id==index)
        diff = AssetDiff(27,index,f'Imported track {index}',len(self.original_asset(AssetType.LEVEL_MODELS,index)),len(raw),
                         len(original),len(packed),uses,(f'Replacement with {len(LevelModel.from_bytes(raw).segments)} segment(s), generated collision and visibility.',))
        report = make_export_report(self.rom,tuple(sections),
            tuple(d for d in current_report.assets if (d.section,d.index)!=(27,index))+(diff,), rom_size=self.rom_size)
        # This model's budget checks describe the track being replaced: drop
        # them from the current report and check the candidate instead.
        label = f'Track model {index}: '
        current_report = replace(current_report, errors=tuple(e for e in current_report.errors if not e.startswith(label)),
            warnings=tuple(w for w in current_report.warnings if not w.startswith(label)))
        report = report.retain_validation_errors(current_report, previous_layout_errors)
        track_errors, track_warnings = self.track_budget(raw)
        report = replace(report, errors=report.errors+tuple(label+e for e in track_errors),
            warnings=tuple(dict.fromkeys((*report.warnings,*current_report.warnings,*(label+w for w in track_warnings)))))
        if not report.can_export:
            raise EditError('; '.join(report.errors))
        return report

    def _install_track_import(self, index: int, raw: bytes, baseline: bytes | None) -> None:
        previous = self._track_imports.get(index)
        if baseline is not None:
            self._baseline_version(index, baseline)
            self._track_imports[index] = baseline
        else:
            self._track_imports.pop(index,None)
        try:
            self._install_asset((AssetType.LEVEL_MODELS,index),raw)
        except ValueError:
            if previous is None:self._track_imports.pop(index,None)
            else:self._track_imports[index] = previous
            raise
        self._image_uses = None
        self._definition_uses = None

    def import_track(self, index: int, raw: bytes, *, textures: tuple[bytes, ...] = (),
                     entries: dict[ObjectKey, bytes] | None = None, remove: tuple[ObjectKey, ...] = (),
                     visibility: np.ndarray | None = None) -> bool:
        """Install an imported track; optionally retarget (entries) and delete (remove)
        objects that drive track geometry, all as one undo step. visibility: baked
        rows (bake_track) stored on top of the compiled baseline."""
        self.preview_track_import(index,raw,textures=textures)
        before = self.current_asset(AssetType.LEVEL_MODELS,index)
        baseline = self._track_imports.get(index)
        current = raw
        if visibility is not None:
            try:
                current = write_visibility(raw, visibility)
            except ValueError as error:
                raise EditError(str(error)) from error
        track_changed = not (before==current and baseline==raw and not textures)
        if not track_changed and not entries and not remove:
            return False
        pushed = 0
        if track_changed:
            previous = self._custom_textures
            try:
                if textures:self._set_texture_pool(previous+textures)
                self._install_track_import(index,current,raw)
            except ValueError:
                self._set_texture_pool(previous)
                raise
            self._history[self._cursor:] = [TrackImportChange(index,before,baseline,current,raw,'Import custom track and artwork' if textures else 'Import custom track',
                previous if textures else None,self._custom_textures if textures else None)]
            self._push_done()
            pushed += 1
        try:
            # Retarget before deleting: deletion renumbers later entries.
            if entries:
                pushed += self.apply_entries(dict(entries), 'Retarget track controllers')
            if remove:
                self.delete_objects(tuple(remove))
                pushed += 1
        except ValueError:
            for _ in range(pushed):
                self.undo()
            del self._history[self._cursor:]
            raise
        pushed = min(pushed, self._cursor)
        if pushed > 1:
            changes = tuple(self._history[self._cursor-pushed:self._cursor])
            count = len(dict.fromkeys((*(entries or {}), *remove)))
            label = f'{changes[0].label} and update {count} track controller(s)' if track_changed else changes[0].label
            self._history[self._cursor-pushed:self._cursor] = [CompoundChange(changes, label)]
            self._cursor -= pushed-1
        self.last_asset_key,self.last_key,self.last_keys = (AssetType.LEVEL_MODELS,index),None,()
        self.last_maps_changed = bool(entries or remove)
        return True

    def restore_stock_track(self, index: int) -> bool:
        self._require_idle()
        if index not in self._track_imports:
            return False
        before = self.current_asset(AssetType.LEVEL_MODELS,index)
        baseline = self._track_imports[index]
        original = self.original_asset(AssetType.LEVEL_MODELS,index)
        textures = self._custom_textures
        self._install_track_import(index,original,None)
        removed: tuple[tuple[AssetKey, bytes], ...] = ()
        try:
            if textures:
                first = self.rom.count(AssetType.TEXTURES_3D)
                # Retain the prefix through the last referenced ID. Never
                # renumber a texture used by another track/shared definition.
                last = max((i for (section, i), uses in self.image_uses.direct.items()
                            if section == AssetType.TEXTURES_3D and i >= first and uses), default=first-1)
                # Imported baselines are serialized too and must remain valid
                # for material reverts/project reload, even if their current
                # texture slots were reassigned to stock artwork.
                last = max(last, max((texture.texture_id for raw in self._track_imports.values()
                                      for texture in LevelModel.from_bytes(raw).textures), default=first-1))
                keep = min(len(textures), last-first+1)
                removed = tuple((key, raw) for key, raw in self._assets.items()
                                if key[0] == AssetType.TEXTURES_3D and key[1] >= first+keep)
                for key, _ in removed:
                    self._assets.pop(key)
                self._set_texture_pool(textures[:keep])
        except ValueError:
            self._set_texture_pool(textures)
            self._assets.update(removed)
            self._install_track_import(index, before, baseline)
            raise
        self._history[self._cursor:] = [TrackImportChange(index,before,baseline,original,None,'Restore stock track',
            textures, self._custom_textures, removed)]
        self._push_done()
        self.last_asset_key,self.last_key,self.last_keys = (AssetType.LEVEL_MODELS,index),None,()
        return True

    def edit_track_materials(self, index: int, edits: tuple[MaterialEdit, ...], label: str = "Edit track materials") -> bool:
        key = AssetType.LEVEL_MODELS, index
        try:
            current = self.current_asset(*key)
            raw = edit_materials(current, edits, self.material_references,
                original=copy_geometry(copy_minimap(self.track_base(index), current), current))
        except ValueError as error:
            raise EditError(str(error)) from error
        problems = self.track_header_problems(index, raw)
        if problems:
            raise EditError(problems[0])
        return self._replace_asset(key, raw, label)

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

    @property
    def object_model_count(self) -> int:
        return self.rom.count(AssetType.OBJECT_MODELS) + len(self._new_models)

    def object_model_source(self, index: int) -> int:
        """The stock model a model started as (itself for stock models)."""
        stock = self.rom.count(AssetType.OBJECT_MODELS)
        return index if index < stock else self._new_models[_integer(index - stock, 0, len(self._new_models) - 1)]

    def _install_new_models(self, sources: tuple[int, ...]) -> None:
        stock = self.rom.count(AssetType.OBJECT_MODELS)
        for index in range(stock + len(sources), stock + len(self._new_models)):
            self._assets.pop((AssetType.OBJECT_MODELS, index), None)  # Edits of removed models go with them.
        self._new_models = tuple(sources)
        for index in [m for m in self._clip_layouts if m >= stock + len(sources)]:
            del self._clip_layouts[index]  # Clips of removed models go with them.
        self._clip_table_cache = None
        self._original_object_models = {k: v for k, v in self._original_object_models.items() if k < stock}
        self._object_resources = None
        self._image_uses = None
        self._definition_uses = None
        self.image_revision += 1

    def add_object_model(self, source: int) -> int:
        """Copy a model into a new object model; returns its ID. Edit it like any model afterwards.

        The copy starts as the source's original model; an animated source's
        original clips are copied with it as new clips of the copy.
        """
        self._require_idle()
        source = self.object_model_source(_integer(source, 0, self.object_model_count - 1))
        if self.object_model_count >= object_types.MAX_MODELS:
            raise EditError(f'At most {object_types.MAX_MODELS - self.rom.count(AssetType.OBJECT_MODELS)} new object models')
        try:
            ObjectModel.from_bytes(self.original_asset(AssetType.OBJECT_MODELS, source), source)
        except ValueError as error:
            raise EditError(f'Model {source}: {error}') from error
        before = self._new_models
        label = f'New object model from {source}'
        clips = tuple(self.original_asset(AssetType.OBJECT_ANIMATIONS, i) for i in self.stock_clip_ids(source))
        self._install_new_models(before + (source,))
        changes: list[object] = [ModelAppendChange(before, self._new_models, label)]
        if clips:
            self._install_clip_layout(self.object_model_count - 1, clips)
            changes.append(ClipLayoutChange(self.object_model_count - 1, None, clips, label))
        self._history[self._cursor:] = [changes[0] if len(changes) == 1 else CompoundChange(tuple(changes), label)]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = (AssetType.OBJECT_MODELS, self.object_model_count - 1), None, ()
        return self.object_model_count - 1

    def remove_last_object_model(self) -> bool:
        """Remove the newest object model (earlier IDs never move); refused while a definition uses it."""
        self._require_idle()
        if not self._new_models:
            raise EditError('No object models have been added')
        index = self.object_model_count - 1
        users = [d.name for d in self.database.definitions if d.model_type == 0 and index in d.model_ids]
        if users:
            raise EditError(f'{users[0]} uses model {index}; point it at another model first')
        key = AssetType.OBJECT_MODELS, index
        changes: list[object] = []
        label = f'Remove object model {index}'
        if key in self._assets:
            changes.append(AssetChange(key, self._assets[key], self.original_asset(*key), label))
        if index in self._clip_layouts:
            # First, so undo (which runs backwards) has the mesh back before the clips made for it.
            changes.insert(0, ClipLayoutChange(index, self._clip_layouts[index], None, label))
        changes.append(ModelAppendChange(self._new_models, self._new_models[:-1], label))
        self._install_new_models(self._new_models[:-1])
        self._history[self._cursor:] = [changes[0] if len(changes) == 1 else CompoundChange(tuple(changes), label)]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = (AssetType.OBJECT_MODELS, max(index - 1, 0)), None, ()
        return True

    # --- Animation clips (Phase 13, animation_clips) ---------------------------------

    @property
    def _stock_animation_ids(self) -> tuple[int, ...]:
        if not hasattr(self, '_stock_anim_ids'):
            count = self.rom.count(AssetType.OBJECT_MODELS) + 1
            self._stock_anim_ids = struct.unpack_from(f'>{count}h', self.rom.section(AssetType.ANIMATION_IDS))
        return self._stock_anim_ids

    def stock_clip_ids(self, model: int) -> range:
        """Stock animation asset IDs of a model's original clips (none for new models)."""
        model = _integer(model, 0, self.object_model_count - 1)
        if model >= self.rom.count(AssetType.OBJECT_MODELS):
            return range(0)
        ids = self._stock_animation_ids
        return range(ids[model], ids[model + 1])

    def clip_layout(self, model: int) -> tuple[ClipRef, ...]:
        model = _integer(model, 0, self.object_model_count - 1)
        layout = self._clip_layouts.get(model)
        return tuple(self.stock_clip_ids(model)) if layout is None else layout

    def clip_count(self, model: int) -> int:
        return len(self.clip_layout(model))

    def clip_raw(self, model: int, index: int) -> bytes:
        """Current decoded data of one of a model's clips."""
        layout = self.clip_layout(model)
        ref = layout[_integer(index, 0, len(layout) - 1)]
        return self.current_asset(AssetType.OBJECT_ANIMATIONS, ref) if isinstance(ref, int) else ref

    def clip_stock_id(self, model: int, index: int) -> int | None:
        """The stock asset ID when the clip is an original one (edited in place), else None."""
        layout = self.clip_layout(model)
        ref = layout[_integer(index, 0, len(layout) - 1)]
        return ref if isinstance(ref, int) else None

    @property
    def clips_relaid(self) -> bool:
        """Whether any model's clip list differs from the stock list."""
        return bool(self._clip_layouts)

    def clip_list_changed(self, model: int) -> bool:
        """Whether a model's clips are not simply its original ones (a copy's are its source's)."""
        layout = self._clip_layouts.get(_integer(model, 0, self.object_model_count - 1))
        return layout is not None and layout != self._original_clips(model)

    def _original_clips(self, model: int) -> tuple[ClipRef, ...] | None:
        """The clip list a model starts with, as stored in _clip_layouts (None: the stock list)."""
        if model < self.rom.count(AssetType.OBJECT_MODELS):
            return None
        return tuple(self.original_asset(AssetType.OBJECT_ANIMATIONS, i)
                     for i in self.stock_clip_ids(self.object_model_source(model))) or None

    def clip_table(self) -> tuple[tuple[int, ...], tuple[ClipRef, ...]]:
        """First clip per model plus the end value, and every clip in export order."""
        if self._clip_table_cache is None:
            starts, flat = [0], []
            for model in range(self.object_model_count):
                flat.extend(self.clip_layout(model))
                starts.append(len(flat))
            self._clip_table_cache = tuple(starts), tuple(flat)
        return self._clip_table_cache

    def clip_ref_at(self, index: int) -> ClipRef:
        """The clip at an exported animation ID."""
        flat = self.clip_table()[1]
        return flat[_integer(index, 0, len(flat) - 1)]

    def current_object_model(self, model: int) -> ObjectModel:
        raw = self.current_asset(AssetType.OBJECT_MODELS, _integer(model, 0, self.object_model_count - 1))
        cached = self._current_models.get(model)
        if cached is None or cached[0] is not raw:
            cached = raw, ObjectModel.from_bytes(raw, model)
            self._current_models[model] = cached
        return cached[1]

    def _validate_clip_layout(self, model: int, layout: tuple[ClipRef, ...], parsed: ObjectModel | None = None) -> None:
        if not isinstance(layout, tuple):
            raise EditError('A clip list must be a tuple')
        if len(layout) > animation_clips.MAX_CLIPS:
            raise EditError(f'A model can have at most {animation_clips.MAX_CLIPS} clips (the clip number is a signed byte)')
        parsed = parsed or self.current_object_model(model)
        if layout and not parsed.animated_count:
            raise EditError(f'Model {model} has no animated vertex groups, so it cannot take clips')
        stock = self.stock_clip_ids(model)
        seen: set[int] = set()
        for position, ref in enumerate(layout):
            if isinstance(ref, int) and not isinstance(ref, bool):
                if ref not in stock or ref in seen:
                    raise EditError(f'Clip {position}: stock clip {ref} does not belong to model {model}')
                seen.add(ref)
                try:
                    AnimationClip.from_bytes(self.current_asset(AssetType.OBJECT_ANIMATIONS, ref), parsed)
                except ValueError as error:
                    raise EditError(f'Clip {position}: {error}') from error
            elif type(ref) is bytes:
                try:
                    animation_clips.validate_clip_data(parsed, ref)
                except ValueError as error:
                    raise EditError(f'Clip {position}: {error}') from error
            else:
                raise EditError('Clip list entries are stock clip IDs or clip data')

    def _install_clip_layout(self, model: int, layout: tuple[ClipRef, ...] | None) -> None:
        if layout is None or layout == tuple(self.stock_clip_ids(model)):
            self._clip_layouts.pop(model, None)
        else:
            self._validate_clip_layout(model, layout)
            self._clip_layouts[model] = layout
        self._clip_table_cache = None
        self._object_resources = None

    def _change_clips(self, model: int, layout: tuple[ClipRef, ...], label: str, *, prefix: tuple[object, ...] = ()) -> bool:
        self._require_idle()
        model = _integer(model, 0, self.object_model_count - 1)
        before = self._clip_layouts.get(model)
        if layout == self.clip_layout(model) and not prefix:
            return False
        self._validate_clip_layout(model, layout)
        if sum(len(self.clip_layout(m)) for m in range(self.object_model_count)) - self.clip_count(model) + len(layout) > 0x7FFF:
            raise EditError('More than 32767 animation clips in total')
        for ref in layout:
            if type(ref) is bytes:
                self._check_clip_storage(ref)
        self._install_clip_layout(model, layout)
        change = ClipLayoutChange(model, before, self._clip_layouts.get(model), label)
        self._history[self._cursor:] = [CompoundChange((*prefix, change), label) if prefix else change]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = (AssetType.OBJECT_MODELS, model), None, ()
        return True

    def _check_clip_storage(self, raw: bytes) -> None:
        from src.core.compression import CompressionError, audit_inplace_rare
        cached = self._asset_packed_cache.get((AssetType.OBJECT_ANIMATIONS, -1))
        if cached is not None and cached[0] == raw:
            return
        packed = compress_asset(raw)
        try:
            audit_inplace_rare(packed, workspace=len(raw) + animation_clips.CLIP_SLACK, slack=animation_clips.CLIP_SLACK)
        except CompressionError as error:
            raise EditError(f'This clip cannot be unpacked in place by the game: {error}') from error
        self._asset_packed_cache[(AssetType.OBJECT_ANIMATIONS, -1)] = (raw, packed)

    def add_clip(self, model: int, raw: bytes, index: int | None = None) -> int:
        """Insert a new clip (at the end by default); returns its clip number."""
        layout = list(self.clip_layout(model))
        index = len(layout) if index is None else _integer(index, 0, len(layout))
        layout.insert(index, raw)
        self._change_clips(model, tuple(layout), f'Add clip {index} to model {model}')
        return index

    def replace_clip(self, model: int, index: int, raw: bytes) -> bool:
        layout = list(self.clip_layout(model))
        index = _integer(index, 0, len(layout) - 1)
        ref = layout[index]
        if isinstance(ref, int) and raw == self.original_asset(AssetType.OBJECT_ANIMATIONS, ref):
            new: ClipRef = ref
        else:
            new = raw
        prefix: tuple[object, ...] = ()
        if isinstance(ref, int) and (AssetType.OBJECT_ANIMATIONS, ref) in self._assets and new != ref:
            # The in-place edit of the replaced stock clip goes with it.
            key = AssetType.OBJECT_ANIMATIONS, ref
            prefix = (AssetChange(key, self._assets[key], self.original_asset(*key), 'Replace clip'),)
            self._assets.pop(key)
        layout[index] = new
        try:
            return self._change_clips(model, tuple(layout), f'Replace clip {index} of model {model}', prefix=prefix)
        except EditError:
            for item in prefix:
                assert isinstance(item, AssetChange)
                self._assets[item.key] = item.before
            raise

    def remove_clip(self, model: int, index: int) -> bool:
        layout = list(self.clip_layout(model))
        del layout[_integer(index, 0, len(layout) - 1)]
        return self._change_clips(model, tuple(layout), f'Remove clip {index} of model {model}')

    def move_clip(self, model: int, index: int, target: int) -> bool:
        layout = list(self.clip_layout(model))
        index, target = _integer(index, 0, len(layout) - 1), _integer(target, 0, len(layout) - 1)
        layout.insert(target, layout.pop(index))
        return self._change_clips(model, tuple(layout), f'Move clip {index} of model {model} to {target}')

    def duplicate_clip(self, model: int, index: int) -> int:
        raw = self.clip_raw(model, index)
        return self.add_clip(model, raw, index + 1)

    def rebuild_animated_model(self, model: int, raw: bytes, clips: tuple[bytes, ...]) -> bool:
        """New topology and vertex groups for an animated model, with all of its clips, as one step."""
        self._require_idle()
        model = _integer(model, 0, self.object_model_count - 1)
        key = AssetType.OBJECT_MODELS, model
        if type(raw) is not bytes or not isinstance(clips, tuple) or not clips:
            raise EditError('An animated model rebuild needs the model and at least one clip')
        self._validate_asset(key, raw)
        try:
            parsed = ObjectModel.from_bytes(raw, model)
        except ValueError as error:
            raise EditError(str(error)) from error
        self._validate_clip_layout(model, clips, parsed)
        for clip in clips:
            self._check_clip_storage(clip)
        label = f'Rebuild animated model {model}'
        edits = tuple((ref, self._assets[(AssetType.OBJECT_ANIMATIONS, ref)]) for ref in self.stock_clip_ids(model)
                      if (AssetType.OBJECT_ANIMATIONS, ref) in self._assets)
        change = AnimatedModelChange(model, self.current_asset(*key), self._clip_layouts.get(model), edits, raw, clips, label)
        self._install_animated_model(change, undone=False)
        self._history[self._cursor:] = [change]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = key, None, ()
        return True

    def restore_object_model(self, model: int) -> bool:
        """The original mesh and clips together, as one step."""
        self._require_idle()
        model = _integer(model, 0, self.object_model_count - 1)
        key = AssetType.OBJECT_MODELS, model
        stock = self.stock_clip_ids(model)
        edits = tuple((ref, self._assets[(AssetType.OBJECT_ANIMATIONS, ref)]) for ref in stock
                      if (AssetType.OBJECT_ANIMATIONS, ref) in self._assets)
        clips = self._original_clips(model)
        before, before_clips = self.current_asset(*key), self._clip_layouts.get(model)
        original = self.original_asset(*key)
        if before == original and before_clips == clips and not edits:
            return False
        change = AnimatedModelChange(model, before, before_clips, edits, original, clips, f'Restore original model {model}')
        self._install_animated_model(change, undone=False)
        self._history[self._cursor:] = [change]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = key, None, ()
        return True

    def _install_animated_model(self, change: AnimatedModelChange, *, undone: bool) -> None:
        """Model bytes and clips that only fit together, installed as one (rebuild_animated_model)."""
        model = change.model
        raw, clips = (change.before, change.before_clips) if undone else (change.after, change.after_clips)
        for ref, edit in change.clip_edits:
            # In-place edits of the replaced stock clips go away with them, and come back on undo.
            key = AssetType.OBJECT_ANIMATIONS, ref
            if undone:
                self._assets[key] = edit
            else:
                self._assets.pop(key, None)
        self._install_model_with_clips(model, raw, clips)

    def _install_model_with_clips(self, model: int, raw: bytes, clips: tuple[ClipRef, ...] | None) -> None:
        """Model bytes and clips that only fit together (rebuild_animated_model)."""
        key = AssetType.OBJECT_MODELS, model
        if raw == self.original_asset(*key):
            self._assets.pop(key, None)
        else:
            self._assets[key] = raw
        self._clip_layouts.pop(model, None)
        self._install_clip_layout(model, clips)
        self._object_resources = None
        self._image_uses = None
        self._definition_uses = None

    def _validate_object_type(self, header: int, raw: bytes) -> None:
        source = self._object_type_sources.get(header)
        if source is None or not 0 <= source < self.rom.count(AssetType.OBJECTS):
            raise EditError(f'New object type {header} has no source definition')
        try:
            object_types.with_name(raw, object_types.header_name(raw))
            original = self.rom.read_asset(AssetType.OBJECTS, source)
            base = object_types.compare_base(original, raw)
            if original in self.object_resources.attachment_headers:
                self.object_resources.attachment_headers.add(base)  # Same rules as the header it copies.
            validate_definition(base, raw, self.object_resources)
        except ValueError as error:
            raise EditError(f'New object type {header}: {error}') from error

    def _refresh_object_types(self) -> None:
        """Rebuild the object database from the current translation table and headers."""
        from src.core.objects import ObjectDatabase, ObjectDefinition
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

    def add_object_type(self, source: int, name: str, object_id: int | None = None) -> int:
        """Copy a definition into a new object type with an unused object ID; returns the ID. One undo step."""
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
        root = self.object_type_source(source)
        try:
            raw = object_types.padded(object_types.with_name(self.current_asset(AssetType.OBJECTS, source), name))
        except ValueError as error:
            raise EditError(str(error)) from error
        header = self.object_header_count
        self._object_type_sources[header] = root
        appends = self._section_appends.get(AssetType.OBJECTS, ()) + (raw,)
        table = list(self.object_translation)
        table[object_id] = header
        self._record_object_types(appends, object_types.write_translation(table), f'New object type {name}')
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

    def _record_object_types(self, appends: tuple[bytes, ...], translation: bytes, label: str) -> bool:
        self._require_idle()
        before_appends = self._section_appends.get(AssetType.OBJECTS, ())
        before_table = self.current_asset(TRANSLATION, 0)
        if appends == before_appends and translation == before_table:
            return False
        try:
            self._install_section_appends(AssetType.OBJECTS, appends)
            for i, raw in enumerate(appends):
                self._validate_object_type(self.rom.count(AssetType.OBJECTS) + i, raw)
            self._install_asset((TRANSLATION, 0), translation)
            self.check_object_types()
        except (EditError, ValueError) as error:
            self._assets[(TRANSLATION, 0)] = before_table
            if before_table == self.rom.section(TRANSLATION):
                self._assets.pop((TRANSLATION, 0), None)
            self._install_section_appends(AssetType.OBJECTS, before_appends)
            raise EditError(str(error)) from error
        changes = (SectionAppendChange(AssetType.OBJECTS, before_appends, appends, label),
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

    def levels_using_track(self, index: int) -> tuple[int, ...]:
        return tuple(level for level in range(self.rom.count(AssetType.LEVEL_HEADERS))
                     if self.level_header(level).geometry_id == index)

    def track_header_problems(self, index: int, raw: bytes | None = None) -> list[str]:
        """Pulsing-light or colour-cycle batches the track did not have before, in a level without that entry."""
        model = LevelModel.from_bytes(raw if raw is not None else self.current_asset(AssetType.LEVEL_MODELS, index))
        pulse, colours = header_requirements(model)
        old_pulse, old_colours = header_requirements(LevelModel.from_bytes(self.original_asset(AssetType.LEVEL_MODELS, index)))
        new_colours = colours - old_colours
        problems: list[str] = []
        if not (pulse and not old_pulse) and not new_colours:
            return problems
        for level in self.levels_using_track(index):
            header = self.current_asset(AssetType.LEVEL_HEADERS, level)
            if pulse and not old_pulse and struct.unpack_from(">i", header, 0xAC)[0] == -1:
                problems.append(f"Level {level} has no pulsing light (Level settings → Environment); "
                                "the game would read a missing light for this track's pulsing batches")
            cycles = struct.unpack_from(">7i", header, 0x74)
            problems += [f"Level {level} has no colour cycle {c} (Level settings → Environment); the game would "
                         "read a missing colour for this track's batches" for c in sorted(new_colours) if cycles[c - 1] == -1]
        return problems

    def track_visibility(self, index: int) -> np.ndarray:
        """rows[camera segment, segment] for a track (see track_visibility)."""
        return read_visibility(self.current_asset(AssetType.LEVEL_MODELS, index))

    def set_track_visibility(self, index: int, rows: np.ndarray, label: str = "Edit track visibility") -> bool:
        key = AssetType.LEVEL_MODELS, index
        try:
            raw = write_visibility(self.current_asset(*key), rows)
        except ValueError as error:
            raise EditError(str(error)) from error
        return self._replace_asset(key, raw, label)

    def bake_track_visibility(self, index: int, options: BakeOptions = BakeOptions(), *,
                              progress: Callable[[int, int], None] | None = None,
                              cancelled: Callable[[], bool] | None = None) -> BakeResult:
        """Work out visibility rows for a track (does not change the project; see set_track_visibility)."""
        result = bake_track(self.current_asset(AssetType.LEVEL_MODELS, index), self.material_references, options,
                            progress=progress, cancelled=cancelled)
        if result is None:
            raise EditError("A one-segment track has no visibility to bake")
        return result

    def revert_track_materials(self, index: int) -> bool:
        key = AssetType.LEVEL_MODELS, index
        current = self.current_asset(*key)
        return self._replace_asset(key, copy_geometry(copy_minimap(self.track_base(index), current), current), f"Revert model {index} materials")

    def edit_track_geometry(self, index: int, keys: tuple[VertexKey, ...], delta: Position,
                            label: str = 'Move track geometry') -> bool:
        key = AssetType.LEVEL_MODELS, index
        try:
            raw = move_vertices(self.track_base(index), self.current_asset(*key), keys, delta)
        except ValueError as error:
            raise EditError(str(error)) from error
        return self._replace_asset(key, raw, label)

    def revert_track_geometry(self, index: int) -> bool:
        key = AssetType.LEVEL_MODELS, index
        return self._replace_asset(key, copy_geometry(self.current_asset(*key), self.track_base(index)),
                                   f'Revert model {index} geometry')

    def apply_track_geometry_preview(self, index: int, raw: bytes) -> bool:
        key = AssetType.LEVEL_MODELS, index
        if copy_geometry(self.current_asset(*key), raw) != raw:
            raise EditError('Geometry preview cannot change materials, minimap or other model bytes')
        return self._replace_asset(key, raw, 'Drag track geometry')

    @property
    def minimap_references(self) -> tuple[SpriteReference, ...]:
        if self._minimap_refs is None:
            self._minimap_refs = sprite_references(self.rom)
        return self._minimap_refs

    def edit_minimap(self, index: int, changes: dict[str, int | float]) -> bool:
        key = AssetType.LEVEL_MODELS, index
        try:
            raw = edit_minimap(self.current_asset(*key), changes, self.minimap_references)
        except ValueError as error:
            raise EditError(str(error)) from error
        return self._replace_asset(key, raw, f"Edit model {index} minimap")

    def revert_minimap(self, index: int) -> bool:
        key = AssetType.LEVEL_MODELS, index
        return self._replace_asset(key, copy_minimap(self.current_asset(*key), self.track_base(index)), f"Revert model {index} minimap")

    @property
    def image_uses(self) -> ImageUses:
        if self._image_uses is None:
            self._image_uses = build_image_uses(self.asset_source, self.database, dependencies=self.definition_uses)
        return self._image_uses

    @property
    def definition_uses(self) -> dict[int, DefinitionUse]:
        if self._definition_uses is None:
            self._definition_uses = definition_dependencies(self.asset_source, self.database)
        return self._definition_uses

    def original_object_model(self, index: int) -> ObjectModel:
        if index not in self._original_object_models:
            self._original_object_models[index] = ObjectModel.from_bytes(
                self.original_asset(AssetType.OBJECT_MODELS, index), index)
        return self._original_object_models[index]

    def image_texture(self, section: AssetType, index: int) -> Texture:
        if section not in TEXTURE_SECTIONS:
            raise EditError("Choose an existing 2D or 3D texture")
        return texture_from_raw(self.current_asset(section, index), index, self.rom.section(AssetType.EMPTY_14))

    def image_updates(self, section: AssetType, index: int, frame: int, pixels: Pixels) -> dict[AssetKey, bytes]:
        """Prepare and validate before changing history, including all sprite tiles."""
        if section == AssetType.SPRITES:
            canvas = sprite_canvas(self.asset_source, index, frame)
            tiles = split_sprite_png(canvas, pixels)
            updates = {(AssetType.TEXTURES_2D, tile): replace_frame(self.current_asset(AssetType.TEXTURES_2D, tile), 0, p,
                palettes=self.rom.section(AssetType.EMPTY_14)) for tile, p in tiles.items()}
        elif section in TEXTURE_SECTIONS:
            updates = {(section, index): replace_frame(self.current_asset(section, index), frame, pixels,
                palettes=self.rom.section(AssetType.EMPTY_14))}
        else:
            raise EditError("Image import is not enabled for that asset")
        for key, raw in updates.items():
            self._validate_asset(key, raw)
        return updates

    def import_image(self, section: AssetType, index: int, frame: int, pixels: Pixels) -> bool:
        return self.apply_image_updates(self.image_updates(section, index, frame, pixels), f"Import {section.name} {index} frame {frame} PNG")

    def apply_image_updates(self, updates: dict[AssetKey, bytes], label: str) -> bool:
        """Image edits as one step; entries added in this project are rewritten where they live."""
        appends: dict[AssetType, tuple[bytes, ...]] = {}
        assets: dict[AssetKey, bytes] = {}
        for key, raw in updates.items():
            section, index = key
            if section in IMAGE_APPEND_SECTIONS and index >= self.rom.count(section):
                entries = list(appends.get(section, self.section_appends(section)))
                entries[_integer(index - self.rom.count(section), 0, len(entries) - 1)] = raw
                appends[section] = tuple(entries)
            else:
                assets[key] = raw
        if not appends:
            return self._replace_assets(assets, label)
        return self._record_image_changes(appends, assets, label)

    def set_sprite_anchor(self, index: int, x: int, y: int) -> bool:
        key = AssetType.SPRITES, index
        return self.apply_image_updates({key: edit_anchor(self.current_asset(*key), x, y)}, f"Sprite {index} anchor")

    def set_texture_timing(self, section: AssetType, index: int, value: int) -> bool:
        if section not in TEXTURE_SECTIONS:
            raise EditError("Sprites have no stored timing field; choose a texture entry")
        key = section, index
        return self.apply_image_updates({key: edit_timing(self.current_asset(*key), value)}, f"Texture {index} timing")

    def revert_image(self, section: AssetType, index: int) -> bool:
        if index >= self.rom.count(section):
            raise EditError("New entries have no original; remove them instead")
        keys = {(section, index)}
        if section == AssetType.SPRITES:
            # Both the original tiles and the ones the sprite points at now (it may use new tiles).
            for raw in (self.original_asset(section, index), self.current_asset(section, index)):
                sprite = SpriteAsset.from_bytes(raw)
                keys.update((AssetType.TEXTURES_2D, i) for i in range(sprite.base_texture_id, sprite.base_texture_id + sprite.frame_offsets[-1])
                            if i < self.rom.count(AssetType.TEXTURES_2D))
        elif section not in TEXTURE_SECTIONS:
            raise EditError("Choose a texture or sprite")
        return self._replace_assets({key: self.original_asset(*key) for key in keys}, f"Revert {section.name} {index} artwork")

    def _validate_asset(self, key: AssetKey, raw: bytes) -> None:
        if key[0] == TRANSLATION:
            _integer(key[1], 0, 0)
            try:
                object_types.validate_translation(self.rom.section(TRANSLATION), raw, self.rom.count(AssetType.OBJECTS))
            except ValueError as error:
                raise EditError(str(error)) from error
            return
        if key[0] == AssetType.OBJECTS and key[1] >= self.rom.count(AssetType.OBJECTS):
            self._validate_object_type(key[1], raw)
            return
        spec = SECTION_SPECS.get(key[0])
        if spec is not None and key[0] not in WRITABLE_ASSETS:
            self._validate_section_entry(spec, key[1], raw)
            return
        if key[0] not in WRITABLE_ASSETS:
            raise EditError("Editing this asset type is not enabled")
        if key[0] in MODEL_ASSETS:
            validate_object_art(self, key, raw)
            return
        if key[0] == AssetType.LEVEL_NAMES:
            validate_name_edit(self.original_asset(*key),raw,self.name_fonts)
            return
        if key[0] == AssetType.OBJECTS:
            validate_definition(self.original_asset(*key), raw, self.object_resources)
            return
        if key[0] in TEXTURE_SECTIONS:
            self._validate_texture(key, raw)
            return
        if key[0] == AssetType.SPRITES:
            try:
                validate_sprite_edit(self.original_asset(*key), raw)
            except ValueError:
                try:
                    texture_editing.validate_sprite_entry(raw, self.section_count(AssetType.TEXTURES_2D))
                except ValueError as error:
                    raise EditError(str(error)) from error
            return
        if len(raw) != len(self.track_base(key[1]) if key[0]==AssetType.LEVEL_MODELS else self.original_asset(*key)):
            raise EditError("Decoded asset length must stay unchanged")
        if key[0] == AssetType.LEVEL_HEADERS:
            try:
                validate_header_edit(self.rom.read_asset(*key), raw, self.level_references(key[1]))
            except ValueError as error:
                raise EditError(str(error)) from error
        elif key[0] == AssetType.LEVEL_MODELS:
            try:
                model = validate_model_edit(self.track_base(key[1]), raw, self.material_references, self.minimap_references, allow_geometry=True)
                if key[1] in self._track_imports:
                    validate_import_runtime(model)
                    if self.track_import_version(key[1])==10:
                        validate_segmented_runtime(model,LevelModel.from_bytes(self.track_base(key[1])))
            except ValueError as error:
                raise EditError(str(error)) from error
        elif key[0] in TEXTURE_SECTIONS:
            validate_texture_edit(self.original_asset(*key), raw, self.rom.section(AssetType.EMPTY_14))
        elif key[0] == AssetType.SPRITES:
            validate_sprite_edit(self.original_asset(*key), raw)

    def _validate_texture(self, key: AssetKey, raw: bytes) -> None:
        """Pixel/timing edits keep the stored layout; rebuilds must be canonical and loadable."""
        palettes = self.rom.section(AssetType.EMPTY_14)
        original = self.original_asset(*key)
        try:
            validate_texture_edit(original, raw, palettes)
            return
        except ValueError:
            pass
        try:
            texture_editing.validate_rebuilt(raw, original=original, palettes=palettes,
                                             model_users=self.texture_model_users(*key))
        except ValueError as error:
            raise EditError(f"{key[0].name.replace('_', ' ').title()} {key[1]}: {error}") from error

    # Registered data sections (section_writer.SECTION_SPECS) ---------------

    def _share_level_names(self) -> None:
        """Level names for MISC row labels and export-report lines."""
        set_level_names({level.index: level.name for level in self._catalog.levels})

    def section_spec(self, section: AssetType) -> SectionSpec:
        try:
            return SECTION_SPECS[section]
        except KeyError as error:
            raise EditError(f"Editing {section.name} is not enabled") from error

    def section_count(self, section: AssetType) -> int:
        """Entries in a section, including appended ones."""
        return self.stored_count(section) + len(self._section_appends.get(section, ()))

    def section_appends(self, section: AssetType) -> tuple[bytes, ...]:
        return self._section_appends.get(section, ())

    def _validate_section_entry(self, spec: SectionSpec, index: int, raw: bytes) -> None:
        if type(raw) is not bytes:
            raise EditError("Section entries are bytes")
        if spec.kind == "record":
            _integer(index, 0, 0)
        else:
            _integer(index, 0, self.section_count(spec.section) - 1)
        appended = index >= self.stored_count(spec.section)
        original = b"" if appended else self.original_asset(spec.section, index)
        if spec.kind in ("fixed", "record") and len(raw) != len(original):
            raise EditError(f"{spec.label} entries keep their size ({len(original)} B)")
        if len(raw) % spec.unit:
            raise EditError(f"{spec.label} entries are whole {spec.unit}-byte words")
        check = spec.validate_append if appended else spec.validate
        try:
            if check is not None:
                check(self, index, original, raw)
        except ValueError as error:
            raise EditError(str(error)) from error

    def set_section_entry(self, section: AssetType, index: int, raw: bytes, label: str = "") -> bool:
        """Replace one entry of a registered section, as one undoable step."""
        spec = self.section_spec(section)
        label = label or f"Edit {spec.label} {index}"
        if index >= self.stored_count(section):
            self._validate_section_entry(spec, index, raw)
            entries = list(self.section_appends(section))
            entries[index - self.stored_count(section)] = raw
            return self.set_section_appends(section, tuple(entries), label)
        return self._replace_asset((section, index), raw, label)

    def set_section_entries(self, section: AssetType, updates: dict[int, bytes], label: str) -> bool:
        """Replace several stored entries of one section as one undoable step."""
        spec = self.section_spec(section)
        if any(i >= self.stored_count(section) for i in updates):
            raise EditError("Change appended entries one at a time")
        return self._replace_assets({(section, i): raw for i, raw in updates.items()}, label)

    def revert_section_entry(self, section: AssetType, index: int) -> bool:
        spec = self.section_spec(section)
        if index >= self.stored_count(section):
            raise EditError("Appended entries have no original; remove them instead")
        return self._replace_asset((section, index), self.original_asset(section, index),
                                   f"Revert {spec.label} {index}")

    def _install_section_appends(self, section: AssetType, entries: tuple[bytes, ...]) -> None:
        if section == AssetType.OBJECTS:
            if entries:
                self._section_appends[section] = entries
            else:
                self._section_appends.pop(section, None)
            self._refresh_object_types()
            return
        if section in IMAGE_APPEND_SECTIONS:
            self.image_revision += 1
        if section == AssetType.SPRITES:
            self._image_uses = None  # Sprite tiles are image uses.
            self._object_resources = None  # Cached sprite signatures (frame counts).
        if entries:
            self._section_appends[section] = entries
        else:
            self._section_appends.pop(section, None)

    def set_section_appends(self, section: AssetType, entries: tuple[bytes, ...], label: str) -> bool:
        """Set every appended entry of a section (the ROM's own entries stay)."""
        self._require_idle()
        spec = self.section_spec(section)
        if spec.max_appends == 0 and entries:
            raise EditError(f"{spec.label} cannot have new entries")
        if len(entries) > spec.max_appends:
            raise EditError(f"{spec.label} holds at most {spec.max_appends} new entries")
        before = self.section_appends(section)
        if tuple(entries) == before:
            return False
        base = self.rom.count(section)
        self._install_section_appends(section, tuple(entries))
        try:
            for offset, raw in enumerate(entries):
                self._validate_section_entry(spec, base + offset, raw)
        except EditError:
            self._install_section_appends(section, before)
            raise
        self._history[self._cursor:] = [SectionAppendChange(section, before, tuple(entries), label)]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = (section, base + max(len(entries), 1) - 1), None, ()
        return True

    def append_section_entry(self, section: AssetType, raw: bytes, label: str = "") -> int:
        """Append one entry; returns its index."""
        spec = self.section_spec(section)
        entries = self.section_appends(section) + (raw,)
        self.set_section_appends(section, entries, label or f"Add {spec.label}")
        return self.rom.count(section) + len(entries) - 1

    # New and rebuilt textures and sprites (Phase 10) ----------------------------------------

    def texture_model_users(self, section: AssetType, index: int) -> tuple[str, ...]:
        """Track geometry and object models that use a 3D texture (their UVs are in texels)."""
        if section != AssetType.TEXTURES_3D:
            return ()
        return tuple(sorted(use for use in self.image_uses.direct.get((section, index), ())
                            if use.startswith(("Geometry ", "Object model "))))

    def _validate_image_append(self, section: AssetType, index: int, raw: bytes) -> None:
        if type(raw) is not bytes:
            raise EditError("Image entries are bytes")
        try:
            if section == AssetType.TEXTURES_2D:
                texture_editing.validate_rebuilt(raw, original=None, palettes=self.rom.section(AssetType.EMPTY_14))
            elif section == AssetType.SPRITES:
                texture_editing.validate_sprite_entry(raw, self.section_count(AssetType.TEXTURES_2D))
            else:
                raise EditError("New entries are 2D textures or sprites")
        except ValueError as error:
            raise EditError(f"New {section.name.replace('_', ' ').lower()} {index}: {error}") from error

    def _image_append_change(self, section: AssetType, entries: tuple[bytes, ...], label: str) -> SectionAppendChange | None:
        """Install and check a section's new image entries; the change to record (None: unchanged)."""
        limit = texture_editing.MAX_NEW_TEXTURES if section == AssetType.TEXTURES_2D else texture_editing.MAX_NEW_SPRITES
        if section not in IMAGE_APPEND_SECTIONS:
            raise EditError("New entries are 2D textures or sprites")
        if len(entries) > limit:
            raise EditError(f"At most {limit} new {section.name.replace('_', ' ').lower()} entries")
        if self.rom.count(section) + len(entries) > 0x7FFF:
            raise EditError("Texture IDs are 15-bit")
        before = self.section_appends(section)
        if tuple(entries) == before:
            return None
        self._install_section_appends(section, tuple(entries))
        try:
            base = self.rom.count(section)
            for offset, raw in enumerate(entries):
                if offset >= len(before) or before[offset] != raw:
                    self._validate_image_append(section, base + offset, raw)
        except EditError:
            self._install_section_appends(section, before)
            raise
        return SectionAppendChange(section, before, tuple(entries), label)

    def _record_image_changes(self, appends: dict[AssetType, tuple[bytes, ...]], assets: dict[AssetKey, bytes],
                              label: str) -> bool:
        """New entries plus stored-entry rebuilds as one undoable step (tiles before sprites)."""
        self._require_idle()
        changes: list[object] = []
        try:
            for section in sorted(appends, key=lambda s: s != AssetType.TEXTURES_2D):
                change = self._image_append_change(section, appends[section], label)
                if change is not None:
                    changes.append(change)
            keys = tuple(sorted(key for key, raw in assets.items() if self.current_asset(*key) != raw))
            if keys:
                before = tuple(self.current_asset(*key) for key in keys)
                for key in keys:
                    self._validate_asset(key, assets[key])
                for key in keys:
                    self._install_asset(key, assets[key])
                changes.append(AssetGroupChange(keys, before, tuple(assets[key] for key in keys), label))
                self._check_list_frames(set(keys))
        except (EditError, ValueError) as error:
            for change in reversed(changes):
                self._undo_change(change)
            raise EditError(str(error)) from error
        if not changes:
            return False
        self._history[self._cursor:] = [changes[0] if len(changes) == 1 else CompoundChange(tuple(changes), label)]
        self._push_done()
        last = next((c for c in reversed(changes) if isinstance(c, SectionAppendChange)), None)
        if last is not None:
            self.last_asset_key = last.section, self.rom.count(last.section) + max(len(last.after), 1) - 1
        else:
            self.last_asset_key = keys[0]
        self.last_key, self.last_keys = None, ()
        return True

    def rebuild_texture(self, section: AssetType, index: int, raw: bytes, label: str = "") -> bool:
        """Replace a texture with a rebuilt one (size, format, alpha, frames, timing)."""
        if section not in TEXTURE_SECTIONS:
            raise EditError("Choose a 2D or 3D texture")
        label = label or f"Rebuild {section.name.replace('_', ' ').lower()} {index}"
        if index >= self.rom.count(section):
            if section != AssetType.TEXTURES_2D:
                raise EditError("Only new 2D textures can be rebuilt here")
            entries = list(self.section_appends(section))
            entries[index - self.rom.count(section)] = raw
            return self._record_image_changes({section: tuple(entries)}, {}, label)
        return self._record_image_changes({}, {(section, index): raw}, label)

    def add_texture(self, raw: bytes, label: str = "Add 2D texture") -> int:
        """Append a new 2D texture; returns its ID."""
        entries = self.section_appends(AssetType.TEXTURES_2D) + (raw,)
        self._record_image_changes({AssetType.TEXTURES_2D: entries}, {}, label)
        return self.rom.count(AssetType.TEXTURES_2D) + len(entries) - 1

    def sprite_plan(self, build: texture_editing.SpriteBuild, index: int | None = None
                    ) -> tuple[dict[AssetType, tuple[bytes, ...]], dict[AssetKey, bytes], int]:
        """Where a built sprite's tiles go and its entry: (appends, stored rebuilds, sprite ID).

        Replacing a ROM sprite reuses its own tiles in place when the new artwork
        needs no more of them (stock tiles belong to one sprite each); otherwise
        the tiles are added as new 2D textures and the sprite points at them.
        """
        tiles = build.tiles
        textures_2d = AssetType.TEXTURES_2D
        appends: dict[AssetType, tuple[bytes, ...]] = {}
        assets: dict[AssetKey, bytes] = {}
        stock = self.rom.count(AssetType.SPRITES)
        if index is not None and index < stock:
            current = texture_editing.validate_sprite_entry(self.current_asset(AssetType.SPRITES, index),
                                                            self.section_count(textures_2d))
            own = current.frame_offsets[-1]
            first = current.base_texture_id
            if len(tiles) <= own and first + own <= self.rom.count(textures_2d):
                for n, raw in enumerate(tiles):
                    assets[(textures_2d, first + n)] = raw
                base = first
            else:
                base = self.section_count(textures_2d)
                appends[textures_2d] = self.section_appends(textures_2d) + tiles
            assets[(AssetType.SPRITES, index)] = texture_editing.sprite_entry(base, build.offsets, build.anchor)
            return appends, assets, index
        base = self.section_count(textures_2d)
        appends[textures_2d] = self.section_appends(textures_2d) + tiles
        entry = texture_editing.sprite_entry(base, build.offsets, build.anchor)
        sprites = list(self.section_appends(AssetType.SPRITES))
        if index is None:
            sprites.append(entry)
            index = stock + len(sprites) - 1
        else:
            sprites[index - stock] = entry
        appends[AssetType.SPRITES] = tuple(sprites)
        return appends, assets, index

    def add_sprite(self, build: texture_editing.SpriteBuild, label: str = "Add sprite") -> int:
        appends, assets, index = self.sprite_plan(build)
        self._record_image_changes(appends, assets, label)
        return index

    def replace_sprite(self, index: int, build: texture_editing.SpriteBuild, label: str = "") -> bool:
        appends, assets, _ = self.sprite_plan(build, index)
        return self._record_image_changes(appends, assets, label or f"Replace sprite {index} artwork")

    def set_sprite_entry(self, index: int, raw: bytes, label: str = "") -> bool:
        """Edit a sprite's frame table, base texture or anchor directly."""
        label = label or f"Edit sprite {index} frames"
        stock = self.rom.count(AssetType.SPRITES)
        if index >= stock:
            sprites = list(self.section_appends(AssetType.SPRITES))
            sprites[index - stock] = raw
            return self._record_image_changes({AssetType.SPRITES: tuple(sprites)}, {}, label)
        return self._record_image_changes({}, {(AssetType.SPRITES, index): raw}, label)

    def _image_list_slots(self) -> list[tuple[str, AssetKey, tuple[str, int]]]:
        """(slot name, current asset, original slot art) for texture and sprite slots of the HUD, menu and weather lists."""
        from src.core import id_lists
        rows = []
        for section, schema in ((AssetType.HUD_ELEMENT_IDS, id_lists.HUD), (AssetType.MENU_ELEMENT_IDS, id_lists.MENU),
                                (AssetType.WEATHER_PARTICLES, id_lists.WEATHER)):
            raw, original = self.current_asset(section, 0), self.original_asset(section, 0)
            for record in range(schema.count):
                art = schema.thumbnail(raw, record)
                if not art or art[0] not in ("texture", "sprite"):
                    continue
                kind, ident = art
                key = (AssetType.SPRITES, ident) if kind == "sprite" else (
                    AssetType.TEXTURES_3D if ident & 0x8000 else AssetType.TEXTURES_2D, ident & 0x7FFF)
                rows.append((f"{schema.title}: {schema.label(record, raw)}", key, schema.thumbnail(original, record)))
        return rows

    def _check_list_frames(self, changed: set[AssetKey]) -> None:
        """HUD, menu and weather slots step through frames: an edited asset keeps the frames its slot had."""
        if not any(key[0] in IMAGE_SECTIONS for key in changed):
            return
        from src.core.textures import load_sprite, load_texture
        for name, key, original in self._image_list_slots():
            if key not in changed or not original or original[0] not in ("texture", "sprite"):
                continue
            kind, ident = original
            if kind == "sprite":
                need = load_sprite(self.rom, ident).frame_count
            else:
                need = len(load_texture(self.rom, ident & 0x7FFF, asset_type=AssetType.TEXTURES_3D if ident & 0x8000 else AssetType.TEXTURES_2D).frames)
            have = (load_sprite(self.asset_source, key[1]).frame_count if key[0] == AssetType.SPRITES
                    else len(load_texture(self.asset_source, key[1], asset_type=key[0]).frames))
            if have < need:
                raise EditError(f"{name} steps through {need} frames; keep at least {need}, not {have}")

    def remove_last_image(self, section: AssetType) -> bool:
        """Remove the newest added 2D texture or sprite (earlier IDs never move)."""
        entries = self.section_appends(section)
        if not entries:
            raise EditError("Nothing has been added here")
        index = self.rom.count(section) + len(entries) - 1
        listed = next((name for name, key, _ in self._image_list_slots() if key == (section, index)), None)
        if listed is not None:
            raise EditError(f"{listed} uses it; point that slot at another asset first")
        users = sorted(self.image_uses.direct.get((section, index), ()))
        if users:
            raise EditError(f"{users[0]} uses it; change that first")
        if section == AssetType.TEXTURES_2D:
            users = [i for i in range(self.section_count(AssetType.SPRITES))
                     if (sprite := self._sprite_or_none(i)) is not None
                     and sprite.base_texture_id <= index < sprite.base_texture_id + sprite.frame_offsets[-1]]
            if users:
                raise EditError(f"2D texture {index} is a tile of sprite {users[0]}; remove or replace that sprite first")
        return self._record_image_changes({section: entries[:-1]}, {}, f"Remove {section.name.replace('_', ' ').lower()} {index}")

    def _sprite_or_none(self, index: int):
        from src.core.textures import SpriteAsset
        try:
            return SpriteAsset.from_bytes(self.current_asset(AssetType.SPRITES, index))
        except ValueError:
            return None

    def set_rom_size(self, size: int) -> bool:
        """Choose the exported ROM size (12, 16 or 32 MiB). Not part of undo history."""
        self._require_idle()
        if size not in ROM_SIZES or size < len(self.rom.data):
            raise EditError("ROM size must be 12, 16 or 32 MiB")
        if size == self.rom_size:
            return False
        self.rom_size = size
        self._report_cache = None
        return True

    def level_header(self, index: int) -> LevelHeader:
        return LevelHeader.from_bytes(self.current_asset(AssetType.LEVEL_HEADERS, index))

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

    def apply_models(self, plan: ModelPlan) -> bool:
        self._require_idle()
        if self._signature() != plan.signature or any(self.current_asset(*k) != raw for k, raw in plan.before):
            raise EditError('Object-art preview is stale; preview again')
        verified = plan_models(self, dict(plan.after))
        return self._replace_assets(dict(verified.after), 'Edit object models and animation')

    @property
    def name_fonts(self) -> tuple[NameFont,...]:
        # Follows font edits (section 44), so course names are checked against the fonts that will ship.
        raw = self.asset_source.section(AssetType.FONTS)
        if self._name_fonts is None or self._name_fonts[0] != raw:
            self._name_fonts = raw, load_name_fonts(raw)
        return self._name_fonts[1]

    def course_names(self, index: int) -> LevelNames:
        return NameRecord.parse(self.current_asset(AssetType.LEVEL_NAMES,index)).values

    def apply_course_names(self, plan: NamePlan) -> bool:
        self._require_idle()
        if self._signature()!=plan.signature or any(self.current_asset(AssetType.LEVEL_NAMES,i)!=raw for i,raw in plan.before):
            raise EditError('Course-name preview is stale; preview again')
        for i,raw in plan.after:self._validate_asset((AssetType.LEVEL_NAMES,i),raw)
        # Recheck the exact budget at the commit boundary; no preview overlays
        # are temporarily installed in this session.
        fresh=plan_names(self,{i:{key:getattr(NameRecord.parse(raw).values,key) for key in EDITABLE_LANGUAGES} for i,raw in plan.after})
        if fresh.after!=plan.after:raise EditError('Course-name preview data does not match validated names')
        return self._replace_assets({(AssetType.LEVEL_NAMES,i):raw for i,raw in plan.after},'Edit course names')

    def set_course_names(self, index: int, changes: dict[str,str]) -> bool:
        return self.apply_course_names(plan_names(self,{index:changes}))

    def level_references(self, index: int, *, maps: dict[int, ObjectMap] | None = None) -> LevelReferences:
        header = self.level_header(index)
        candidates = maps if maps is not None else {}
        map_ids = {i for i in (header.object_map_id, header.secondary_object_map_id) if i >= 0}
        models = (candidates[i] if i in candidates else self.current_map(i) for i in map_ids)
        sets = {int(obj.value("vehicleType", 0)) for model in models for obj in model.objects
                if obj.definition.behavior_id == 13 and not obj.value("isAltCheckpoint", 0)}
        headers = tuple(self.current_asset(AssetType.LEVEL_HEADERS, i) for i in range(self.rom.count(AssetType.LEVEL_HEADERS)))
        bosses = self.current_asset(AssetType.MISC, 67)
        return replace(self._level_references, checkpoint_sets=tuple(sorted(sets)), index=index, headers=headers,
                       boss_levels=frozenset(bosses[0:len(bosses) - 1:2]))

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

    def set_level_field(self, index: int, key: str, value: SettingValue) -> bool:
        raw = self.current_asset(AssetType.LEVEL_HEADERS, index)
        try:
            updated = write_field(raw, key, value)
        except ValueError as error:
            raise EditError(str(error)) from error
        if key == 'checkpoint_sets':
            self._validate_checkpoint_selection(index, raw, updated)
        return self._replace_asset((AssetType.LEVEL_HEADERS, index), updated, f"Level {index}: {FIELD_BY_KEY[key].label}")

    def _validate_checkpoint_selection(self, index: int, before: bytes, after: bytes) -> None:
        available = self.level_references(index).checkpoint_sets
        field = FIELD_BY_KEY['checkpoint_sets']
        # Compare to the live header here. Stock-only validation intentionally
        # preserves original unsupported values during unrelated edits.
        if any(a != b and b not in available for a, b in zip(field.read(before), field.read(after))):
            raise EditError('Checkpoint set does not exist among this level\'s main checkpoints')

    def revert_level(self, index: int) -> bool:
        original = self.rom.read_asset(AssetType.LEVEL_HEADERS, index)
        self._validate_checkpoint_selection(index, self.current_asset(AssetType.LEVEL_HEADERS, index), original)
        return self._replace_asset((AssetType.LEVEL_HEADERS, index), original,
                                   f"Revert level {index} settings")

    def _install_asset(self, key: AssetKey, raw: bytes) -> None:
        self._validate_asset(key, raw)
        if key[0] == AssetType.OBJECTS and key[1] >= self.rom.count(AssetType.OBJECTS):
            # New object types live with the appended headers, not in _assets.
            appends = list(self._section_appends[AssetType.OBJECTS])
            appends[key[1] - self.rom.count(AssetType.OBJECTS)] = raw
            self._install_section_appends(AssetType.OBJECTS, tuple(appends))
            return
        if key[0] in (AssetType.LEVEL_HEADERS, AssetType.LEVEL_NAMES):
            self._image_uses = None
            self._definition_uses = None
        if key[0] in IMAGE_SECTIONS:
            self.image_revision += 1
        if key[0] == AssetType.SPRITES:
            old = self.current_asset(*key)
            if raw[:4] != old[:4] or raw[12:] != old[12:]:  # Base, frame count or tiles; not the anchor.
                self._object_resources = None  # Cached sprite frame counts.
                self._image_uses = None  # Sprite tiles are image uses.
        if key[0] in MODEL_ASSETS and self._image_uses is not None and raw[:0x24] != self.current_asset(*key)[:0x24]:
            self._image_uses = None  # Object-model texture lists are image uses.
        if key[0] == AssetType.LEVEL_MODELS and self._image_uses is not None:
            before = LevelModel.from_bytes(self.current_asset(*key))
            after = LevelModel.from_bytes(raw)
            if before.raw_data[0x20:0x24] != raw[0x20:0x24] or tuple(t.texture_id for t in before.textures) != tuple(t.texture_id for t in after.textures):
                self._image_uses = None
                self._definition_uses = None
        if raw == self.original_asset(*key):
            self._assets.pop(key, None)
        else:
            self._assets[key] = raw
        if key[0] in MODEL_ASSETS:
            self._object_resources = None
            self._image_uses = None
            self._definition_uses = None
        if key[0] == AssetType.LEVEL_HEADERS:
            self._catalog = replace(self._catalog, levels=tuple(
                replace(level, header=LevelHeader.from_bytes(raw)) if level.index == key[1] else level
                for level in self._catalog.levels))
        elif key[0]==AssetType.LEVEL_NAMES:
            self._catalog=replace(self._catalog,levels=tuple(replace(level,names=LevelNames.from_bytes(raw))
                if level.index==key[1] else level for level in self._catalog.levels))
            self._share_level_names()
        elif key[0] == TRANSLATION:
            self._refresh_object_types()
        elif key[0] == AssetType.OBJECTS:
            from src.core.objects import ObjectDefinition
            self.database = replace(self.database, definitions=tuple(
                ObjectDefinition.from_bytes(raw, key[1]) if d.header_id == key[1] else d
                for d in self.database.definitions))
            self._originals.clear()
            self._parsed.clear()
            self._object_catalog = None
            self._image_uses = None
            self._definition_uses = None

    def _replace_asset(self, key: AssetKey, raw: bytes, label: str) -> bool:
        self._require_idle()
        before = self.current_asset(*key)
        self._validate_asset(key, raw)
        if before == raw:
            return False
        self._install_asset(key, raw)
        self._history[self._cursor:] = [AssetChange(key, before, raw, label)]
        self._push_done()
        self.last_asset_key, self.last_key = key, None
        return True

    def _replace_assets(self, updates: dict[AssetKey, bytes], label: str) -> bool:
        self._require_idle()
        for key, raw in updates.items():
            self._validate_asset(key, raw)
        keys = tuple(sorted(key for key, raw in updates.items() if self.current_asset(*key) != raw))
        if not keys:
            return False
        before = tuple(self.current_asset(*key) for key in keys)
        after = tuple(updates[key] for key in keys)
        for key, raw in zip(keys, after):
            self._install_asset(key, raw)
        self._history[self._cursor:] = [AssetGroupChange(keys, before, after, label)]
        self._push_done()
        self.last_asset_key, self.last_key, self.last_keys = keys[0], None, ()
        return True

    def _push_done(self) -> None:
        """Advance past a newly recorded change, then keep undo history within its memory budget."""
        self._cursor += 1
        cache = {id(change): (change, size) for change, size in getattr(self, '_history_sizes', {}).values()}
        sizes = [cache[id(c)][1] if id(c) in cache and cache[id(c)][0] is c else _change_size(c) for c in self._history]
        self._history_sizes = {id(c): (c, n) for c, n in zip(self._history, sizes)}
        total = sum(sizes)
        dropped = 0
        # Always keep the newest change so it can be undone.
        while total > self.history_budget and dropped < len(self._history) - 1:
            total -= sizes[dropped]
            dropped += 1
        if dropped:
            del self._history[:dropped]
            self._cursor -= dropped

    @property
    def history_bytes(self) -> int:
        return sum(_change_size(change) for change in self._history)

    @property
    def dirty(self) -> bool:
        return self._signature() != self._saved_signature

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

    def _require_idle(self) -> None:
        if self._move is not None or self._group is not None:
            raise EditError("Finish or cancel the active mouse move first")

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

    def _undo_change(self, change: object) -> None:
        if isinstance(change, CompoundChange):
            for item in reversed(change.changes):
                self._undo_change(item)
        elif isinstance(change, TrackImportChange):
            if change.before_textures is not None:self._set_texture_pool(change.before_textures)
            self._install_track_import(change.index,change.before,change.before_base)
            for key, raw in change.removed_texture_edits:
                self._install_asset(key, raw)
        elif isinstance(change, StructureChange):
            self._install_states(change.before)
            self._notes = dict(change.notes_before)
        elif isinstance(change, GroupChange):
            self._install_maps(change.before)
        elif isinstance(change, ResearchChange):
            self._install_research(change.key, change.field, change.before)
        elif isinstance(change, AssetGroupChange):
            for key, raw in zip(change.keys, change.before):
                self._install_asset(key, raw)
        elif isinstance(change, AssetChange):
            self._install_asset(change.key, change.before)
        elif isinstance(change, SectionAppendChange):
            self._install_section_appends(change.section, change.before)
        elif isinstance(change, ModelAppendChange):
            self._install_new_models(change.before)
        elif isinstance(change, ClipLayoutChange):
            self._install_clip_layout(change.model, change.before)
        elif isinstance(change, AnimatedModelChange):
            self._install_animated_model(change, undone=True)
        elif isinstance(change, EditChange):
            self._install(change.key[0], change.before)
        else:
            raise EditError(f'Unknown history entry {type(change).__name__}')

    def _redo_change(self, change: object) -> None:
        if isinstance(change, CompoundChange):
            for item in change.changes:
                self._redo_change(item)
        elif isinstance(change, TrackImportChange):
            for key, _ in change.removed_texture_edits:
                self._assets.pop(key, None)
            if change.after_textures is not None:self._set_texture_pool(change.after_textures)
            self._install_track_import(change.index,change.after,change.after_base)
        elif isinstance(change, StructureChange):
            self._install_states(change.after)
            self._notes = dict(change.notes_after)
        elif isinstance(change, GroupChange):
            self._install_maps(change.after)
        elif isinstance(change, ResearchChange):
            self._install_research(change.key, change.field, change.after)
        elif isinstance(change, AssetGroupChange):
            for key, raw in zip(change.keys, change.after):
                self._install_asset(key, raw)
        elif isinstance(change, AssetChange):
            self._install_asset(change.key, change.after)
        elif isinstance(change, SectionAppendChange):
            self._install_section_appends(change.section, change.after)
        elif isinstance(change, ModelAppendChange):
            self._install_new_models(change.after)
        elif isinstance(change, ClipLayoutChange):
            self._install_clip_layout(change.model, change.after)
        elif isinstance(change, AnimatedModelChange):
            self._install_animated_model(change, undone=False)
        elif isinstance(change, EditChange):
            self._install(change.key[0], change.after)
        else:
            raise EditError(f'Unknown history entry {type(change).__name__}')

    def _focus_history(self, change: object, *, undone: bool) -> ObjectKey | None:
        """Set last_key/last_keys/last_asset_key for the step just undone or redone."""
        self.last_maps_changed = False
        if isinstance(change, CompoundChange):
            maps = any(not isinstance(item, TrackImportChange) for item in change.changes)
            result = self._focus_history(change.changes[0], undone=undone)
            self.last_maps_changed = maps and self.last_asset_key is not None
            return result
        if isinstance(change,TrackImportChange):
            self.last_asset_key,self.last_key,self.last_keys = (AssetType.LEVEL_MODELS,change.index),None,()
            return None
        if isinstance(change, (ClipLayoutChange, AnimatedModelChange)):
            self.last_asset_key, self.last_key, self.last_keys = (AssetType.OBJECT_MODELS, change.model), None, ()
            return None
        if isinstance(change, ModelAppendChange):
            entries = change.before if undone else change.after
            self.last_asset_key = (AssetType.OBJECT_MODELS, self.rom.count(AssetType.OBJECT_MODELS) + max(len(entries), 1) - 1)
            self.last_key, self.last_keys = None, ()
            return None
        if isinstance(change, SectionAppendChange):
            entries = change.before if undone else change.after
            self.last_asset_key = (change.section, self.rom.count(change.section) + max(len(entries), 1) - 1)
            self.last_key, self.last_keys = None, ()
            return None
        if isinstance(change, StructureChange):
            selection = change.selection_before if undone else change.selection_after
            self.last_keys, self.last_key, self.last_asset_key = selection, next(iter(selection), None), None
            return self.last_key
        self.last_asset_key = change.key if isinstance(change, AssetChange) else change.keys[0] if isinstance(change, AssetGroupChange) else None
        self.last_key = change.key if isinstance(change, (EditChange, ResearchChange)) else change.keys[0] if isinstance(change, GroupChange) else None
        self.last_keys = change.keys if isinstance(change, GroupChange) else (change.key,) if isinstance(change, EditChange) else ()
        return self.last_key

    def undo(self) -> ObjectKey | None:
        self._require_idle()
        if not self.can_undo:
            return None
        change = self._history[self._cursor - 1]
        self._undo_change(change)
        self._cursor -= 1
        return self._focus_history(change, undone=True)

    def redo(self) -> ObjectKey | None:
        self._require_idle()
        if not self.can_redo:
            return None
        change = self._history[self._cursor]
        self._redo_change(change)
        self._cursor += 1
        return self._focus_history(change, undone=False)

    def project_document(self, selected_level: int = 0) -> dict[str, Any]:
        from src.core.project_io import project_document
        return project_document(self, selected_level)

    def _note_base(self, key: ObjectKey) -> bytes:
        if key[0] in self._structures:
            return next(i.initial for i in self._structures[key[0]] if i.value == key[1])
        return self.original_map(key[0]).objects[key[1]].raw_data

    def save_project(self, path: Path, selected_level: int = 0) -> Path:
        if self.rom.source_path is None:
            raise EditError("Load the base ROM from a file before saving a project")
        if path.suffix.casefold() != ".dkrproj":
            raise EditError("Object projects use the .dkrproj extension")
        payload = (json.dumps(self.project_document(selected_level), indent=2) + "\n").encode("utf-8")
        self.project_path = _atomic_write(path, payload, self.rom.source_path, self._check_saved_project)
        self._saved_signature = self._signature()
        return self.project_path

    def _check_saved_project(self, path: Path) -> None:
        """A project that would not open again must not replace a good one."""
        from src.core.project_io import load_project
        try:
            loaded = load_project(type(self), path, base_rom=self.rom)
        except Exception as error:  # Whatever stops it here would stop it from opening later.
            raise EditError(f'Not saved: this project would not open again ({error}). '
                            'Any earlier saved file is unchanged. Undo the last change and save again.') from error
        if loaded._signature() != self._signature():
            raise EditError('Not saved: the project would open with different edits. Any earlier saved file is unchanged. '
                            'Undo the last change and save again.')

    @classmethod
    def load_project(cls, path: Path, *, base_path: Path | None = None) -> EditSession:
        from src.core.project_io import load_project
        return load_project(cls, path, base_path=base_path)

    def _prepare_export(self) -> tuple[tuple[bytes, ...], ExportReport]:
        self._require_idle()
        signature = self._signature()
        if self._report_cache is not None and self._report_cache[0] == signature:
            return self._report_cache[1:]
        for section, index in sorted(self._assets):
            if section == AssetType.LEVEL_MODELS:
                problems = self.track_header_problems(index)
                if problems:
                    raise EditError(problems[0])
        sections = [self.rom.data[span.start:span.end] for span in self.rom.sections]
        diffs: list[AssetDiff] = []
        table = self.rom.index_table(AssetType.LEVEL_OBJECT_MAPS)
        map_updates: dict[int, bytes] = {}
        for map_id in sorted(self._modified):
            span = table.span(map_id)
            chunk = sections[21][span.start:span.end]
            raw = self._modified[map_id]
            self._validate_existing_map(map_id, ObjectMap.from_bytes(raw, self.database, map_id=map_id), raw)
            cached = self._packed_cache.get(map_id)
            packed = cached[1] if cached is not None and cached[0] == raw else compress_object_map(raw)
            self._packed_cache[map_id] = (raw, packed)
            uses = tuple(f"{level.index}: {level.name}" for level in self._catalog.levels
                         if map_id in (level.header.object_map_id, level.header.secondary_object_map_id))
            changes: list[str] = []
            current_objects = self.current_map(map_id).objects
            original_objects = self.original_map(map_id).objects
            if map_id in self._structures:
                changes.append(f'Structural map: {len(original_objects)} → {len(current_objects)} entries; stable editor IDs retained.')
                current_ids = {obj.index for obj in current_objects}
                changes.extend(f'Deleted original entry {obj.index}: {obj.definition.name}' for obj in original_objects if obj.index not in current_ids)
                changes.extend(f'Added editor ID {obj.index}: {obj.definition.name}, XYZ {obj.position}' for obj in current_objects if obj.index >= len(original_objects))
            pairs = ((self.original_map(map_id).objects[obj.index], obj) for obj in current_objects if obj.index < len(original_objects))
            for old, new in pairs:
                if old.raw_data == new.raw_data:
                    continue
                changes.append(f"{new.index}: {new.definition.name} (ID {new.object_id})")
                if old.position != new.position:
                    changes.append(f"  XYZ: {old.position} → {new.position}")
                for before, after in zip(old.parameters, new.parameters):
                    if before.value != after.value:
                        changes.append(f"  0x{after.offset:02X} {after.name}: {before.value} → {after.value}")
                changes.extend(f"  byte 0x{i:02X}: 0x{a:02X} → 0x{b:02X}"
                               for i, (a, b) in enumerate(zip(old.raw_data, new.raw_data)) if a != b)
            diffs.append(AssetDiff(21, map_id, f"Object map {map_id}", len(_raw_map(self.original_map(map_id))),
                                   len(raw), len(chunk), len(packed), uses, tuple(changes)))
            map_updates[map_id] = packed
        # Preserves section-tail and table-terminator/alignment bytes verbatim.
        sections[20], sections[21] = rebuild_indexed(sections[20], sections[21], map_updates)
        header_uses = definition_uses(self) if any(section == AssetType.OBJECTS for section, _ in self._assets) else {}
        for (section, index), raw in sorted(self._assets.items()):
            if section in (AssetType.LEVEL_MODELS,AssetType.LEVEL_NAMES) or section in IMAGE_SECTIONS or section in MODEL_ASSETS:
                continue  # Compressed model entries are rebuilt with their subtable below.
            if section == TRANSLATION:
                continue  # Written with the new object types below.
            spec = SECTION_SPECS.get(section)
            if spec is not None and section not in WRITABLE_ASSETS:
                if spec.kind == "record":
                    self._validate_asset((section, index), raw)
                    base = self.rom.section(section)
                    sections[int(section)] = raw
                    diffs.append(AssetDiff(int(section), index, spec.label, len(base), len(raw), len(base), len(raw),
                                           (), spec.changes(index, base, raw)))
                if spec.kind != "fixed":
                    continue  # Indexed sections are rebuilt with their table below.
            self._validate_asset((section, index), raw)
            span = self.rom.index_table(section).span(index)
            base = self.rom.read_asset(section, index)
            sections[int(section)] = sections[int(section)][:span.start] + raw + sections[int(section)][span.end:]
            uses = tuple(f"{level.index}: {level.name}" for level in self._catalog.levels if section == AssetType.LEVEL_HEADERS and level.index == index)
            fields = tuple(f"{field.label}: {field.read(base)} → {field.read(raw)}" for field in LEVEL_FIELDS if field.read(base) != field.read(raw)) if section == AssetType.LEVEL_HEADERS else ()
            changes = fields + tuple(f"byte 0x{i:02X}: 0x{a:02X} → 0x{b:02X}" for i, (a, b) in enumerate(zip(base, raw)) if a != b)
            if section == AssetType.OBJECTS:
                diffs.append(global_diff(self, index, raw, header_uses))
            elif spec is not None and section not in WRITABLE_ASSETS:
                diffs.append(AssetDiff(int(section), index, f"{spec.label} {index}", len(base), len(raw), len(base), len(raw),
                                       (), spec.changes(index, base, raw)))
            else:
                diffs.append(AssetDiff(int(section), index, f"{section.name} {index}", len(base), len(raw), len(base), len(raw), uses, changes))
        self._export_object_types(sections, diffs, header_uses)
        for section, spec in sorted(SECTION_SPECS.items()):
            if spec.kind != "blocks":
                continue
            updates = {i: raw for (s, i), raw in self._assets.items() if s == section}
            if not updates:
                continue
            assert spec.table is not None and spec.join is not None
            for i, raw in sorted(updates.items()):
                self._validate_asset((section, i), raw)
                base = self.original_asset(section, i)
                diffs.append(AssetDiff(int(section), i, f"{spec.label} {i}", len(base), len(raw), len(base), len(raw),
                                       (), spec.changes(i, base, raw)))
            sections[int(spec.table)], sections[int(section)] = spec.join(
                sections[int(spec.table)], sections[int(section)], updates)
        for section, spec in sorted(SECTION_SPECS.items()):
            if spec.kind != "indexed" or section in WRITABLE_ASSETS:
                continue
            updates = {i: raw for (s, i), raw in self._assets.items() if s == section}
            appended = self._section_appends.get(section, ())
            if not updates and not appended:
                continue
            count = self.rom.count(section)
            for i, raw in [*updates.items(), *((count + n, raw) for n, raw in enumerate(appended))]:
                self._validate_asset((section, i), raw)
                base = b"" if i >= count else self.rom.read_asset(section, i)
                diffs.append(AssetDiff(int(section), i, f"{spec.label} {i}" + (" (new)" if i >= count else ""),
                                       len(base), len(raw), len(base), len(raw), (), spec.changes(i, base, raw)))
            table_section = int(INDEX_TABLES[section])
            sections[table_section], sections[int(section)] = rebuild_indexed(
                sections[table_section], sections[int(section)], updates, appended,
                unit=spec.unit, align_data=spec.align_data)
        name_updates={i:raw for (s,i),raw in self._assets.items() if s==AssetType.LEVEL_NAMES}
        if name_updates:
            for i,raw in name_updates.items():self._validate_asset((AssetType.LEVEL_NAMES,i),raw)
            table,names,name_diffs=prepare_name_sections(self.rom,name_updates)
            sections[24],sections[25]=table,names
            before=self.rom.index_table(AssetType.LEVEL_NAMES).offsets[-1]
            after=AssetTable.parse(table,len(names)).offsets[-1]
            diffs.extend(replace(d,changes=d.changes+(f'Whole name block loaded in RAM: {before:,} → {after:,} B ({after-before:+,}); ROM alignment is separate.',)) for d in name_diffs)
        model_ids = {index for section, index in self._assets if section == AssetType.LEVEL_MODELS}
        if model_ids:
            model_table = self.rom.index_table(AssetType.LEVEL_MODELS)
            model_updates: dict[int, bytes] = {}
            for index in sorted(model_ids):
                span = model_table.span(index)
                chunk = self.rom.section(AssetType.LEVEL_MODELS)[span.start:span.end]
                key = AssetType.LEVEL_MODELS, index
                raw = self._assets[key]
                self._validate_asset(key, raw)
                imported = index in self._track_imports
                version = self.track_import_version(index)
                overlay = raw
                if imported:
                    from src.core.render_batches import rebatch_track
                    raw = rebatch_track(raw, segmented=version == 10)
                cached = self._asset_packed_cache.get(key)
                packed = cached[1] if cached is not None and cached[0] == raw else compress_segmented_track(raw) if version==10 else compress_asset(raw)
                self._asset_packed_cache[key] = raw, packed
                uses = tuple(f"{level.index}: {level.name}" for level in self._catalog.levels if level.header.geometry_id == index)
                base = self.original_asset(*key)
                if raw != base:
                    # Material flags (0x200 hidden, 0x2000 water) change the runtime
                    # collision/water allocations; any change can move the stream.
                    verify_geometry_stream(raw, packed)
                    if not imported:
                        runtime_track_bytes(LevelModel.from_bytes(raw))
                comparison = self.track_base(index)
                changes = ((f'Imported track: {LevelModel.from_bytes(base).triangle_count} → {self.track_model(index).triangle_count} faces / {len(self.track_model(index).segments)} segment(s); generated collision and visibility.',) if imported else ())
                changes += material_changes(LevelModel.from_bytes(comparison), self.track_model(index)) + minimap_changes(comparison, raw) + geometry_changes(LevelModel.from_bytes(comparison), self.track_model(index))
                if raw != overlay:
                    changes += ('Legacy draw batches split to at most 24 vertices; geometry, face order and collision retained.',)
                diffs.append(AssetDiff(27, index, f"Track model {index}", len(base), len(raw), len(chunk), len(packed), uses, changes))
                model_updates[index] = packed
            sections[26], sections[27] = rebuild_indexed(sections[26], sections[27], model_updates)
        for section in sorted(IMAGE_SECTIONS):
            changed = {index for kind, index in self._assets if kind == section}
            additions = self._custom_textures if section==AssetType.TEXTURES_3D else ()
            new_entries = self._section_appends.get(section, ()) if section in IMAGE_APPEND_SECTIONS else ()
            if not changed and not additions and not new_entries:
                continue
            table = self.rom.index_table(section)
            data = self.rom.section(section)
            image_updates: dict[int, bytes] = {}
            appended = list(additions)
            for index in sorted(changed | set(range(len(table), len(table)+len(additions)))):
                added = index>=len(table)
                span = None if added else table.span(index)
                chunk = additions[index-len(table)] if added else data[span.start:span.end]
                if added:
                    h=validate_custom_texture(chunk)
                    uses=tuple(f'{l.index}: {l.name}' for l in self._catalog.levels if any(t.texture_id==index for t in self.track_model(l.header.geometry_id).textures))
                    diffs.append(AssetDiff(int(section),index,f'Dedicated 3D texture {index}',0,len(chunk),0,len(chunk),uses,
                        (f'{h.width}×{h.height} {h.format.name}; static, non-paletted; runtime allocation {len(chunk)+96:,} B when loaded.',)))
                if index in changed:
                    key = section, index
                    raw = self._assets[key]
                    self._validate_asset(key, raw)
                    packed = pack_texture(raw) if section in TEXTURE_SECTIONS else raw
                    base = self.original_asset(*key)
                    uses = tuple(sorted(self.image_uses.levels.get(key, set())))
                    details = tuple(sorted(self.image_uses.direct.get(key, set())))
                    if section in TEXTURE_SECTIONS:
                        fields = texture_changes(base, raw)
                    else:
                        fields = sprite_changes(base, raw)
                    if section in TEXTURE_SECTIONS and stored_uncompressed(raw, packed):
                        fields += ("Stored uncompressed: the recompressed image could not be inflated in place "
                                   "safely by the game (textures_sprites.c load_texture).",)
                    if not added:
                        diffs.append(AssetDiff(int(section), index, f"{section.name} {index}", len(base), len(raw), len(chunk), len(packed), uses,
                            fields + ("Known uses (compiled HUD/menu uses may also exist): " + "; ".join(details),)))
                    chunk = packed
                if added:
                    appended[index-len(table)] = chunk
                else:
                    image_updates[index] = chunk
            stock = len(table) + len(additions)
            for offset, raw in enumerate(new_entries):
                index = stock + offset
                self._validate_image_append(section, index, raw)
                if section == AssetType.TEXTURES_2D:
                    packed = texture_editing.pad16(pack_texture(raw))
                    layout = texture_editing.layout_of(raw)
                    notes = (f"New 2D texture: {layout.width}×{layout.height} {layout.format.name}, {layout.frames} frame(s), "
                             f"{layout.alpha.lower()}; runtime allocation {layout.runtime_bytes:,} B when loaded.",)
                    if stored_uncompressed(raw, packed):
                        notes += ("Stored uncompressed: the compressed form could not be inflated in place safely.",)
                else:
                    packed = raw
                    sprite = SpriteAsset.from_bytes(raw)
                    notes = (f"New sprite: {sprite.frame_count} frame(s), {sprite.frame_offsets[-1]} tile(s) from 2D texture "
                             f"{sprite.base_texture_id}, anchor {sprite.anchor}.",)
                diffs.append(AssetDiff(int(section), index, f"{section.name} {index} (new)", 0, len(raw), 0, len(packed), (), notes))
                appended.append(packed)
            table_section = int(INDEX_TABLES[section])
            sections[table_section], sections[int(section)] = rebuild_indexed(
                sections[table_section], sections[int(section)], image_updates, appended)
        prepared, all_diffs = prepare_object_art(self,
            {key: raw for key, raw in self._assets.items() if key[0] in MODEL_ASSETS}, tuple(sections), tuple(diffs))
        report = make_export_report(self.rom, prepared, all_diffs, rom_size=self.rom_size)
        from src.core.structure import workspace_usage
        workspace_errors = tuple(f'Object map {map_id}: {error}' for map_id, raw in sorted(self._modified.items())
            for error in workspace_usage(len(raw), len(self._packed_cache[map_id][1])).errors)
        if workspace_errors:
            report = replace(report, errors=report.errors+workspace_errors)
        from src.core.compression import CompressionError, audit_inplace_rare
        inflate_errors: list[str] = []
        for map_id in sorted(self._modified):
            try:
                audit_inplace_rare(self._packed_cache[map_id][1])
            except CompressionError as error:
                inflate_errors.append(f'Object map {map_id}: in-place inflater: {error}')
        if inflate_errors:
            report = replace(report, errors=report.errors+tuple(inflate_errors))
        if self._structures:
            try:
                validate_capacity(self, tuple(self._map_state(m) for m in sorted(self._structures)))
            except ValueError as error:
                report = replace(report, errors=report.errors+(str(error),))
        level_errors, level_warnings = self._level_checks()
        for index in sorted(self._track_imports):
            track_errors, track_warnings = self.track_budget(self.current_asset(AssetType.LEVEL_MODELS, index))
            level_errors += tuple(f'Track model {index}: {e}' for e in track_errors)
            level_warnings += tuple(f'Track model {index}: {w}' for w in track_warnings)
        if level_errors or level_warnings:
            report = replace(report, errors=report.errors+level_errors, warnings=report.warnings+level_warnings)
        self._report_cache = signature, prepared, report
        return prepared, report

    def _level_checks(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Whole-level checks for levels whose object maps or header changed."""
        errors: list[str] = []
        warnings: list[str] = []
        headers = {index for section, index in self._assets if section == AssetType.LEVEL_HEADERS}
        field = FIELD_BY_KEY['checkpoint_sets']
        for level in self._catalog.levels:
            header = self.level_header(level.index)
            maps = {m for m in (header.object_map_id, header.secondary_object_map_id) if m >= 0}
            if not (maps & self._modified.keys()) and level.index not in headers:
                continue
            label = f'Level {level.index} ({level.name})'
            level_errors, level_warnings = entry_limits.level_issues(
                obj for m in sorted(maps) for obj in self.current_map(m).objects)
            errors.extend(f'{label}: {e}' for e in level_errors)
            warnings.extend(f'{label}: {w}' for w in level_warnings)
            original = {int(obj.value('vehicleType', 0)) for m in maps for obj in self.original_map(m).objects
                        if obj.definition.behavior_id == 13 and not obj.value('isAltCheckpoint', 0)}
            current = set(self.level_references(level.index).checkpoint_sets)
            for vehicle, chosen in zip(('Car', 'Hovercraft', 'Plane'), field.read(self.current_asset(AssetType.LEVEL_HEADERS, level.index))):
                if chosen in original and chosen not in current:
                    warnings.append(f'{label}: {vehicle} uses checkpoint set {chosen}, which no longer has any '
                                    'main checkpoints; races on this course will not track laps or guide AI')
        if headers:
            count = self.rom.count(AssetType.LEVEL_HEADERS)
            before = save_layout(tuple(self.original_asset(AssetType.LEVEL_HEADERS, i) for i in range(count)))
            after = save_layout(tuple(self.current_asset(AssetType.LEVEL_HEADERS, i) for i in range(count)))
            if before[0] != after[0]:
                warnings.append('Level types changed which levels own progress-save bits: save files made with the '
                                'original game (or another layout) will show the wrong races as finished')
            if before[1] != after[1]:
                warnings.append('Level types or allowed vehicles changed the time-record save layout: records in '
                                'existing save files will move to other tracks')
        return tuple(dict.fromkeys(errors)), tuple(dict.fromkeys(warnings))

    def export_report(self) -> ExportReport:
        return self._prepare_export()[1]

    def build_rom(self) -> bytes:
        self._require_idle()
        if (not self._modified and not self._assets and not self._custom_textures
                and not self._section_appends and not self._new_models and not self._clip_layouts
                and self.rom_size == len(self.rom.data)):
            return self.rom.data
        sections, report = self._prepare_export()
        return _assemble_rom(self.rom, sections, report)

    def save_patch(self, path: Path) -> Path:
        from src.core.patches import encode_bps, encode_xdelta, apply_bps, apply_generated_xdelta
        import json
        suffix = path.suffix.casefold()
        if suffix not in (".bps", ".xdelta"):
            raise EditError("Choose a .bps or .xdelta patch filename")
        if self.rom.source_path is not None and path.resolve() == self.rom.source_path.resolve():
            raise EditError("Choose a new file; the original ROM is read-only")
        target = self.build_rom()
        source = self.rom.data  # Loader-normalized big-endian original, including .v64/.n64 inputs.
        if suffix == ".bps":
            metadata = json.dumps({"application": "DKR Workshop", "base": "Diddy Kong Racing USA Rev 1 (big-endian .z64)",
                                   "source_sha1": REV1_SHA1}, separators=(",", ":")).encode("utf-8")
            patch = encode_bps(source, target, metadata)
            verified = apply_bps(source, patch)
        else:
            patch = encode_xdelta(source, target)
            verified = apply_generated_xdelta(source, patch)
        if verified != target:
            raise EditError("Patch verification failed; no patch was written")
        return _atomic_write(path, patch, self.rom.source_path)

    def save_rom(self, path: Path) -> Path:
        if path.suffix.casefold() != ".z64":
            raise EditError("Exported ROMs use big-endian .z64 format")
        if self.rom.source_path is not None and path.resolve() == self.rom.source_path.resolve():
            raise EditError("Choose a new file; the original ROM is read-only")
        return _atomic_write(path, self.build_rom(), self.rom.source_path)


def texture_changes(base: bytes, raw: bytes) -> tuple[str, ...]:
    """Export-report lines for an edited or rebuilt texture."""
    import numpy as np
    before, after = texture_from_raw(base), texture_from_raw(raw)
    a0, b0 = before.frames[0].header, after.frames[0].header
    rows: list[str] = []
    shape = lambda h, n: f"{h.width}×{h.height} {h.format.name}, {n} frame(s)"
    if (a0.width, a0.height, a0.format, len(before.frames)) != (b0.width, b0.height, b0.format, len(after.frames)):
        rows.append(f"Rebuilt: {shape(a0, len(before.frames))} → {shape(b0, len(after.frames))}")
        new = texture_editing.layout_of(raw)
        rows.append(f"Runtime allocation when loaded: {texture_editing.layout_of(base).runtime_bytes:,} → {new.runtime_bytes:,} B")
    else:
        rows.extend(f"Frame {i}: {int(np.count_nonzero(np.any(a.pixels != b.pixels, axis=2)))} changed pixels"
                    for i, (a, b) in enumerate(zip(before.frames, after.frames)) if not np.array_equal(a.pixels, b.pixels))
    if (a0.flags, a0.render_mode) != (b0.flags, b0.render_mode):
        old, new = texture_editing.layout_of(base), texture_editing.layout_of(raw)
        rows.append(f"Alpha {old.alpha} → {new.alpha}; clamp U/V {old.clamp_u}/{old.clamp_v} → {new.clamp_u}/{new.clamp_v} "
                    f"(flags 0x{a0.flags:04X} → 0x{b0.flags:04X})")
    if a0.frame_advance != b0.frame_advance:
        rows.append(f"Timing {a0.frame_advance} → {b0.frame_advance}")
    return tuple(rows)


def sprite_changes(base: bytes, raw: bytes) -> tuple[str, ...]:
    before, after = SpriteAsset.from_bytes(base), SpriteAsset.from_bytes(raw)
    rows: list[str] = []
    if before.anchor != after.anchor:
        rows.append(f"Anchor {before.anchor} → {after.anchor}")
    if (before.base_texture_id, before.frame_offsets) != (after.base_texture_id, after.frame_offsets):
        rows.append(f"Frames {before.frame_count} → {after.frame_count}; tiles {before.frame_offsets[-1]} from 2D texture "
                    f"{before.base_texture_id} → {after.frame_offsets[-1]} from {after.base_texture_id}")
    return tuple(rows) or ("Sprite entry rewritten",)


class EditedRom(RomImage):
    """Read-only overlay view used by existing ROM-backed artwork loaders.

    The verified base image/section layout is retained. Entry reads resolve
    current session overlays; asset readers do not construct or publish a ROM.
    """
    session: EditSession

    def __init__(self, session: EditSession) -> None:
        rom = session.rom
        super().__init__(rom.data, rom.byte_order, rom.sections, rom.source_path)
        object.__setattr__(self, "session", session)

    def read_asset(self, asset_type: AssetType, index: int, *, decompress: bool = False) -> bytes:
        key = asset_type, index
        if asset_type==AssetType.TEXTURES_3D and index>=self.session.rom.count(asset_type):
            return self.session.current_asset(asset_type,index)
        if asset_type == AssetType.OBJECTS and index >= self.session.rom.count(asset_type):
            return self.session.current_asset(asset_type, index)
        if asset_type == AssetType.OBJECT_MODELS and index >= self.session.rom.count(asset_type):
            raw = self.session.current_asset(asset_type, _integer(index, 0, self.session.object_model_count - 1))
            return raw if decompress else compress_asset(raw)
        if asset_type == AssetType.OBJECT_ANIMATIONS and self.session.clips_relaid:
            # Animation IDs follow the current clip lists; stock clips keep their in-place edits.
            ref = self.session.clip_ref_at(index)
            if isinstance(ref, int):
                key, index = (asset_type, ref), ref
            else:
                return ref if decompress else compress_asset(ref)
        if asset_type in IMAGE_APPEND_SECTIONS and index >= self.session.rom.count(asset_type):
            raw = self.session.current_asset(asset_type, index)
            return store_uncompressed(raw) if asset_type == AssetType.TEXTURES_2D and raw[0x1D] else raw
        spec = SECTION_SPECS.get(asset_type)
        if spec is not None and asset_type not in WRITABLE_ASSETS and (
                spec.kind in ("record", "blocks") or index >= self.session.rom.count(asset_type)):
            return self.session.current_asset(asset_type, index)
        if asset_type == AssetType.LEVEL_OBJECT_MAPS and index in self.session._modified:
            raw = _raw_map(self.session.current_map(index))
            return raw if decompress else compress_object_map(raw)
        if key in self.session._assets:
            raw = self.session._assets[key]
            if asset_type in TEXTURE_SECTIONS:
                # A valid stored form for previews; export recompresses when safe.
                return store_uncompressed(raw) if raw[0x1D] else raw
            if asset_type == AssetType.LEVEL_MODELS or asset_type in MODEL_ASSETS:
                return raw if decompress else compress_asset(raw)
            return raw
        return self.session.rom.read_asset(asset_type, index, decompress=decompress)

    def count(self, asset_type: AssetType) -> int:
        return (self.session.rom.count(asset_type)+(len(self.session.custom_textures) if asset_type==AssetType.TEXTURES_3D else 0)
                + len(self.session.section_appends(asset_type))
                + (len(self.session._new_models) if asset_type == AssetType.OBJECT_MODELS else 0)
                + (len(self.session.clip_table()[1]) - self.session.rom.count(asset_type)
                   if asset_type == AssetType.OBJECT_ANIMATIONS and self.session.clips_relaid else 0))

    def section(self, asset_type: AssetType) -> bytes:
        """Current bytes of a whole-section record (other sections read the original)."""
        spec = SECTION_SPECS.get(asset_type)
        if spec is not None and spec.kind == "record" and asset_type not in WRITABLE_ASSETS or asset_type == TRANSLATION:
            return self.session.current_asset(asset_type, 0)
        if asset_type == AssetType.ANIMATION_IDS and self.session.clips_relaid:
            return object_types.animation_id_table(super().section(asset_type), self.session.rom.count(AssetType.OBJECT_MODELS),
                                                   [self.session.clip_count(m) for m in range(self.session.object_model_count)])
        if asset_type == AssetType.ANIMATION_IDS and self.session._new_models:
            return object_types.extend_animation_ids(super().section(asset_type), self.session.rom.count(AssetType.OBJECT_MODELS),
                                                     len(self.session._new_models))
        return super().section(asset_type)

    @property
    def dedicated_texture_ids(self) -> range:
        start=self.session.rom.count(AssetType.TEXTURES_3D)
        return range(start,start+len(self.session.custom_textures))
