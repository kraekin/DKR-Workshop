"""Versioned project serialization and dependency-ordered loading, without Qt/GL.

The session owns editable state/history; this module owns the on-disk schema.
Load into a private session and validate structural maps before header references.
"""
from __future__ import annotations

# SHA-1 preserves legacy ROM/project identifiers, never authentication. See docs/HASHING_SAFETY.md.

import hashlib
from pathlib import Path
from typing import Any

from src.core.editing import EditError, EditSession, AssetKey, ObjectKey, IMAGE_APPEND_SECTIONS, TRANSLATION, WRITABLE_ASSETS, _integer, _raw_map
from src.core import animation_clips, audio_edit, object_types
from src.core.geometry import geometry_changed
from src.core.image_assets import IMAGE_SECTIONS, TEXTURE_SECTIONS
from src.core.level_header import LevelNames
from src.core.materials import uses_track_effects, validate_material_edit
from src.core.minimap import validate_model_edit
from src.core.model_editing import MODEL_ASSETS
from src.core.object_structure import MAX_IDENTITY, state_document, state_from_document, validate_capacity
from src.core.rom import REV1_SHA1, AssetType, RomImage, read_json
from src.core.section_writer import ROM_SIZES, SECTION_SPECS
from src.core.texture_editing import MAX_NEW_SPRITES, MAX_NEW_TEXTURES

PROJECT_VERSION = 22
# Largest hex-encoded entry a generic section edit may carry (16 MiB decoded).
MAX_SECTION_ENTRY = 16 * 1024 * 1024


def _generic(section: AssetType) -> bool:
    """Sections stored as v16 section_edits rather than older asset_edits."""
    return section in SECTION_SPECS and section not in WRITABLE_ASSETS


def _image_rebuilt(session: EditSession, section: AssetType, index: int, raw: bytes) -> bool:
    """True when an image edit changes more than pixels, timing or a sprite anchor (needs v17)."""
    from src.core.image_assets import validate_sprite_edit, validate_texture_edit
    try:
        if section in TEXTURE_SECTIONS:
            validate_texture_edit(session.original_asset(section, index), raw, session.rom.section(AssetType.EMPTY_14))
        else:
            validate_sprite_edit(session.original_asset(section, index), raw)
    except ValueError:
        return True
    return False


def _hex_entry(value: object, what: str) -> bytes:
    if not isinstance(value, str) or len(value) > 2 * MAX_SECTION_ENTRY or len(value) % 2:
        raise EditError(f"Invalid {what} binary size")
    try:
        return bytes.fromhex(value)
    except ValueError as error:
        raise EditError(f"Invalid {what} hex") from error
from src.core.track_artwork import MAX_CUSTOM_TEXTURES
from src.core.track_import import COMPILER_VERSION, validate_compiled_track


