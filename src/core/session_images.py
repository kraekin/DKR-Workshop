"""Texture, sprite and image-list edits of an editing session. No Qt/OpenGL.

Part of EditSession (editing.py), which holds the data these methods use.
"""
from __future__ import annotations

import struct

from src.core.edit_changes import AssetGroupChange, CompoundChange, SectionAppendChange
from src.core.edit_common import IMAGE_APPEND_SECTIONS, AssetKey, EditError, checked_integer as _integer
from src.core.edit_history import install_change
from src.core.rom import AssetType
from src.core.image_assets import (TEXTURE_SECTIONS, IMAGE_SECTIONS, texture_from_raw, replace_frame,
    validate_texture_edit, edit_anchor, edit_timing, sprite_canvas, split_sprite_png)
from src.core.global_objects import TEXTURE_FIELDS, field_for
from src.core.image_usage import ImageUses, build_image_uses
from src.core import texture_editing
from src.core.textures import Texture, Pixels, SpriteAsset


class ImageEdits:
    """Texture, sprite and image-list edits of an editing session."""

    @property
    def image_uses(self) -> ImageUses:
        if self._image_uses is None:
            self._image_uses = build_image_uses(self.asset_source, self.database, dependencies=self.definition_uses)
        return self._image_uses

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

    def _validate_texture(self, key: AssetKey, raw: bytes) -> None:
        """Pixel/timing edits keep the stored layout; rebuilds must be canonical and loadable."""
        palettes = self.rom.section(AssetType.EMPTY_14)
        original = self.original_asset(*key)
        users = self.texture_model_users(*key)
        size_users = users and self.texture_model_users(*key, size=(raw[0], raw[1])) if len(raw) > 1 else users
        if size_users and self.current_asset(*key)[:2] != raw[:2] and raw[:2] == original[:2]:
            raise EditError(f"{texture_editing.named_users(size_users)} uses this texture at its changed size; "
                            "give that slot another texture first")
        try:
            validate_texture_edit(original, raw, palettes)
            return
        except ValueError:
            pass
        try:
            texture_editing.validate_rebuilt(raw, original=original, palettes=palettes,
                                             model_users=users, size_users=size_users)
        except ValueError as error:
            raise EditError(f"{key[0].name.replace('_', ' ').title()} {key[1]}: {error}") from error

    def texture_model_users(self, section: AssetType, index: int, *, size: tuple[int, int] | None = None) -> tuple[str, ...]:
        """Track geometry and object models that use a 3D texture (their UVs are in texels).
        With `size`, without the track slots that already hold that size."""
        if section != AssetType.TEXTURES_3D:
            return ()
        users = tuple(sorted(use for use in self.image_uses.direct.get((section, index), ())
                             if use.startswith(("Geometry ", "Object model "))))
        if size is None:
            return users

        def fits(use: str) -> bool:
            if not use.startswith("Geometry "):
                return False
            track, slot = (int(part) for part in use.removeprefix("Geometry ").split(", slot "))
            info = self.track_model(track).textures[slot]
            return (info.width, info.height) == size
        return tuple(use for use in users if not fits(use))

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
                install_change(self, change, undone=True)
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

    def _artwork_users(self, section: AssetType, index: int) -> list[str]:
        """Particles, object headers and fonts that show a texture or sprite; image_uses covers the rest."""
        from src.core import fonts, id_lists
        from src.core.particles import KIND_SPRITE
        users: list[str] = []
        for number in range(self.section_count(AssetType.PARTICLES)):
            raw = self.current_asset(AssetType.PARTICLES, number)
            value = struct.unpack_from('>H', raw, 4)[0]
            if raw[0] == KIND_SPRITE:
                key = AssetType.SPRITES, value
            else:
                key = (AssetType.TEXTURES_3D if value & 0x8000 else AssetType.TEXTURES_2D), value & 0x7FFF
            if raw[0] and (raw[0] == KIND_SPRITE or value != 0xFFFF) and key == (section, index):
                users.append(f'Particle {number}')
        if section == AssetType.SPRITES:
            raw = self.current_asset(AssetType.DUMMY_PARTICLE_IDS, 0)
            if any(id_lists.DUMMY.thumbnail(raw, slot) == ('sprite', index) for slot in range(id_lists.DUMMY.count)):
                users.append(id_lists.DUMMY.title)
        else:
            value = index | 0x8000 if section == AssetType.TEXTURES_3D else index
            for definition in self.database.definitions:
                for key in TEXTURE_FIELDS:
                    if (field := field_for(definition.raw_data, key)) is not None and field.read(definition.raw_data) == value:
                        users.append(f'{definition.name} ({field.label.lower()})')
            if section == AssetType.TEXTURES_2D:
                users += [font.name for font in fonts.parse_fonts(self.current_asset(AssetType.FONTS, 0)) if index in font.textures]
        return users

    def remove_last_image(self, section: AssetType) -> bool:
        """Remove the newest added 2D texture or sprite (earlier IDs never move)."""
        entries = self.section_appends(section)
        if not entries:
            raise EditError("Nothing has been added here")
        index = self.rom.count(section) + len(entries) - 1
        listed = next((name for name, key, _ in self._image_list_slots() if key == (section, index)), None)
        if listed is not None:
            raise EditError(f"{listed} uses it; point that slot at another asset first")
        users = sorted(self.image_uses.direct.get((section, index), ())) or self._artwork_users(section, index)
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
