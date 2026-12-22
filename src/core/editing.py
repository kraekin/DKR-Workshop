"""Lossless object/header/material edits, projects and ROM rebuilding, without Qt/GL.

Layouts: include/level_object_entries.h, buildObjectMap.cpp, asset_loading.c.

EditSession holds all edits and the undo history. Its methods for one kind of data are in
session_objects/merges/tracks/images/models/types.py; undo, export and file writing are in
edit_history.py, export_builder.py and rom_writer.py.
"""
from __future__ import annotations

# SHA-1 preserves legacy ROM/project identifiers, never authentication. See docs/HASHING_SAFETY.md.

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import struct
from typing import Any

from src.core.edit_changes import (AssetChange, AssetGroupChange, AudioChange, ClipRef, CompoundChange, EditChange,
    GroupChange, GroupPreview, MovePreview, ResearchChange, SectionAppendChange, TrackImportChange, change_size as _change_size)
from src.core.edit_common import (IMAGE_APPEND_SECTIONS, TRANSLATION, WRITABLE_ASSETS, AssetKey, EditError, ObjectKey,
    checked_integer as _integer, raw_map as _raw_map)
from src.core.edit_history import focus_change, install_change
from src.core.edited_rom import EditedRom
from src.core.export_builder import prepare_export
from src.core.rom_writer import (assemble_rom as _assemble_rom, atomic_write as _atomic_write, compress_asset,
    compress_object_map, n64_checksums)  # Some are only here for the modules that import them from this one.
from src.core.objects import ObjectDatabase, ObjectMap, load_object_database
from src.core.object_models import ObjectModel
from src.core.object_dependencies import DefinitionUse
from src.core.rom import INDEX_TABLES, AssetType, REV1_SHA1, RomImage
from src.core.section_writer import ROM_SIZES, SECTION_SPECS, SectionSpec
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
from src.core.tt_ghosts import register_tt_ghosts
register_fonts()  # Phase 8: font metrics (section 44).
register_menu_text()  # Phase 8: menu strings (sections 8/9).
register_game_text()  # Phase 8: textboxes and subtitles (sections 6/7).
register_tt_ghosts()  # Phase 9: T.T.'s staff ghosts (sections 48/49).
from src.core.misc_tables import set_level_names
from src.core.export_report import ExportReport
from src.core.level_header import LevelHeader, LevelNames, load_level_catalog
from src.core.level_settings import (FIELD_BY_KEY, LevelReferences, SettingValue, base_references,
    validate_header_edit, write_field)
from src.core.research import FieldNote, RESULTS, research_fields
from src.core.level_model import LevelModel
from src.core.materials import TextureReference
from src.core.minimap import SpriteReference, validate_model_edit
from src.core.image_assets import (TEXTURE_SECTIONS, IMAGE_SECTIONS, unpack_texture, validate_texture_edit,
    validate_sprite_edit)
from src.core.image_usage import ImageUses
from src.core import texture_editing
from src.core.audio_bank import AudioData
from src.core import object_types
from src.core.object_structure import ObjectTemplate, EntryIdentity, StructureChange
from src.core.track_import import validate_import_runtime
from src.core.track_segments import validate_segmented_runtime
from src.core.course_names import (NameFont, NamePlan, NameRecord, EDITABLE_LANGUAGES, load_name_fonts,
    validate_name_edit, plan_names)
from src.core.global_objects import ObjectResources, validate_definition
from src.core.model_editing import MODEL_ASSETS, validate_asset as validate_object_art
from src.core.session_audio import AudioEdits
from src.core.session_merges import MergeEdits, MergePlan
from src.core.session_models import ModelEdits
from src.core.session_types import ObjectTypeEdits
from src.core.session_images import ImageEdits
from src.core.session_tracks import TrackEdits
from src.core.session_objects import ObjectEdits

# Undo history keeps whole asset copies; drop the oldest steps beyond this many bytes.
HISTORY_BUDGET = 256 * 1024 * 1024