def project_document(session: EditSession, selected_level: int = 0) -> dict[str, Any]:
    session._require_idle()
    _integer(selected_level, 0, 64)
    edits: list[dict[str, Any]] = []
    for map_id in session.modified_maps:
        if map_id in session._structures:
            continue
        for original, current in zip(session.original_map(map_id).objects, session.current_map(map_id).objects):
            if original.raw_data == current.raw_data:
                continue
            assert original.raw_data is not None and current.raw_data is not None
            edits.append({"map_id": map_id, "entry_index": current.index, "object_id": original.object_id,
                          "base_entry_sha1": hashlib.sha1(original.raw_data, usedforsecurity=False).hexdigest(),
                          "bytes": [{"offset": i, "value": b} for i, (a, b) in enumerate(zip(original.raw_data, current.raw_data)) if a != b]})
    asset_edits = []
    for (section, index), raw in sorted(session._assets.items()):
        if section==AssetType.LEVEL_NAMES:continue  # Variable-length names use the v12 records below.
        if section == TRANSLATION:
            continue  # Object IDs of new object types are saved with them (v19).
        if _generic(section):
            continue  # Registered data sections use the v16 records below.
        if section == AssetType.OBJECT_MODELS and len(raw) != len(session.original_asset(section, index)):
            continue  # Canonical variable layouts use v15 records below.
        if section==AssetType.LEVEL_MODELS and index in session._track_imports:
            continue
        if section in IMAGE_SECTIONS and len(raw) != len(session.original_asset(section, index)):
            continue  # Resized textures and sprite tables use the v17 records below.
        base = session.original_asset(section, index)
        asset_edits.append({"section": int(section), "index": index,
                            "encoding": "texture-decoded" if section in TEXTURE_SECTIONS else "rare-decoded" if section == AssetType.LEVEL_MODELS or section in MODEL_ASSETS else "raw",
                            "base_asset_sha1": hashlib.sha1(base, usedforsecurity=False).hexdigest(),
                            "bytes": [{"offset": i, "value": b} for i, (a, b) in enumerate(zip(base, raw)) if a != b]})
    notes = [{"map_id": key[0], "entry_index": key[1], "field": key[2],
              "base_entry_sha1": hashlib.sha1(session._note_base(key[:2]), usedforsecurity=False).hexdigest(),
              "text": value.text, "result": value.result} for key, value in sorted(session._notes.items())]
    geometry = any(section == AssetType.LEVEL_MODELS and geometry_changed(session.track_base(index), raw)
                   for (section, index), raw in session._assets.items())
    name_edits=[{'index':i,'encoding':'raw-names','base_asset_sha1':hashlib.sha1(session.original_asset(s,i), usedforsecurity=False).hexdigest(),'data':raw.hex()}
        for (s,i),raw in sorted(session._assets.items()) if s==AssetType.LEVEL_NAMES]
    global_edits = any(section == AssetType.OBJECTS for section, _ in session._assets)
    model_edits = any(section in MODEL_ASSETS for section, _ in session._assets)
    rebuilds = [{'index': i, 'base_asset_sha1': hashlib.sha1(session.original_asset(s, i), usedforsecurity=False).hexdigest(),
        'encoding': 'animated-model' if session.stock_clip_ids(session.object_model_source(i)) else 'static-model', 'data': raw.hex()}
        for (s, i), raw in sorted(session._assets.items())
        if s == AssetType.OBJECT_MODELS and len(raw) != len(session.original_asset(s, i))]
    # Version 20: clip lists (Phase 13). Stock clips by asset ID, new clips as data.
    clip_layouts = [{'model': model, 'clips': [{'stock': ref} if isinstance(ref, int) else {'data': ref.hex()} for ref in layout]}
                    for model, layout in sorted(session._clip_layouts.items())]
    section_edits = [{"section": int(s), "index": i,
                      "base_sha1": hashlib.sha1(session.original_asset(s, i), usedforsecurity=False).hexdigest(),
                      "data": raw.hex()} for (s, i), raw in sorted(session._assets.items()) if _generic(s)]
    section_appends = [{"section": int(s), "entries": [raw.hex() for raw in entries]}
                       for s, entries in sorted(session._section_appends.items()) if entries and _generic(s)]
    image_appends = [{"section": int(s), "entries": [raw.hex() for raw in entries]}
                     for s, entries in sorted(session._section_appends.items()) if entries and s in IMAGE_APPEND_SECTIONS]
    image_rebuilds = [{"section": int(s), "index": i,
                       "base_asset_sha1": hashlib.sha1(session.original_asset(s, i), usedforsecurity=False).hexdigest(),
                       "encoding": "texture-decoded" if s in TEXTURE_SECTIONS else "raw", "data": raw.hex()}
                      for (s, i), raw in sorted(session._assets.items())
                      if s in IMAGE_SECTIONS and len(raw) != len(session.original_asset(s, i))]
    rebuilt_images = bool(image_appends or image_rebuilds) or any(
        s in IMAGE_SECTIONS and _image_rebuilt(session, s, i, raw) for (s, i), raw in session._assets.items())
    grown = session.rom_size != len(session.rom.data)
    stock_headers = session.rom.count(AssetType.OBJECTS)
    new_types = [{'object_id': session.object_type_id(stock_headers + i), 'source': session.object_type_source(stock_headers + i),
                  'source_sha1': hashlib.sha1(session.rom.read_asset(AssetType.OBJECTS, session.object_type_source(stock_headers + i)),
                                              usedforsecurity=False).hexdigest(), 'data': raw.hex()}
                 for i, raw in enumerate(session.section_appends(AssetType.OBJECTS))]
    new_models = [{'source': source, 'source_sha1': hashlib.sha1(session.original_asset(AssetType.OBJECT_MODELS, source),
                                                                 usedforsecurity=False).hexdigest()}
                  for source in session._new_models]
    # Version 18: track effects and visibility rows (Phase 11).
    effects = any(section == AssetType.LEVEL_MODELS and uses_track_effects(session.original_asset(section, index), raw)
                  for (section, index), raw in session._assets.items() if index not in session._track_imports)
    effects |= any(uses_track_effects(baseline, session.current_asset(AssetType.LEVEL_MODELS, index))
                   for index, baseline in session._track_imports.items())
    animated_rebuilds = any(row['encoding'] == 'animated-model' for row in rebuilds)
    merges = [{'map_id': key[0], 'entry_index': key[1]} for key in session.merged_objects]
    document = {"format": "dkr-object-project", "version": PROJECT_VERSION if merges else 21 if session.audio_edited else 20 if clip_layouts or animated_rebuilds else 19 if new_types or new_models else 18 if effects else 17 if rebuilt_images else 16 if section_edits or section_appends or grown else 15 if rebuilds else 14 if model_edits else 13 if global_edits else 12 if name_edits else 11 if session._custom_textures else max((session.track_import_version(i) for i in session._track_imports),default=0) if session._track_imports else 8 if geometry else 7 if session._structures else 6,
            "base_rom": {"sha1": REV1_SHA1, "path": str(session.rom.source_path or "")},
            "selected_level": selected_level, "edits": edits, "asset_edits": asset_edits,
            "research": {"experiment": session.experiment_name, "notes": notes}}
    if name_edits:document['course_names']=name_edits
    if new_types:
        document['object_types'] = new_types
    if new_models:
        document['object_models'] = new_models
    if clip_layouts:
        document['clip_layouts'] = clip_layouts
    if session.audio_edited:  # Version 21 (Phase 15).
        document['audio'] = audio_edit.document(session.stock_audio, session.audio)
    if merges:  # Version 22 (Phase 16).
        document['track_merges'] = merges
    if section_edits:
        document['section_edits'] = section_edits
    if section_appends:
        document['section_appends'] = section_appends
    if image_appends:
        document['image_appends'] = image_appends
    if image_rebuilds:
        document['image_rebuilds'] = image_rebuilds
    if grown:
        document['rom_size'] = session.rom_size
    if rebuilds:document['object_rebuilds'] = rebuilds
    if session._structures:
        document['structural_maps'] = [state_document(session, session._map_state(m),
            session._next_identity.get(m, len(session.original_map(m).objects))) for m in sorted(session._structures)]
    if session._custom_textures:
        document['custom_textures'] = [raw.hex() for raw in session._custom_textures]
    if session._track_imports:
        document['track_imports'] = [{'index':index,
            'base_asset_sha1':hashlib.sha1(session.original_asset(AssetType.LEVEL_MODELS,index), usedforsecurity=False).hexdigest(),
            'baseline':baseline.hex(),'current':session.current_asset(AssetType.LEVEL_MODELS,index).hex(),
            'compiler':session.baseline_compiler(baseline)}
            for index,baseline in sorted(session._track_imports.items())]
    return document



