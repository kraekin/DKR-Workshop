"""Builds every ROM section and the export report from a session's edits. No Qt/OpenGL."""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from src.core.edit_common import IMAGE_APPEND_SECTIONS, TRANSLATION, WRITABLE_ASSETS, EditError, raw_map
from src.core.rom_writer import compress_asset, compress_object_map
from src.core.objects import ObjectMap
from src.core.object_dependencies import DefinitionUse
from src.core.rom import INDEX_TABLES, AssetTable, AssetType
from src.core.section_writer import SECTION_SPECS, rebuild_indexed

from src.core.export_report import AssetDiff, ExportReport, make_export_report
from src.core.level_settings import LEVEL_FIELDS, FIELD_BY_KEY, save_layout
from src.core.level_model import LevelModel
from src.core.geometry import geometry_changes, runtime_track_bytes, verify_geometry_stream
from src.core.materials import material_changes
from src.core.minimap import minimap_changes
from src.core.image_assets import (TEXTURE_SECTIONS, IMAGE_SECTIONS, pack_texture, stored_uncompressed,
    texture_from_raw)
from src.core import texture_editing
from src.core.textures import SpriteAsset
from src.core.object_structure import validate_capacity
from src.core import entry_limits, tt_ghosts
from src.core.prop_merge import stacking_warnings
from src.core.track_rebuild import runtime_track
from src.core.track_segments import compress_segmented_track, track_budget_issues
from src.core.track_artwork import validate_custom_texture
from src.core.course_names import prepare_name_sections
from src.core.global_objects import definition_uses, global_diff
from src.core.model_editing import MODEL_ASSETS, prepare_sections as prepare_object_art

if TYPE_CHECKING:
    from src.core.editing import EditSession
    from src.core.session_merges import MergePlan


def prepare_export(session: EditSession) -> tuple[tuple[bytes, ...], ExportReport]:
    """Every section with the session's edits, plus the budget and change report. Cached until the next edit."""
    session._require_idle()
    signature = session._signature()
    if session._report_cache is not None and session._report_cache[0] == signature:
        return session._report_cache[1:]
    for section, index in sorted(session._assets):
        if section == AssetType.LEVEL_MODELS:
            problems = session.track_header_problems(index)
            if problems:
                raise EditError(problems[0])
    sections = [session.rom.data[span.start:span.end] for span in session.rom.sections]
    diffs: list[AssetDiff] = []
    merges = session.merge_plan()
    maps = _object_maps(session, sections, diffs, merges)
    header_uses = definition_uses(session) if any(section == AssetType.OBJECTS for section, _ in session._assets) else {}
    _fixed_entries(session, sections, diffs, header_uses)
    session._export_object_types(sections, diffs, header_uses)
    _block_sections(session, sections, diffs)
    _indexed_sections(session, sections, diffs)
    _course_names(session, sections, diffs)
    session.export_audio(sections, diffs)
    _track_models(session, sections, diffs, merges)
    _images(session, sections, diffs)
    prepared, all_diffs = prepare_object_art(session,
        {key: raw for key, raw in session._assets.items() if key[0] in MODEL_ASSETS}, tuple(sections), tuple(diffs))
    report = make_export_report(session.rom, prepared, all_diffs, rom_size=session.rom_size)
    report = _check_object_maps(session, report, maps)
    level_errors, level_warnings = level_checks(session)
    level_errors, level_warnings = level_errors + merges.errors, level_warnings + merges.warnings
    for index in sorted(session._track_imports.keys() | merges.tracks.keys()):
        if index in merges.tracks:
            model = LevelModel.from_bytes(merges.tracks[index].raw)
            track_errors, track_warnings = track_budget_issues(model, runtime_track(model).byte_size)
            if index in session._track_imports:
                track_warnings += stacking_warnings(model, LevelModel.from_bytes(session.original_asset(AssetType.LEVEL_MODELS, index)))
        else:
            track_errors, track_warnings = session.track_budget(index, session.current_asset(AssetType.LEVEL_MODELS, index))
        level_errors += tuple(f'Track model {index}: {e}' for e in track_errors)
        level_warnings += tuple(f'Track model {index}: {w}' for w in track_warnings)
    level_warnings += tuple(f'Solid object type {name}: parts of its model are too thin at its current size, so racers '
                            'can get stuck on them. Make it larger, or use scenery merged into the track.'
                            for name in session.thin_solid_types())
    audio_errors, audio_warnings = session.audio_problems()
    level_errors, level_warnings = level_errors + audio_errors, level_warnings + audio_warnings + tt_ghosts.export_warnings(session)
    if level_errors or level_warnings:
        report = replace(report, errors=report.errors+level_errors, warnings=report.warnings+level_warnings)
    session._report_cache = signature, prepared, report
    return prepared, report


