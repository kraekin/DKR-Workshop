"""Undoing and redoing each kind of recorded change, and what to select afterwards. No Qt/OpenGL.

A new kind of change needs one entry in CHANGE_TYPES (and its data in EditSession._signature).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.core.edit_changes import (AnimatedModelChange, AssetChange, AssetGroupChange, AudioChange, ClipLayoutChange,
    CompoundChange, EditChange, GroupChange, MergeChange, ModelAppendChange, ObjectTypeSourceChange, ResearchChange, SectionAppendChange,
    TrackImportChange)
from src.core.edit_common import AssetKey, EditError, ObjectKey
from src.core.object_structure import StructureChange
from src.core.rom import AssetType

if TYPE_CHECKING:
    from src.core.editing import EditSession


@dataclass(frozen=True)
class Focus:
    """What the editor selects after an undo or redo."""
    key: ObjectKey | None = None
    keys: tuple[ObjectKey, ...] = ()
    asset: AssetKey | None = None


@dataclass(frozen=True)
class ChangeType:
    install: Callable[[EditSession, Any, bool], None]  # The last argument is True to undo, False to redo.
    focus: Callable[[EditSession, Any, bool], Focus]


def _side(change: Any, undone: bool) -> Any:
    return change.before if undone else change.after


def _compound(session: EditSession, change: CompoundChange, undone: bool) -> None:
    for item in reversed(change.changes) if undone else change.changes:
        install_change(session, item, undone=undone)


def _track(session: EditSession, change: TrackImportChange, undone: bool) -> None:
    if not undone:
        for key, _ in change.removed_texture_edits:
            session._assets.pop(key, None)
    textures = change.before_textures if undone else change.after_textures
    if textures is not None:
        session._set_texture_pool(textures)
    session._install_track_import(change.index, _side(change, undone), change.before_base if undone else change.after_base)
    if undone:
        for key, raw in change.removed_texture_edits:
            session._install_asset(key, raw)


def _structure(session: EditSession, change: StructureChange, undone: bool) -> None:
    session._install_states(_side(change, undone))
    session._notes = dict(change.notes_before if undone else change.notes_after)


def _structure_focus(session: EditSession, change: StructureChange, undone: bool) -> Focus:
    selection = change.selection_before if undone else change.selection_after
    return Focus(next(iter(selection), None), selection)


def _asset_group(session: EditSession, change: AssetGroupChange, undone: bool) -> None:
    for key, raw in zip(change.keys, _side(change, undone)):
        session._install_asset(key, raw)


def _last_entry(session: EditSession, section: AssetType, entries: tuple[object, ...]) -> Focus:
    return Focus(asset=(section, session.rom.count(section) + max(len(entries), 1) - 1))


CHANGE_TYPES: dict[type, ChangeType] = {
    CompoundChange: ChangeType(_compound, lambda s, c, undone: _focus(s, c.changes[0], undone)),
    TrackImportChange: ChangeType(_track, lambda s, c, undone: Focus(asset=(AssetType.LEVEL_MODELS, c.index))),
    StructureChange: ChangeType(_structure, _structure_focus),
    GroupChange: ChangeType(
        lambda s, c, undone: s._install_maps(_side(c, undone)),
        lambda s, c, undone: Focus(c.keys[0], c.keys)),
    EditChange: ChangeType(
        lambda s, c, undone: s._install(c.key[0], _side(c, undone)),
        lambda s, c, undone: Focus(c.key, (c.key,))),
    MergeChange: ChangeType(
        lambda s, c, undone: s._install_merges(_side(c, undone)),
        lambda s, c, undone: Focus(c.keys[0], c.keys)),
    ResearchChange: ChangeType(
        lambda s, c, undone: s._install_research(c.key, c.field, _side(c, undone)),
        lambda s, c, undone: Focus(c.key)),
    AssetChange: ChangeType(
        lambda s, c, undone: s._install_asset(c.key, _side(c, undone)),
        lambda s, c, undone: Focus(asset=c.key)),
    AssetGroupChange: ChangeType(_asset_group, lambda s, c, undone: Focus(asset=c.keys[0])),
    SectionAppendChange: ChangeType(
        lambda s, c, undone: s._install_section_appends(c.section, _side(c, undone)),
        lambda s, c, undone: _last_entry(s, c.section, _side(c, undone))),
    ObjectTypeSourceChange: ChangeType(
        lambda s, c, undone: s._install_object_type_sources(_side(c, undone)),
        lambda s, c, undone: Focus()),
    ModelAppendChange: ChangeType(
        lambda s, c, undone: s._install_new_models(_side(c, undone)),
        lambda s, c, undone: _last_entry(s, AssetType.OBJECT_MODELS, _side(c, undone))),
    ClipLayoutChange: ChangeType(
        lambda s, c, undone: s._install_clip_layout(c.model, _side(c, undone)),
        lambda s, c, undone: Focus(asset=(AssetType.OBJECT_MODELS, c.model))),
    AudioChange: ChangeType(
        lambda s, c, undone: s._install_audio(_side(c, undone)),
        lambda s, c, undone: Focus(asset=(AssetType.AUDIO, 0))),
    AnimatedModelChange: ChangeType(
        lambda s, c, undone: s._install_animated_model(c, undone=undone),
        lambda s, c, undone: Focus(asset=(AssetType.OBJECT_MODELS, c.model))),
}


def _type_of(change: object) -> ChangeType:
    found = CHANGE_TYPES.get(type(change))
    if found is None:
        raise EditError(f'Unknown history entry {type(change).__name__}')
    return found


def _focus(session: EditSession, change: object, undone: bool) -> Focus:
    return _type_of(change).focus(session, change, undone)


def install_change(session: EditSession, change: object, *, undone: bool) -> None:
    """Put back the data from before a change (undone) or after it."""
    _type_of(change).install(session, change, undone)


def focus_change(session: EditSession, change: object, *, undone: bool) -> ObjectKey | None:
    """Set last_key/last_keys/last_asset_key for the step just undone or redone."""
    focus = _focus(session, change, undone)
    session.last_key, session.last_keys, session.last_asset_key = focus.key, focus.keys, focus.asset
    # A step that leads with an asset but also changed placed objects: the editor must refresh both.
    session.last_maps_changed = (isinstance(change, CompoundChange) and focus.asset is not None
                                 and any(not isinstance(item, TrackImportChange) for item in change.changes))
    return focus.key