def _load_object_models(session: EditSession, rows: object) -> None:
    """New object models (v19): copies of stock static models; their edits follow as ordinary model edits."""
    stock = session.rom.count(AssetType.OBJECT_MODELS)
    if not isinstance(rows, list) or len(rows) > object_types.MAX_MODELS - stock:
        raise EditError('Invalid new object model list')
    for row in rows:
        if not isinstance(row, dict):
            raise EditError('Invalid new object model record')
        source = _integer(row.get('source'), 0, stock - 1)
        if row.get('source_sha1') != hashlib.sha1(session.original_asset(AssetType.OBJECT_MODELS, source), usedforsecurity=False).hexdigest():
            raise EditError('New object model was copied from a different original')
        session.add_object_model(source)


def _load_clip_layouts(session: EditSession, rows: object) -> None:
    """Clip lists (v20), after models and model edits so clips are checked against the final vertex groups."""
    if not isinstance(rows, list) or len(rows) > session.object_model_count:
        raise EditError('Invalid clip list records')
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise EditError('Invalid clip list record')
        model = _integer(row.get('model'), 0, session.object_model_count - 1)
        clips = row.get('clips')
        if model in seen or not isinstance(clips, list) or len(clips) > animation_clips.MAX_CLIPS:
            raise EditError('Duplicate or invalid clip list')
        seen.add(model)
        layout: list[int | bytes] = []
        for clip in clips:
            if isinstance(clip, dict) and set(clip) == {'stock'}:
                layout.append(_integer(clip['stock'], 0, session.rom.count(AssetType.OBJECT_ANIMATIONS) - 1))
            elif isinstance(clip, dict) and set(clip) == {'data'}:
                layout.append(_hex_entry(clip['data'], 'clip'))
            else:
                raise EditError('Invalid clip record')
        try:
            session._install_clip_layout(model, tuple(layout))
        except ValueError as error:
            raise EditError(f'Model {model} clips: {error}') from error


def _load_merges(session: EditSession, rows: object) -> None:
    """Props merged into their track (v22), once every object, model and track edit is in place."""
    if not isinstance(rows, list) or len(rows) > 100000:
        raise EditError('Invalid merged prop list')
    merges: set[ObjectKey] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise EditError('Invalid merged prop record')
        key = _integer(row.get('map_id'), 0, session.rom.count(AssetType.LEVEL_OBJECT_MAPS) - 1), _integer(row.get('entry_index'), 0, MAX_IDENTITY - 1)
        if key in merges:
            raise EditError('Duplicate merged prop')
        session.object(key)
        merges.add(key)
    session._install_merges(merges)


class _Installer:
    """Installs a project's edits, which may depend on edits that come later in the file.

    Examples: a level that takes a race slot another level gives up, or a course name in a new glyph.
    An entry that is refused goes in anyway and is checked again once the whole project is loaded.
    """

    def __init__(self, session: EditSession) -> None:
        self.session = session
        self.refused: dict[AssetKey, ValueError] = {}

    def install(self, key: AssetKey, raw: bytes) -> None:
        try:
            self.session._install_asset(key, raw)
        except ValueError as error:
            self.refused[key] = error
            self.session._store_asset(key, raw)

    def finish(self) -> None:
        for key in self.refused:
            raw = self.session.current_asset(*key)
            # Some limits only count what an entry adds, so check it against its original, not itself.
            self.session._store_asset(key, self.session.original_asset(*key))
            self.session._install_asset(key, raw)


def _load_object_types(session: EditSession, rows: object) -> None:
    """New object types (v19), each installed as its own copy so sources and IDs are checked in order."""
    stock = session.rom.count(AssetType.OBJECTS)
    if not isinstance(rows, list) or len(rows) > object_types.MAX_HEADERS - stock:
        raise EditError('Invalid new object type list')
    for row in rows:
        if not isinstance(row, dict):
            raise EditError('Invalid new object type record')
        source = _integer(row.get('source'), 0, stock - 1)
        object_id = _integer(row.get('object_id'), 0, object_types.UNMAPPED - 1)
        if row.get('source_sha1') != hashlib.sha1(session.rom.read_asset(AssetType.OBJECTS, source), usedforsecurity=False).hexdigest():
            raise EditError('New object type was copied from a different original')
        raw = _hex_entry(row.get('data'), 'object type')
        name = object_types.header_name(raw)
        try:
            object_types.with_name(raw, name)
        except ValueError as error:
            raise EditError(f'New object type: {error}') from error
        session.add_object_type(source, name, object_id)
        header = session.object_header_count - 1
        session._install_asset((AssetType.OBJECTS, header), raw)


def load_project(session_type: type[EditSession], path: Path, *, base_path: Path | None = None,
                 base_rom: RomImage | None = None) -> EditSession:
    """`base_rom` uses an already loaded original ROM instead of reading the project's ROM path."""
    document = read_json(path)
    if (any(key in document for key in ('structural_edits', 'stable_entries'))
            or ('structural_maps' in document and document.get('version') not in range(7, PROJECT_VERSION + 1))
            or ('track_imports' in document and document.get('version') not in range(9, PROJECT_VERSION + 1))
            or ('custom_textures' in document and document.get('version') not in range(11, PROJECT_VERSION + 1))
            or ('course_names' in document and document.get('version') not in range(12, PROJECT_VERSION + 1))
            or ('object_rebuilds' in document and document.get('version') not in range(15, PROJECT_VERSION + 1))):
        raise EditError('Legacy structural drafts cannot be installed in editor projects')
    if document.get("format") != "dkr-object-project" or type(document.get("version")) is not int or document["version"] not in range(1, PROJECT_VERSION + 1):
        raise EditError("Unsupported DKR object project format/version")
    if any(key in document for key in ('section_edits', 'section_appends', 'rom_size')) and document['version'] < 16:
        raise EditError("Section edits and ROM size need a version 16 project")
    if any(key in document for key in ('image_appends', 'image_rebuilds')) and document['version'] < 17:
        raise EditError("New and rebuilt textures and sprites need a version 17 project")
    if 'clip_layouts' in document and document['version'] < 20:
        raise EditError('Clip lists need a version 20 project')
    if 'audio' in document and document['version'] < 21:
        raise EditError('Audio edits need a version 21 project')
    if 'track_merges' in document and document['version'] < 22:
        raise EditError('Merged props need a version 22 project')
    if any(key in document for key in ('object_types', 'object_models')) and document['version'] < 19:
        raise EditError("New object types and models need a version 19 project")
    base = document.get("base_rom")
    if not isinstance(base, dict) or base.get("sha1") != REV1_SHA1 or not isinstance(base.get("path"), str) or not base["path"]:
        raise EditError("Project does not identify an original USA Rev 1 base ROM")
    source_path = base_path or Path(base["path"])
    if not source_path.is_absolute():
        source_path = path.resolve().parent / source_path
    session = session_type(base_rom if base_rom is not None else RomImage.from_file(source_path))
    installer = _Installer(session)
    try:
        _load_edits(session, document, installer)
        installer.finish()
    except ValueError:
        raise
    except Exception as error:
        # A damaged entry that was refused can break the code that reads it later; report the refusal.
        if installer.refused:
            raise next(iter(installer.refused.values())) from error
        raise
    session._history.clear()
    session._cursor = 0
    session.last_key, session.last_asset_key, session.last_keys = None, None, ()
    session.selected_level = _integer(document.get("selected_level", 0), 0, 64)
    session.project_path = path.resolve()
    session._saved_signature = session._signature()
    return session


