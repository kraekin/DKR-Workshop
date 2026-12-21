"""Shared ROM section rebuilding and generic data-section writers, without Qt/GL.

Every writer that changes the size of an indexed asset goes through
``rebuild_indexed``. It keeps unchanged entries byte for byte, preserves the
index-table terminator and tail bytes and the data-section tail, and re-parses
the result with ``AssetTable.parse`` so a bad layout is refused here instead of
in the game.

Data sections the editor learns to write (MISC tables, particles, text and so
on) register a ``SectionSpec`` in ``SECTION_SPECS``. The session stores their
edits beside the other asset overlays, so undo, projects and the export report
work the same way for every section. References: src/asset_loading.c
(asset_table_load, asset_load) and the per-section consumers named in each spec.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import struct
from typing import TYPE_CHECKING

from src.core.rom import INDEX_TABLES, TABLE_UNITS, AssetError, AssetTable, AssetType

if TYPE_CHECKING:
    from src.core.editing import EditSession

# Sizes the game can be given. A larger cartridge only adds 0xFF padding after
# the last asset section; the boot code, checksummed region (0x1000-0x101000)
# and asset table stay where they are, and the game finds every section through
# the table (asset_loading.c), so no code needs to know the ROM size.
MEBIBYTE = 1024 * 1024
ROM_SIZES: tuple[int, ...] = (12 * MEBIBYTE, 16 * MEBIBYTE, 32 * MEBIBYTE)


def rebuild_indexed(table_raw: bytes, data_raw: bytes, updates: Mapping[int, bytes],
                    appends: Sequence[bytes] = (), *, unit: int = 1, align_data: int = 1) -> tuple[bytes, bytes]:
    """Rebuild one index table and its data section.

    ``updates`` replaces stored entries by index; ``appends`` adds entries after
    the last one. Offsets are written in ``unit`` bytes (4 for MISC). When
    nothing changes, the original bytes come back unchanged. When the data does
    change and ``align_data`` is above 1, the section is zero-padded to that
    alignment. Appending entries grows the table by one word each, keeps the
    old terminator and tail after the new offsets, and pads the table to 16.
    """
    if unit < 1 or len(data_raw) % unit:
        raise AssetError("Data section does not fit its offset unit")
    table = AssetTable.parse(table_raw, len(data_raw) // unit)
    if any(type(i) is not int or not 0 <= i < len(table) for i in updates):
        raise AssetError("Replacement entry is outside the index table")
    chunks: list[bytes] = []
    offsets = [0]
    for index in range(len(table) + len(appends)):
        if index < len(table):
            span = table.span(index)
            chunk = updates.get(index, data_raw[span.start * unit:span.end * unit])
        else:
            chunk = appends[index - len(table)]
        if len(chunk) % unit:
            raise AssetError(f"Entry {index} is not a whole number of {unit}-byte units")
        chunks.append(chunk)
        offsets.append(offsets[-1] + len(chunk) // unit)
    chunks.append(data_raw[table.offsets[-1] * unit:])
    data = b"".join(chunks)
    if data != data_raw and align_data > 1:
        data += bytes(-len(data) % align_data)
    if appends:
        tail = table_raw[4 * len(table.offsets):]
        packed = struct.pack(f">{len(offsets)}I", *offsets) + tail
        new_table = packed + bytes(-len(packed) % 16)
    else:
        lookup = bytearray(table_raw)
        struct.pack_into(f">{len(offsets)}I", lookup, 0, *offsets)
        new_table = bytes(lookup)
    AssetTable.parse(new_table, len(data) // unit)
    return new_table, data


def replace_indexed(table_raw: bytes, data_raw: bytes, chunks: Sequence[bytes], *,
                    align_data: int = 1) -> tuple[bytes, bytes]:
    """Rebuild an index table and data section from a whole new entry list.

    Unlike ``rebuild_indexed`` entries can be inserted, removed or reordered.
    The table keeps its terminator and tail after the new offsets and is padded
    to 16; the data keeps its tail after the last entry. Unchanged input comes
    back unchanged.
    """
    table = AssetTable.parse(table_raw, len(data_raw))
    offsets = [0]
    for chunk in chunks:
        offsets.append(offsets[-1] + len(chunk))
    data = b"".join(chunks) + data_raw[table.offsets[-1]:]
    if tuple(offsets) == table.offsets and data == data_raw:
        return table_raw, data_raw
    if align_data > 1:
        data += bytes(-len(data) % align_data)
    packed = struct.pack(f">{len(offsets)}I", *offsets) + table_raw[4 * len(table.offsets):]
    new_table = packed + bytes(-len(packed) % 16)
    AssetTable.parse(new_table, len(data))
    return new_table, data


Validator = Callable[["EditSession", int, bytes, bytes], None]
Describer = Callable[[int, bytes, bytes], tuple[str, ...]]
MAX_LISTED_BYTES = 48


def byte_changes(original: bytes, raw: bytes) -> tuple[str, ...]:
    """Default export-report lines: changed bytes, then any size change."""
    changes = [f"byte 0x{i:X}: 0x{a:02X} → 0x{b:02X}" for i, (a, b) in enumerate(zip(original, raw)) if a != b]
    lines = changes[:MAX_LISTED_BYTES]
    if len(changes) > MAX_LISTED_BYTES:
        lines.append(f"… and {len(changes) - MAX_LISTED_BYTES:,} more changed bytes")
    if len(raw) != len(original):
        lines.append(f"Size: {len(original):,} → {len(raw):,} B")
    return tuple(lines)


def _no_check(session: "EditSession", index: int, original: bytes, raw: bytes) -> None:
    return None


@dataclass(frozen=True)
class SectionSpec:
    """How one data section is edited and written back.

    kind:
      ``fixed``   indexed entries that must keep their size; written in place.
      ``indexed`` indexed entries that may change size or be appended; the
                  section and its table are rebuilt with ``rebuild_indexed``.
      ``record``  a section without an index table, edited as one entry
                  (index 0) that keeps its size, such as the raw ID lists.
      ``blocks``  a section with its own table format (menu and game text):
                  ``split(table, data)`` cuts the stored entries out and
                  ``join(table, data, updates)`` rebuilds both sections.
                  Entries may change size; none can be added.
    ``validate`` raises ValueError for bytes the game cannot use. It receives
    the session, the entry index, the original entry and the candidate.
    ``validate_append`` does the same for a new entry (original is empty).
    """
    section: AssetType
    kind: str
    label: str
    source: str
    validate: Validator = _no_check
    validate_append: Validator | None = None
    max_appends: int = 0
    align_data: int = 16
    notes: tuple[str, ...] = field(default=())
    describe: Describer | None = None
    table: AssetType | None = None
    split: Callable[[bytes, bytes], tuple[bytes, ...]] | None = None
    join: Callable[[bytes, bytes, Mapping[int, bytes]], tuple[bytes, bytes]] | None = None

    def changes(self, index: int, original: bytes, raw: bytes) -> tuple[str, ...]:
        return self.describe(index, original, raw) if self.describe is not None else byte_changes(original, raw)

    def __post_init__(self) -> None:
        if self.kind not in ("fixed", "indexed", "record", "blocks"):
            raise ValueError(f"Unknown section writer kind {self.kind!r}")
        if self.kind == "blocks":
            if self.table is None or self.split is None or self.join is None or self.max_appends:
                raise ValueError("Block sections need a table, split and join, and cannot grow")
            return
        if self.kind != "record" and self.section not in INDEX_TABLES:
            raise ValueError(f"{self.section.name} has no plain index table")
        if self.kind == "record" and self.section in INDEX_TABLES:
            raise ValueError(f"{self.section.name} has an index table; use fixed or indexed")
        if self.max_appends and (self.kind != "indexed" or self.validate_append is None):
            raise ValueError("Only indexed sections with an append validator can grow")

    @property
    def unit(self) -> int:
        return TABLE_UNITS.get(self.section, 1)


# Filled by the modules that implement each section's format (Phases 5-15).
SECTION_SPECS: dict[AssetType, SectionSpec] = {}


def register(spec: SectionSpec) -> SectionSpec:
    if spec.section in SECTION_SPECS and SECTION_SPECS[spec.section] != spec:
        raise ValueError(f"{spec.section.name} already has a writer")
    SECTION_SPECS[spec.section] = spec
    return spec


def unregister(section: AssetType) -> None:
    """Remove a writer (tests register temporary ones)."""
    SECTION_SPECS.pop(section, None)


def record_entries(section: AssetType, rom_section: bytes) -> int:
    """Entry count of a section without an index table: one whole-section record."""
    if section in INDEX_TABLES:
        raise AssetError(f"{section.name} uses an index table")
    return 1


def required_rom_size(asset_end: int, base_size: int) -> int | None:
    """Smallest supported size that holds the assets, or None past 32 MiB."""
    for size in ROM_SIZES:
        if size >= base_size and asset_end <= size:
            return size
    return None