def _object_maps(session: EditSession, sections: list[bytes], diffs: list[AssetDiff],
                 merges: MergePlan) -> dict[int, tuple[bytes, bytes]]:
    """Placed objects (sections 20/21), without the props merged into a track. Returns each map written, raw and packed."""
    table = session.rom.index_table(AssetType.LEVEL_OBJECT_MAPS)
    map_updates: dict[int, bytes] = {}
    written: dict[int, tuple[bytes, bytes]] = {}
    for map_id in sorted(session._modified.keys() | merges.maps.keys()):
        span = table.span(map_id)
        chunk = sections[21][span.start:span.end]
        if map_id in session._modified:
            raw = session._modified[map_id]
            session._validate_existing_map(map_id, ObjectMap.from_bytes(raw, session.database, map_id=map_id), raw)
        raw = merges.maps[map_id] if map_id in merges.maps else session._modified[map_id]
        cached = session._packed_cache.get(map_id)
        packed = cached[1] if cached is not None and cached[0] == raw else compress_object_map(raw)
        session._packed_cache[map_id] = written[map_id] = (raw, packed)
        uses = tuple(f"{level.index}: {level.name}" for level in session._catalog.levels
                     if map_id in (level.header.object_map_id, level.header.secondary_object_map_id))
        changes: list[str] = []
        current_objects = session.current_map(map_id).objects
        original_objects = session.original_map(map_id).objects
        if map_id in session._structures:
            changes.append(f'Structural map: {len(original_objects)} → {len(current_objects)} entries; stable editor IDs retained.')
            current_ids = {obj.index for obj in current_objects}
            changes.extend(f'Deleted original entry {obj.index}: {obj.definition.name}' for obj in original_objects if obj.index not in current_ids)
            changes.extend(f'Added editor ID {obj.index}: {obj.definition.name}, XYZ {obj.position}' for obj in current_objects if obj.index >= len(original_objects))
        pairs = ((session.original_map(map_id).objects[obj.index], obj) for obj in current_objects if obj.index < len(original_objects))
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
        changes.extend(merges.map_notes.get(map_id, ()))
        diffs.append(AssetDiff(21, map_id, f"Object map {map_id}", len(raw_map(session.original_map(map_id))),
                               len(raw), len(chunk), len(packed), uses, tuple(changes)))
        map_updates[map_id] = packed
    # Preserves section-tail and table-terminator/alignment bytes verbatim.
    sections[20], sections[21] = rebuild_indexed(sections[20], sections[21], map_updates)
    return written


