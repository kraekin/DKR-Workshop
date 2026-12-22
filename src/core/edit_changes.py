"""Undo records of an editing session. No Qt/OpenGL."""
from __future__ import annotations

from dataclasses import dataclass

from src.core.audio_bank import AudioData
from src.core.edit_common import AssetKey, ObjectKey
from src.core.research import FieldNote
from src.core.rom import AssetType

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
class ObjectTypeSourceChange:
    """Which stock header each new object type was copied from: (header, source) pairs."""
    before: tuple[tuple[int, int], ...]
    after: tuple[tuple[int, int], ...]
    label: str


@dataclass(frozen=True)
class ModelAppendChange:
    """New object models: each a copy of the stock static model at that position (object_types)."""
    before: tuple[int, ...]
    after: tuple[int, ...]
    label: str


@dataclass(frozen=True)
class AudioChange:
    """The game's audio before and after. Both share every part that did not change."""
    before: AudioData
    after: AudioData
    label: str
    size: int  # Bytes this step adds.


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
class MergeChange:
    """Which placed props are part of their track (session_merges)."""
    keys: tuple[ObjectKey, ...]
    before: frozenset[ObjectKey]
    after: frozenset[ObjectKey]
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


def change_size(change: object) -> int:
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
        elif isinstance(item, AudioChange):
            total += item.size
        elif isinstance(item, (tuple, list)):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif hasattr(item, '__dataclass_fields__'):
            stack.extend(getattr(item, name) for name in item.__dataclass_fields__)
    return total