def _load_edits(session: EditSession, document: dict[str, Any], installer: _Installer) -> None:
    pool = document.get('custom_textures',[])
    if not isinstance(pool,list) or len(pool)>MAX_CUSTOM_TEXTURES:
        raise EditError('Invalid custom texture pool')
    decoded = []
    for value in pool:
        if not isinstance(value,str) or not 0<len(value)<=2*(4096+32) or len(value)%2:
            raise EditError('Invalid custom texture binary size')
        try:decoded.append(bytes.fromhex(value))
        except ValueError as error:raise EditError('Invalid custom texture hex') from error
    session._set_texture_pool(tuple(decoded))
    edits = document.get("edits")
    if not isinstance(edits, list) or len(edits) > 9426:
        raise EditError("Invalid project edit list")
    keys: set[ObjectKey] = set()
    for edit in edits:
        if not isinstance(edit, dict):
            raise EditError("Invalid project object edit")
        key = (_integer(edit.get("map_id"), 0, 137), _integer(edit.get("entry_index"), 0, 9425))
        if key in keys:
            raise EditError("Duplicate project object edit")
        keys.add(key)
        obj = session.object(key)
        assert obj.raw_data is not None and obj.offset is not None
        if type(edit.get("object_id")) is not int or edit["object_id"] != obj.object_id or edit.get("base_entry_sha1") != hashlib.sha1(obj.raw_data, usedforsecurity=False).hexdigest():
            raise EditError("Project object does not match its base entry")
        changes = edit.get("bytes")
        if not isinstance(changes, list) or len(changes) > obj.byte_size - 2:
            raise EditError("Invalid project byte changes")
        offsets: set[int] = set()
        raw = bytearray(obj.raw_data)
        for change in changes:
            if not isinstance(change, dict):
                raise EditError("Invalid project byte edit")
            offset = _integer(change.get("offset"), 2, obj.byte_size - 1)
            if offset in offsets:
                raise EditError("Duplicate project byte offset")
            offsets.add(offset)
            raw[offset] = _integer(change.get("value"), 0, 255)
        model = _raw_map(session.current_map(key[0]))
        session._install(key[0], model[:obj.offset] + raw + model[obj.offset + obj.byte_size:])
    # New section entries go in first (checked further down, once every other edit
    # is loaded): object headers may already refer to new particles and emitters.
    appends = document.get('section_appends', [])
    if not isinstance(appends, list) or len(appends) > 50:
        raise EditError('Invalid section append list')
    appended_sections: set[AssetType] = set()
    for row in appends:
        if not isinstance(row, dict):
            raise EditError('Invalid section append record')
        section = AssetType(_integer(row.get('section'), 0, 49))
        spec = SECTION_SPECS.get(section)
        entries = row.get('entries')
        if (spec is None or not _generic(section) or section in appended_sections or not isinstance(entries, list)
                or not 0 < len(entries) <= spec.max_appends):
            raise EditError('Section cannot take these new entries')
        appended_sections.add(section)
        session._install_section_appends(section, tuple(_hex_entry(v, 'appended entry') for v in entries))
    image_appends = document.get('image_appends', [])
    if not isinstance(image_appends, list) or len(image_appends) > len(IMAGE_APPEND_SECTIONS):
        raise EditError('Invalid new image list')
    new_images: dict[AssetType, tuple[bytes, ...]] = {}
    for row in image_appends:
        section = AssetType(_integer(row.get('section'), 0, 49)) if isinstance(row, dict) else None
        entries = row.get('entries') if isinstance(row, dict) else None
        limit = MAX_NEW_TEXTURES if section == AssetType.TEXTURES_2D else MAX_NEW_SPRITES
        if section not in IMAGE_APPEND_SECTIONS or section in new_images or not isinstance(entries, list) or not 0 < len(entries) <= limit:
            raise EditError('Invalid new texture or sprite records')
        new_images[section] = tuple(_hex_entry(v, 'new image') for v in entries)
    for section in sorted(new_images, key=lambda s: s != AssetType.TEXTURES_2D):
        session._install_section_appends(section, new_images[section])
    for section in sorted(new_images, key=lambda s: s != AssetType.TEXTURES_2D):
        for offset, raw in enumerate(new_images[section]):
            session._validate_image_append(section, session.rom.count(section) + offset, raw)
    rebuilt = document.get('image_rebuilds', [])
    if not isinstance(rebuilt, list) or len(rebuilt) > sum(session.rom.count(s) for s in IMAGE_SECTIONS):
        raise EditError('Invalid rebuilt image list')
    rebuilt_keys: set[AssetKey] = set()
    for row in rebuilt:
        if not isinstance(row, dict):
            raise EditError('Invalid rebuilt image record')
        section = AssetType(_integer(row.get('section'), 0, 49))
        if section not in IMAGE_SECTIONS:
            raise EditError('Invalid rebuilt image section')
        key = (section, _integer(row.get('index'), 0, session.rom.count(section) - 1))
        if key in rebuilt_keys or row.get('encoding') != ("texture-decoded" if section in TEXTURE_SECTIONS else "raw"):
            raise EditError('Duplicate or invalid rebuilt image record')
        if row.get('base_asset_sha1') != hashlib.sha1(session.original_asset(*key), usedforsecurity=False).hexdigest():
            raise EditError(f'Rebuilt {section.name} {key[1]} was made from a different original')
        rebuilt_keys.add(key)
        installer.install(key, _hex_entry(row.get('data'), 'rebuilt image'))
    if 'audio' in document:  # Before level headers, which can use added songs.
        try:
            session._install_audio(audio_edit.from_document(session.stock_audio, document['audio']))
        except ValueError as error:
            raise EditError(f'Audio: {error}') from error
    _load_object_models(session, document.get('object_models', []))
    asset_edits = document.get("asset_edits", [])
    if not isinstance(asset_edits, list) or len(asset_edits) > sum(session.asset_source.count(section) for section in WRITABLE_ASSETS) or (document["version"] == 1 and asset_edits):
        raise EditError("Invalid project asset edit list")
    asset_keys: set[AssetKey] = set()
    headers: list[tuple[AssetKey, bytes]] = []
    for edit in asset_edits:
        if not isinstance(edit, dict):
            raise EditError("Invalid project asset edit")
        section = _integer(edit.get("section"), 0, 49)
        if section not in WRITABLE_ASSETS or section==AssetType.LEVEL_NAMES or (section in MODEL_ASSETS and document['version'] < 14) or (section == AssetType.OBJECTS and document['version'] < 13) or (section == AssetType.LEVEL_MODELS and document["version"] < 4) or (section in IMAGE_SECTIONS and document["version"] < 6):
            raise EditError("Editing this asset type is not enabled")
        if edit.get("encoding", "raw") != ("texture-decoded" if section in TEXTURE_SECTIONS else "rare-decoded" if section == AssetType.LEVEL_MODELS or section in MODEL_ASSETS else "raw"):
            raise EditError("Invalid asset edit encoding")
        key = (AssetType(section), _integer(edit.get("index"), 0, session.asset_source.count(AssetType(section)) - 1))
        if key in asset_keys:
            raise EditError("Duplicate project asset edit")
        asset_keys.add(key)
        original = session.original_asset(*key)
        if edit.get("base_asset_sha1") != hashlib.sha1(original, usedforsecurity=False).hexdigest():
            raise EditError("Project asset does not match its base")
        changes = edit.get("bytes")
        if not isinstance(changes, list) or len(changes) > len(original):
            raise EditError("Invalid project asset byte changes")
        raw = bytearray(original)
        offsets: set[int] = set()
        for change in changes:
            if not isinstance(change, dict):
                raise EditError("Invalid project asset byte edit")
            offset = _integer(change.get("offset"), 0, len(raw) - 1)
            if offset in offsets:
                raise EditError("Duplicate project asset byte offset")
            offsets.add(offset)
            raw[offset] = _integer(change.get("value"), 0, 255)
        if section == AssetType.LEVEL_MODELS and document["version"] < 18 and uses_track_effects(original, bytes(raw)):
            raise EditError("Track effect or visibility edits need a version 18 project")
        if section == AssetType.LEVEL_MODELS and document["version"] == 4:
            try:
                validate_material_edit(original, bytes(raw), session.material_references)
            except ValueError as error:
                raise EditError(str(error)) from error
        if section == AssetType.LEVEL_MODELS and 5 <= document['version'] <= 7:
            try:
                validate_model_edit(original, bytes(raw), session.material_references, session.minimap_references)
            except ValueError as error:
                raise EditError(str(error)) from error
        if section == AssetType.LEVEL_HEADERS:
            # These references can point to checkpoint sets created in structural_maps.
            headers.append((key, bytes(raw)))
        else:
            installer.install(key, bytes(raw))
    object_rebuilds = document.get('object_rebuilds', [])
    if not isinstance(object_rebuilds, list) or len(object_rebuilds) > session.object_model_count:
        raise EditError('Invalid static object rebuild list')
    from src.core.object_rebuild import MAX_MODEL_BYTES, validate_rebuild
    for row in object_rebuilds:
        if not isinstance(row, dict):
            raise EditError('Invalid static object rebuild record')
        index = _integer(row.get('index'), 0, session.object_model_count-1)
        key = AssetType.OBJECT_MODELS, index
        original = session.original_asset(*key)
        encoding = 'animated-model' if session.stock_clip_ids(session.object_model_source(index)) else 'static-model'
        if key in asset_keys or row.get('encoding') != encoding or (encoding == 'animated-model' and document['version'] < 20) or row.get('base_asset_sha1') != hashlib.sha1(original, usedforsecurity=False).hexdigest():
            raise EditError('Duplicate/mixed static model edit or incorrect base/encoding')
        value = row.get('data')
        if not isinstance(value, str) or not 0 < len(value) <= 2*MAX_MODEL_BYTES or len(value) % 2:
            raise EditError('Invalid static model binary size')
        try:
            raw = bytes.fromhex(value)
        except ValueError as error:
            raise EditError('Invalid static model hex') from error
        validate_rebuild(session.rom, session.object_model_source(index), original, raw)
        session._install_asset(key, raw)
        asset_keys.add(key)
    _load_clip_layouts(session, document.get('clip_layouts', []))
    _load_object_types(session, document.get('object_types', []))
    imports = document.get('track_imports',[])
    if not isinstance(imports,list) or len(imports)>session.rom.count(AssetType.LEVEL_MODELS):
        raise EditError('Invalid imported track list')
    imported_ids: set[int] = set()
    for row in imports:
        if not isinstance(row,dict):
            raise EditError('Invalid imported track record')
        index = _integer(row.get('index'),0,session.rom.count(AssetType.LEVEL_MODELS)-1)
        key = AssetType.LEVEL_MODELS,index
        if index in imported_ids or key in asset_keys:
            raise EditError('Duplicate or mixed imported track edits')
        imported_ids.add(index)
        if row.get('base_asset_sha1') != hashlib.sha1(session.original_asset(*key), usedforsecurity=False).hexdigest():
            raise EditError('Imported track does not match its base ROM model')
        buffers = []
        for name in ('baseline','current'):
            value = row.get(name)
            if not isinstance(value,str) or not 0 < len(value) <= 2*0x82A00 or len(value)%2:
                raise EditError('Invalid imported track binary size')
            try:buffers.append(bytes.fromhex(value))
            except ValueError as error:raise EditError('Invalid imported track hex data') from error
        baseline,current = buffers
        # Projects before compiler versions were recorded used version 1.
        compiler = row.get('compiler', 1)
        if type(compiler) is not int or not 1 <= compiler <= 1000:
            raise EditError('Invalid imported track compiler version')
        if compiler != COMPILER_VERSION:
            session._baseline_compilers[baseline] = compiler
        if document['version']==9 and compiler == COMPILER_VERSION:
            validate_compiled_track(session.original_asset(*key),baseline,
                session.material_references,session.minimap_references)
        elif document['version']==9 and session._baseline_version(index,baseline)!=9:
            raise EditError('Version 9 projects hold single-segment track imports only')
        if document['version'] < 18 and uses_track_effects(baseline, current):
            raise EditError('Track effect or visibility edits need a version 18 project')
        session._install_track_import(index,current,baseline)
    structures = document.get('structural_maps', [])
    if not isinstance(structures, list) or len(structures) > 138:
        raise EditError('Invalid structural map list')
    states = []
    counters = {}
    for row in structures:
        state, counter = state_from_document(session, row)
        if state.map_id in counters or any(key[0] == state.map_id for key in keys):
            raise EditError('Duplicate structural map or mixed legacy/structural edits')
        states.append(state)
        counters[state.map_id] = counter
    session._install_states(tuple(states))
    session._next_identity.update(counters)
    # Every referenced map is now available; validate against the complete project.
    for key, raw in headers:
        installer.install(key, raw)
    names=document.get('course_names',[])
    if not isinstance(names,list) or len(names)>session.rom.count(AssetType.LEVEL_NAMES):
        raise EditError('Invalid course-name edit list')
    name_ids:set[int]=set()
    for row in names:
        if not isinstance(row,dict):raise EditError('Invalid course-name record')
        index=_integer(row.get('index'),0,session.rom.count(AssetType.LEVEL_NAMES)-1)
        original=session.original_asset(AssetType.LEVEL_NAMES,index)
        if index in name_ids or row.get('encoding')!='raw-names' or row.get('base_asset_sha1')!=hashlib.sha1(original, usedforsecurity=False).hexdigest():
            raise EditError('Duplicate course name or incorrect base/encoding')
        value=row.get('data')
        if not isinstance(value,str) or not 0<len(value)<=2*(len(original)+3*64) or len(value)%2:
            raise EditError('Invalid course-name binary size')
        try:raw=bytes.fromhex(value)
        except ValueError as error:raise EditError('Invalid course-name hex') from error
        installer.install((AssetType.LEVEL_NAMES,index),raw)
        name_ids.add(index)
    rom_size = document.get('rom_size', len(session.rom.data))
    if type(rom_size) is not int or rom_size not in ROM_SIZES or rom_size < len(session.rom.data):
        raise EditError('Invalid project ROM size')
    session.rom_size = rom_size
    for section in appended_sections:
        base = session.rom.count(section)
        for offset, raw in enumerate(session.section_appends(section)):
            session._validate_section_entry(SECTION_SPECS[section], base + offset, raw)
    section_edits = document.get('section_edits', [])
    if not isinstance(section_edits, list) or len(section_edits) > 100000:
        raise EditError('Invalid section edit list')
    section_keys: set[AssetKey] = set()
    for row in section_edits:
        if not isinstance(row, dict):
            raise EditError('Invalid section edit record')
        section = AssetType(_integer(row.get('section'), 0, 49))
        if not _generic(section):
            raise EditError(f'Editing {section.name} is not enabled')
        spec = SECTION_SPECS[section]
        last = session.stored_count(section) - 1
        key = section, _integer(row.get('index'), 0, last)
        if key in section_keys:
            raise EditError('Duplicate section edit')
        section_keys.add(key)
        if row.get('base_sha1') != hashlib.sha1(session.original_asset(*key), usedforsecurity=False).hexdigest():
            raise EditError('Section edit does not match its base entry')
        installer.install(key, _hex_entry(row.get('data'), 'section entry'))
    _load_merges(session, document.get('track_merges', []))
    validate_capacity(session, tuple(states))  # Now that merged props are known; they are not loaded as objects.
    research = document.get("research", {})
    if not isinstance(research, dict) or (document["version"] < 3 and research):
        raise EditError("Invalid project note metadata")
    notes = research.get("notes", [])
    if not isinstance(notes, list) or len(notes) > 100000:
        raise EditError("Invalid project note list")
    session.set_experiment_name(research.get("experiment", ""))
    note_keys: set[tuple[int, int, str]] = set()
    for note in notes:
        if not isinstance(note, dict):
            raise EditError("Invalid project note")
        key = (_integer(note.get("map_id"), 0, 137), _integer(note.get("entry_index"), 0, MAX_IDENTITY-1 if document['version'] >= 7 else 9425))
        field = note.get("field")
        if not isinstance(field, str) or (*key, field) in note_keys:
            raise EditError("Invalid or duplicate note parameter")
        note_keys.add((*key, field))
        session.object(key)
        if note.get("base_entry_sha1") != hashlib.sha1(session._note_base(key), usedforsecurity=False).hexdigest():
            raise EditError("Project note does not match its original entry")
        session.set_note(key, field, note.get("text"), note.get("result"))