def _fixed_entries(session: EditSession, sections: list[bytes], diffs: list[AssetDiff],
                   header_uses: dict[int, DefinitionUse]) -> None:
    """Same-size entries and whole-section records, written in place."""
    for (section, index), raw in sorted(session._assets.items()):
        if section in (AssetType.LEVEL_MODELS,AssetType.LEVEL_NAMES) or section in IMAGE_SECTIONS or section in MODEL_ASSETS:
            continue  # Compressed model entries are rebuilt with their subtable below.
        if section == TRANSLATION:
            continue  # Written with the new object types below.
        spec = SECTION_SPECS.get(section)
        if spec is not None and section not in WRITABLE_ASSETS:
            if spec.kind == "record":
                session._validate_asset((section, index), raw)
                base = session.rom.section(section)
                sections[int(section)] = raw
                diffs.append(AssetDiff(int(section), index, spec.label, len(base), len(raw), len(base), len(raw),
                                       (), spec.changes(index, base, raw)))
            if spec.kind != "fixed":
                continue  # Indexed sections are rebuilt with their table below.
        session._validate_asset((section, index), raw)
        span = session.rom.index_table(section).span(index)
        base = session.rom.read_asset(section, index)
        sections[int(section)] = sections[int(section)][:span.start] + raw + sections[int(section)][span.end:]
        uses = tuple(f"{level.index}: {level.name}" for level in session._catalog.levels if section == AssetType.LEVEL_HEADERS and level.index == index)
        fields = tuple(f"{field.label}: {field.read(base)} → {field.read(raw)}" for field in LEVEL_FIELDS if field.read(base) != field.read(raw)) if section == AssetType.LEVEL_HEADERS else ()
        changes = fields + tuple(f"byte 0x{i:02X}: 0x{a:02X} → 0x{b:02X}" for i, (a, b) in enumerate(zip(base, raw)) if a != b)
        if section == AssetType.OBJECTS:
            diffs.append(global_diff(session, index, raw, header_uses))
        elif spec is not None and section not in WRITABLE_ASSETS:
            diffs.append(AssetDiff(int(section), index, f"{spec.label} {index}", len(base), len(raw), len(base), len(raw),
                                   (), spec.changes(index, base, raw)))
        else:
            diffs.append(AssetDiff(int(section), index, f"{section.name} {index}", len(base), len(raw), len(base), len(raw), uses, changes))


def _block_sections(session: EditSession, sections: list[bytes], diffs: list[AssetDiff]) -> None:
    """Sections with their own table format (menu and game text)."""
    for section, spec in sorted(SECTION_SPECS.items()):
        if spec.kind != "blocks":
            continue
        updates = {i: raw for (s, i), raw in session._assets.items() if s == section}
        if not updates:
            continue
        assert spec.table is not None and spec.join is not None
        for i, raw in sorted(updates.items()):
            session._validate_asset((section, i), raw)
            base = session.original_asset(section, i)
            diffs.append(AssetDiff(int(section), i, f"{spec.label} {i}", len(base), len(raw), len(base), len(raw),
                                   (), spec.changes(i, base, raw)))
        sections[int(spec.table)], sections[int(section)] = spec.join(
            sections[int(spec.table)], sections[int(section)], updates)


def _indexed_sections(session: EditSession, sections: list[bytes], diffs: list[AssetDiff]) -> None:
    """Registered table/data sections, with new entries."""
    for section, spec in sorted(SECTION_SPECS.items()):
        if spec.kind != "indexed" or section in WRITABLE_ASSETS:
            continue
        updates = {i: raw for (s, i), raw in session._assets.items() if s == section}
        appended = session._section_appends.get(section, ())
        if not updates and not appended:
            continue
        count = session.rom.count(section)
        for i, raw in [*updates.items(), *((count + n, raw) for n, raw in enumerate(appended))]:
            session._validate_asset((section, i), raw)
            base = b"" if i >= count else session.rom.read_asset(section, i)
            diffs.append(AssetDiff(int(section), i, f"{spec.label} {i}" + (" (new)" if i >= count else ""),
                                   len(base), len(raw), len(base), len(raw), (), spec.changes(i, base, raw)))
        table_section = int(INDEX_TABLES[section])
        sections[table_section], sections[int(section)] = rebuild_indexed(
            sections[table_section], sections[int(section)], updates, appended,
            unit=spec.unit, align_data=spec.align_data)


def _course_names(session: EditSession, sections: list[bytes], diffs: list[AssetDiff]) -> None:
    """Course names (sections 24/25)."""
    name_updates={i:raw for (s,i),raw in session._assets.items() if s==AssetType.LEVEL_NAMES}
    if name_updates:
        for i,raw in name_updates.items():session._validate_asset((AssetType.LEVEL_NAMES,i),raw)
        table,names,name_diffs=prepare_name_sections(session.rom,name_updates)
        sections[24],sections[25]=table,names
        before=session.rom.index_table(AssetType.LEVEL_NAMES).offsets[-1]
        after=AssetTable.parse(table,len(names)).offsets[-1]
        diffs.extend(replace(d,changes=d.changes+(f'Whole name block loaded in RAM: {before:,} → {after:,} B ({after-before:+,}); ROM alignment is separate.',)) for d in name_diffs)