class EditSession(AudioEdits, ModelEdits, ObjectTypeEdits, ImageEdits, TrackEdits, MergeEdits, ObjectEdits):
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
        self._track_budget_cache: dict[tuple[int, bytes], tuple[tuple[str, ...], tuple[str, ...]]] = {}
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
        self._stock_audio: AudioData | None = None
        self._audio: AudioData | None = None  # None: the ROM's own (session_audio).
        self._audio_digest = b""
        self._audio_sections: tuple[bytes, bytes] | None = None
        self.audio_revision = 0  # Bumped whenever the audio changes.
        # Size of the exported ROM; growing it is opt-in (section_writer.ROM_SIZES).
        self.rom_size = len(rom.data)
        self._custom_refs: tuple[TextureReference, ...] = ()
        self._model_originals: dict[int, bytes] = {}
        self._model_parsed: dict[int, tuple[bytes, LevelModel]] = {}
        self._material_refs: tuple[TextureReference, ...] | None = None
        self._minimap_refs: tuple[SpriteReference, ...] | None = None
        self._asset_packed_cache: dict[AssetKey, tuple[bytes, bytes]] = {}
        self._export_track_cache: dict[int, tuple[bytes, bytes]] = {}  # Imported tracks before and after re-batching.
        self._image_originals: dict[AssetKey, bytes] = {}
        self._image_uses: ImageUses | None = None
        self._definition_uses: dict[int, DefinitionUse] | None = None
        self._original_object_models: dict[int, ObjectModel] = {}
        self._parsed: dict[int, ObjectMap] = {}
        self._notes: dict[tuple[int, int, str], FieldNote] = {}
        self._structures: dict[int, tuple[EntryIdentity, ...]] = {}
        self._next_identity: dict[int, int] = {}
        self._merges: frozenset[ObjectKey] = frozenset()  # Props that become track triangles (session_merges).
        self._merge_cache: tuple[str, MergePlan] | None = None
        self._object_catalog: tuple[ObjectTemplate, ...] | None = None
        self._name_fonts: tuple[bytes, tuple[NameFont,...]] | None = None
        self._block_cache: dict[AssetType, tuple[bytes, ...]] = {}
        self._object_resources: ObjectResources | None = None
        self.structure_warnings: tuple[str, ...] = ()
        self.experiment_name = ""
        self._history: list[EditChange | AssetChange | AssetGroupChange | TrackImportChange | CompoundChange | GroupChange | ResearchChange | StructureChange | AudioChange] = []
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
        if self._audio_digest:
            digest.update(struct.pack('>I', 0xFFFFFFF7) + self._audio_digest)
        if merged := (self.merged_objects if self._merges else ()):
            digest.update(struct.pack('>II', 0xFFFFFFF6, len(merged)) + b''.join(struct.pack('>2I', *key) for key in merged))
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
            # Not the next free number: it stays used after an undo, which is no unsaved change.
            digest.update(struct.pack('>II', map_id, len(self._structures[map_id])))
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

    # --- Animation clips (Phase 13, animation_clips) ---------------------------------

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
        music = self.music_choices() if self.audio_edited else self._level_references.music
        return replace(self._level_references, music=music, checkpoint_sets=tuple(sorted(sets)), index=index, headers=headers,
                       boss_levels=frozenset(bosses[0:len(bosses) - 1:2]))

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
        self._store_asset(key, raw)

    def _store_asset(self, key: AssetKey, raw: bytes) -> None:
        """Install without checking. Only for project loading, which checks the entry afterwards."""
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

    def _require_idle(self) -> None:
        if self._move is not None or self._group is not None:
            raise EditError("Finish or cancel the active mouse move first")

    def undo(self) -> ObjectKey | None:
        self._require_idle()
        if not self.can_undo:
            return None
        change = self._history[self._cursor - 1]
        install_change(self, change, undone=True)
        self._cursor -= 1
        return focus_change(self, change, undone=True)

    def redo(self) -> ObjectKey | None:
        self._require_idle()
        if not self.can_redo:
            return None
        change = self._history[self._cursor]
        install_change(self, change, undone=False)
        self._cursor += 1
        return focus_change(self, change, undone=False)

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
        return prepare_export(self)

    def export_report(self) -> ExportReport:
        return self._prepare_export()[1]

    def build_rom(self) -> bytes:
        self._require_idle()
        if (not self._modified and not self._assets and not self._custom_textures
                and not self._section_appends and not self._new_models and not self._clip_layouts and not self.audio_edited and not self._merges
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
