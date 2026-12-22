"""The original ROM with a session's edits on top, for loaders that read a RomImage. No Qt/OpenGL."""
from __future__ import annotations

from typing import TYPE_CHECKING

from src.core import object_types
from src.core.edit_common import IMAGE_APPEND_SECTIONS, TRANSLATION, WRITABLE_ASSETS, checked_integer, raw_map
from src.core.image_assets import TEXTURE_SECTIONS, store_uncompressed
from src.core.model_editing import MODEL_ASSETS
from src.core.rom import AssetType, RomImage
from src.core.rom_writer import compress_asset, compress_object_map
from src.core.section_writer import SECTION_SPECS

if TYPE_CHECKING:
    from src.core.editing import EditSession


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
            raw = self.session.current_asset(asset_type, checked_integer(index, 0, self.session.object_model_count - 1))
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
            raw = raw_map(self.session.current_map(index))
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
        if asset_type in (AssetType.AUDIO_TABLE, AssetType.AUDIO):
            return self.session.audio_sections()[asset_type == AssetType.AUDIO]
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