def _track_models(session: EditSession, sections: list[bytes], diffs: list[AssetDiff], merges: MergePlan) -> None:
    """Track models (sections 26/27)."""
    model_ids = {index for section, index in session._assets if section == AssetType.LEVEL_MODELS} | merges.tracks.keys()
    if model_ids:
        model_table = session.rom.index_table(AssetType.LEVEL_MODELS)
        model_updates: dict[int, bytes] = {}
        for index in sorted(model_ids):
            span = model_table.span(index)
            chunk = session.rom.section(AssetType.LEVEL_MODELS)[span.start:span.end]
            key = AssetType.LEVEL_MODELS, index
            raw = session.current_asset(*key)
            if key in session._assets:
                session._validate_asset(key, raw)
            imported = index in session._track_imports
            version = session.track_import_version(index)
            overlay = raw
            if imported:
                raw = session.export_track(index)
            split = raw != overlay
            unmerged = raw
            merged = merges.tracks.get(index)
            if merged is not None:
                raw = merged.raw
            cached = session._asset_packed_cache.get(key)
            packed = cached[1] if cached is not None and cached[0] == raw else compress_segmented_track(raw) if version==10 or merged is not None else compress_asset(raw)
            session._asset_packed_cache[key] = raw, packed
            uses = tuple(f"{level.index}: {level.name}" for level in session._catalog.levels if level.header.geometry_id == index)
            base = session.original_asset(*key)
            if raw != base:
                # Material flags (0x200 hidden, 0x2000 water) change the runtime
                # collision/water allocations; any change can move the stream.
                verify_geometry_stream(raw, packed)
                if not imported:
                    runtime_track_bytes(LevelModel.from_bytes(raw))
            comparison = session.track_base(index)
            changes = ((f'Imported track: {LevelModel.from_bytes(base).triangle_count} → {session.track_model(index).triangle_count} faces / {len(session.track_model(index).segments)} segment(s); generated collision and visibility.',) if imported else ())
            changes += material_changes(LevelModel.from_bytes(comparison), session.track_model(index)) + minimap_changes(comparison, unmerged) + geometry_changes(LevelModel.from_bytes(comparison), session.track_model(index))
            if split:
                changes += ('Legacy draw batches split to at most 24 vertices; geometry, face order and collision retained.',)
            changes += merges.notes.get(index, ())
            diffs.append(AssetDiff(27, index, f"Track model {index}", len(base), len(raw), len(chunk), len(packed), uses, changes))
            model_updates[index] = packed
        sections[26], sections[27] = rebuild_indexed(sections[26], sections[27], model_updates)


def _images(session: EditSession, sections: list[bytes], diffs: list[AssetDiff]) -> None:
    """Textures and sprites."""
    for section in sorted(IMAGE_SECTIONS):
        changed = {index for kind, index in session._assets if kind == section}
        additions = session._custom_textures if section==AssetType.TEXTURES_3D else ()
        new_entries = session._section_appends.get(section, ()) if section in IMAGE_APPEND_SECTIONS else ()
        if not changed and not additions and not new_entries:
            continue
        table = session.rom.index_table(section)
        data = session.rom.section(section)
        image_updates: dict[int, bytes] = {}
        appended = list(additions)
        for index in sorted(changed | set(range(len(table), len(table)+len(additions)))):
            added = index>=len(table)
            span = None if added else table.span(index)
            chunk = additions[index-len(table)] if added else data[span.start:span.end]
            if added:
                h=validate_custom_texture(chunk)
                uses=tuple(f'{l.index}: {l.name}' for l in session._catalog.levels if any(t.texture_id==index for t in session.track_model(l.header.geometry_id).textures))
                diffs.append(AssetDiff(int(section),index,f'Dedicated 3D texture {index}',0,len(chunk),0,len(chunk),uses,
                    (f'{h.width}×{h.height} {h.format.name}; static, non-paletted; runtime allocation {len(chunk)+96:,} B when loaded.',)))
            if index in changed:
                key = section, index
                raw = session._assets[key]
                session._validate_asset(key, raw)
                packed = pack_texture(raw) if section in TEXTURE_SECTIONS else raw
                base = session.original_asset(*key)
                uses = tuple(sorted(session.image_uses.levels.get(key, set())))
                details = tuple(sorted(session.image_uses.direct.get(key, set())))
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
            session._validate_image_append(section, index, raw)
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


