"""Track imports, materials, geometry, visibility and minimaps of an editing session. No Qt/OpenGL.

Part of EditSession (editing.py), which holds the data these methods use.
"""
from __future__ import annotations

from dataclasses import replace
import struct
from collections.abc import Callable
import numpy as np
from src.core.edit_changes import CompoundChange, TrackImportChange
from src.core.edit_common import AssetKey, EditError, ObjectKey
from src.core.rom_writer import compress_asset
from src.core.rom import AssetTable, AssetType
from src.core.export_report import AssetDiff, ExportReport, make_export_report
from src.core.level_model import LevelModel
from src.core.geometry import VertexKey, Position, move_vertices, copy_geometry, verify_geometry_stream
from src.core.materials import MaterialEdit, TextureReference, texture_references, edit_materials
from src.core.textures import TextureHeader
from src.core.minimap import SpriteReference, sprite_references, edit_minimap, copy_minimap
from src.core.materials import header_requirements
from src.core.track_visibility import BakeOptions, BakeResult, bake_track, read_visibility, write_visibility
from src.core.track_import import COMPILER_VERSION, validate_import_runtime
from src.core.track_controllers import Controller, find_controllers
from src.core.track_segments import import_project_version, compress_segmented_track, track_budget_issues
from src.core.track_artwork import texture_pool_refs
from src.core.prop_merge import stacking_warnings


class TrackEdits:
    """Track imports, materials, geometry, visibility and minimaps of an editing session."""

    @property
    def material_references(self) -> tuple[TextureReference, ...]:
        if self._material_refs is None:
            self._material_refs = texture_references(self.rom)
        refs = list(self._material_refs)
        for (section, index), raw in self._assets.items():
            if section == AssetType.TEXTURES_3D and index < len(refs):  # Resized textures and new frame counts.
                refs[index] = TextureReference(index, TextureHeader.from_bytes(raw))
        return tuple(refs) + self._custom_refs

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

    def track_budget(self, index: int, raw: bytes) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Draw-command, main-memory and stacking errors/warnings for a track imported over model `index`."""
        cached = self._track_budget_cache.get((index, raw))
        if cached is None:
            model = LevelModel.from_bytes(raw)
            errors, warnings = track_budget_issues(model, validate_import_runtime(model).byte_size)
            cached = errors, warnings + stacking_warnings(model, LevelModel.from_bytes(self.original_asset(AssetType.LEVEL_MODELS, index)))
            if len(self._track_budget_cache) > 8:
                self._track_budget_cache.clear()
            self._track_budget_cache[index, raw] = cached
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
        track_errors, track_warnings = self.track_budget(index, raw)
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
        for edit in edits:
            texture = AssetType.TEXTURES_3D, edit.value
            if edit.kind == 'texture' and texture in self._assets and TextureReference(
                    edit.value, TextureHeader.from_bytes(self._assets[texture])).translucent != TextureReference(
                    edit.value, TextureHeader.from_bytes(self.original_asset(*texture))).translucent:
                raise EditError(f'Texture {edit.value} was changed between opaque and translucent; the game draws those in '
                                'separate passes, so tracks can only use it as it was')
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
