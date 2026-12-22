"""New object models, animation clips and shared model edits of an editing session. No Qt/OpenGL.

Part of EditSession (editing.py), which holds the data these methods use.
"""
from __future__ import annotations

import struct
from src.core.edit_changes import (AnimatedModelChange, AssetChange, ClipLayoutChange, ClipRef, CompoundChange,
    ModelAppendChange)
from src.core.edit_common import EditError, checked_integer as _integer
from src.core.rom_writer import compress_asset
from src.core.object_models import AnimationClip, ObjectModel
from src.core import animation_clips
from src.core.rom import AssetType
from src.core import object_types
from src.core.model_editing import ModelPlan, plan_models


class ModelEdits:
    """New object models, animation clips and shared model edits of an editing session."""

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
        slot = self._list_slot(('model', index))
        if slot:
            raise EditError(f'{slot} uses model {index}; point that slot at another model first')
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

    def _list_slot(self, art: tuple[str, int]) -> str:
        """A HUD or menu slot that shows a model or level object, or ''."""
        from src.core import id_lists
        for schema in (id_lists.HUD, id_lists.MENU):
            raw = self.current_asset(schema.section, 0)
            for record in range(schema.count):
                if schema.thumbnail(raw, record) == art:
                    return f'{schema.title}: {schema.label(record, raw)}'
        return ''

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
        # A copy starts with its source's clips, so an empty list is a change there.
        plain = not self._original_clips(model) and layout == tuple(self.stock_clip_ids(model))
        if layout is None or plain:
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

    def original_object_model(self, index: int) -> ObjectModel:
        if index not in self._original_object_models:
            self._original_object_models[index] = ObjectModel.from_bytes(
                self.original_asset(AssetType.OBJECT_MODELS, index), index)
        return self._original_object_models[index]

    def apply_models(self, plan: ModelPlan) -> bool:
        self._require_idle()
        if self._signature() != plan.signature or any(self.current_asset(*k) != raw for k, raw in plan.before):
            raise EditError('Object-art preview is stale; preview again')
        verified = plan_models(self, dict(plan.after))
        return self._replace_assets(dict(verified.after), 'Edit object models and animation')