def _check_object_maps(session: EditSession, report: ExportReport, maps: dict[int, tuple[bytes, bytes]]) -> ExportReport:
    """Adds the load-buffer, in-place inflate and object-count errors of changed maps."""
    from src.core.structure import workspace_usage
    workspace_errors = tuple(f'Object map {map_id}: {error}' for map_id, (raw, packed) in sorted(maps.items())
        for error in workspace_usage(len(raw), len(packed)).errors)
    if workspace_errors:
        report = replace(report, errors=report.errors+workspace_errors)
    from src.core.compression import CompressionError, audit_inplace_rare
    inflate_errors: list[str] = []
    for map_id, (_, packed) in sorted(maps.items()):
        try:
            audit_inplace_rare(packed)
        except CompressionError as error:
            inflate_errors.append(f'Object map {map_id}: in-place inflater: {error}')
    if inflate_errors:
        report = replace(report, errors=report.errors+tuple(inflate_errors))
    if session._structures:
        try:
            validate_capacity(session, tuple(session._map_state(m) for m in sorted(session._structures)))
        except ValueError as error:
            report = replace(report, errors=report.errors+(str(error),))
    return report


def level_checks(session: EditSession) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Whole-level checks for levels whose object maps or header changed."""
    errors: list[str] = []
    warnings: list[str] = []
    headers = {index for section, index in session._assets if section == AssetType.LEVEL_HEADERS}
    field = FIELD_BY_KEY['checkpoint_sets']
    for level in session._catalog.levels:
        header = session.level_header(level.index)
        maps = {m for m in (header.object_map_id, header.secondary_object_map_id) if m >= 0}
        if not (maps & session._modified.keys()) and level.index not in headers:
            continue
        label = f'Level {level.index} ({level.name})'
        level_errors, level_warnings = entry_limits.level_issues(
            obj for m in sorted(maps) for obj in session.current_map(m).objects)
        errors.extend(f'{label}: {e}' for e in level_errors)
        warnings.extend(f'{label}: {w}' for w in level_warnings)
        original = {int(obj.value('vehicleType', 0)) for m in maps for obj in session.original_map(m).objects
                    if obj.definition.behavior_id == 13 and not obj.value('isAltCheckpoint', 0)}
        current = set(session.level_references(level.index).checkpoint_sets)
        for vehicle, chosen in zip(('Car', 'Hovercraft', 'Plane'), field.read(session.current_asset(AssetType.LEVEL_HEADERS, level.index))):
            if chosen in original and chosen not in current:
                warnings.append(f'{label}: {vehicle} uses checkpoint set {chosen}, which no longer has any '
                                'main checkpoints; races on this course will not track laps or guide AI')
    if headers:
        count = session.rom.count(AssetType.LEVEL_HEADERS)
        before = save_layout(tuple(session.original_asset(AssetType.LEVEL_HEADERS, i) for i in range(count)))
        after = save_layout(tuple(session.current_asset(AssetType.LEVEL_HEADERS, i) for i in range(count)))
        if before[0] != after[0]:
            warnings.append('Level types changed which levels own progress-save bits: save files made with the '
                            'original game (or another layout) will show the wrong races as finished')
        if before[1] != after[1]:
            warnings.append('Level types or allowed vehicles changed the time-record save layout: records in '
                            'existing save files will move to other tracks')
    return tuple(dict.fromkeys(errors)), tuple(dict.fromkeys(warnings))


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
