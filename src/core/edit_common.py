"""Names shared by the editing modules: keys, the edit error and which sections can change. No Qt/OpenGL."""
from __future__ import annotations

from src.core.image_assets import IMAGE_SECTIONS
from src.core.model_editing import MODEL_ASSETS
from src.core.objects import ObjectMap
from src.core.rom import AssetType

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


def checked_integer(value: object, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise EditError(f"Value must be an integer in {minimum}..{maximum}")
    return value


def raw_map(model: ObjectMap) -> bytes:
    return model.header + b"".join(obj.raw_data or b"" for obj in model.objects) + model.padding
