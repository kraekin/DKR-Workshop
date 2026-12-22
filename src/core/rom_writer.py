"""ROM assembly, checksums, asset compression and safe file writes. No Qt/OpenGL.

Compression: DKRCompression.cpp. Checksums: local tools/n64crc.c:92-163.
"""
from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import struct
import tempfile
import zlib

from src.core.compression import CompressionError, audit_inplace_rare
from src.core.edit_common import EditError
from src.core.export_report import ExportReport
from src.core.rom import LUT_END, LUT_START, RomImage, parse_asset_lut


def compress_asset(raw: bytes) -> bytes:
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = struct.pack("<IB", len(raw), 9) + compressor.compress(raw) + compressor.flush()
    if len(packed) % 16 == 0:
        # The game's inflater can read a byte past the end, which the padding normally covers.
        try:
            audit_inplace_rare(packed, workspace=len(raw) + len(packed) + 0x100, slack=len(packed) + 0x100)
        except CompressionError:
            packed += bytes(16)
    return packed + bytes((-len(packed)) % 16)


def compress_object_map(raw: bytes) -> bytes:
    return compress_asset(raw)


def n64_checksums(data: bytes | bytearray) -> tuple[int, int]:
    """Unsigned32 port of local n64crc.c; detect CIC from the preserved bootcode."""
    if len(data) < 0x101000:
        raise EditError("ROM is too short for N64 checksum verification")
    cic = {0x6170A4A1: 6101, 0x90BB6CB5: 6102, 0x0B050EE0: 6103,
           0x98BC2C86: 6105, 0xACC8580A: 6106}.get(zlib.crc32(data[0x40:0x1000]))
    seeds = {6101: 0xF8CA4DDC, 6102: 0xF8CA4DDC, 6103: 0xA3886759,
             6105: 0xDF26F436, 6106: 0x1FEA617A}
    if cic not in seeds:
        raise EditError("Unrecognized N64 bootcode/CIC")
    mask = 0xFFFFFFFF
    t1 = t2 = t3 = t4 = t5 = t6 = seeds[cic]
    for index, (word,) in enumerate(struct.iter_unpack(">I", data[0x1000:0x101000])):
        total = t6 + word
        if total > mask:
            t4 = (t4 + 1) & mask
        t6 = total & mask
        t3 ^= word
        shift = word & 31
        rotated = ((word << shift) | (word >> ((32 - shift) & 31))) & mask
        t5 = (t5 + rotated) & mask
        t2 ^= rotated if t2 > word else t6 ^ word
        extra = struct.unpack_from(">I", data, 0x750 + ((0x1000 + index * 4) & 255))[0] if cic == 6105 else t5
        t1 = (t1 + (extra ^ word)) & mask
    if cic == 6103:
        return ((t6 ^ t4) + t3) & mask, ((t5 ^ t2) + t1) & mask
    if cic == 6106:
        return ((t6 * t4) + t3) & mask, ((t5 * t2) + t1) & mask
    return t6 ^ t4 ^ t3, t5 ^ t2 ^ t1


def assemble_rom(rom: RomImage, sections: tuple[bytes, ...], report: ExportReport) -> bytes:
    """Shared bounded byte assembly; callers separately authorize asset changes.

    The result has the report's ROM size. Growing past the original size adds
    0xFF bytes after the original end, matching the original padding.
    """
    if not report.can_export:
        raise EditError('; '.join(report.errors))
    size = report.rom_bytes or len(rom.data)
    if size < len(rom.data) or size % 4:
        raise EditError("Invalid exported ROM size")
    blob = b''.join(sections)
    end = LUT_END+len(blob)
    old_end = rom.sections[-1].end
    if end > size or any(value not in (0, 255) for value in rom.data[old_end:end]):
        raise EditError("Edited assets exceed the ROM's available padding")
    if size > len(rom.data) and any(value not in (0, 255) for value in rom.data[old_end:]):
        raise EditError("The original ROM has data after its assets; it cannot be grown")
    result = bytearray(rom.data) + b'\xff' * (size - len(rom.data))
    result[LUT_END:end] = blob
    if end < old_end:
        # Shrunk assets: refill the freed tail with the ROM's own padding byte.
        fill = rom.data[old_end] if old_end < len(rom.data) else 0xFF
        result[end:old_end] = bytes([fill]) * (old_end - end)
    relative = [0]
    for section in sections:
        relative.append(relative[-1]+len(section))
    struct.pack_into('>'+str(len(relative))+'I', result, LUT_START+4, *relative)
    struct.pack_into('>2I', result, 0x10, *n64_checksums(result))
    spans = parse_asset_lut(result, LUT_START, LUT_END)
    for span, expected in zip(spans, sections):
        if result[span.start:span.end] != expected:
            raise EditError('ROM export section validation failed')
    return bytes(result)


def atomic_write(path: Path, payload: bytes, base_path: Path | None,
                  check: Callable[[Path], object] | None = None) -> Path:
    destination = path.resolve()
    if base_path is not None and destination == base_path.resolve():
        raise EditError("Choose a new file; the original ROM is read-only")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".dkr-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            # Reach the disk before the swap so a crash cannot leave a truncated file.
            stream.flush()
            os.fsync(stream.fileno())
        if check is not None:
            check(temporary)  # Raises to keep the file that is already there.
        temporary.replace(destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination
