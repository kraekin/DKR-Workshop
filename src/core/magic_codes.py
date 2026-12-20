"""MISC entry 65: magic (cheat) codes, without Qt/GL.

The game decrypts the entry in place at boot (objects.c:759 decrypt_magic_codes)
over the whole gap to entry 66, one 32-bit word at a time: the sixteen 2-bit
pairs of the word are transposed as a 4×4 grid, then each byte swaps its odd
and even bits. Both steps undo themselves and commute, so the same function
encrypts.

Plain text (USA Rev 1): u16 count, then count × 3 u16 byte offsets from the
start of the entry (code, description, Japanese description), then the
NUL-terminated strings, zero-padded to the entry's fixed size. The slot number
is the cheat's bit in gActiveMagicCodes (CHEAT_* in menu.h), so the effect
belongs to the slot: only the code and the description shown in the menu can
change. The on-screen keyboard types A-Z only, at most 19 letters (menu.c:6271).
"""
from __future__ import annotations

from dataclasses import dataclass
import struct

ENTRY = 65
MAX_CODE = 19  # Keyboard buffer of 20 with its terminator.
MAX_DESCRIPTION = 30  # About 200 px between the description and ON/OFF columns.
# What each slot does (CHEAT_* order, src/menu.h); the strings are only names.
EFFECTS = ("Control T.T.", "Control Drumstick", "Mirrored tracks", "High-speed racing", "Big characters",
           "Small characters", "Music menu", "Start with 10 bananas", "Horn cheat", "Print coordinates (debug)",
           "Display credits", "Disable weapons", "Disable bananas", "Bananas reduce speed", "No limit to bananas",
           "All balloons red", "All balloons green", "All balloons blue", "All balloons yellow",
           "All balloons rainbow", "Maximum power-up", "Turn off zippers", "Select same player",
           "Four-wheel drive", "Two-player adventure", "Ultimate AI", "Free balloon", "EPC lock-up display (debug)",
           "ROM checksum (debug)")


def _word(value: int) -> int:
    pairs = [(value >> (30 - 2 * i)) & 3 for i in range(16)]
    swapped = 0
    for row in range(4):
        for column in range(4):
            swapped = swapped << 2 | pairs[column * 4 + row]
    return ((swapped & 0xAAAAAAAA) >> 1) | ((swapped & 0x55555555) << 1)


def crypt(raw: bytes) -> bytes:
    """Encrypt or decrypt (the same operation). Length must be whole words."""
    if len(raw) % 4:
        raise ValueError("Magic codes are stored in whole 32-bit words")
    words = struct.unpack(f">{len(raw) // 4}I", raw)
    return struct.pack(f">{len(words)}I", *(_word(w) for w in words))


@dataclass(frozen=True)
class MagicCode:
    code: bytes
    description: bytes
    japanese: bytes  # Kept as stored; the USA game never shows it.


def _string(plain: bytes, offset: int) -> bytes:
    end = plain.find(b"\0", offset)
    if not 0 <= offset < len(plain) or end < 0:
        raise ValueError("Magic code string runs past the entry")
    return plain[offset:end]


def parse(raw: bytes) -> tuple[MagicCode, ...]:
    """Decrypt and read every slot of the stored (encrypted) entry."""
    plain = crypt(raw)
    count = struct.unpack_from(">H", plain, 0)[0]
    if not 1 <= count <= 32 or 2 + 6 * count > len(plain):
        raise ValueError("Invalid magic code count")
    offsets = struct.unpack_from(f">{3 * count}H", plain, 2)
    return tuple(MagicCode(*(_string(plain, offsets[3 * i + k]) for k in range(3))) for i in range(count))


def build(codes: tuple[MagicCode, ...], size: int) -> bytes:
    """Encrypted entry of exactly ``size`` bytes, or ValueError when it does not fit."""
    table = 2 + 6 * len(codes)
    out = bytearray(struct.pack(">H", len(codes)) + bytes(6 * len(codes)))
    offsets: list[int] = []
    for item in codes:
        for text in (item.code, item.description, item.japanese):
            if b"\0" in text:
                raise ValueError("Magic code strings cannot contain NUL bytes")
            offsets.append(len(out))
            out += text + b"\0"
    if len(out) > size:
        raise ValueError(f"The magic codes need {len(out):,} B; the entry holds {size:,} B. Shorten some text.")
    if offsets and max(offsets) > 0xFFFF:
        raise ValueError("Magic code offsets exceed 16 bits")
    struct.pack_into(f">{len(offsets)}H", out, 2, *offsets)
    assert len(out) >= table
    return crypt(bytes(out) + bytes(size - len(out)))


def used_bytes(codes: tuple[MagicCode, ...]) -> int:
    return 2 + 6 * len(codes) + sum(len(c.code) + len(c.description) + len(c.japanese) + 3 for c in codes)


def check_code(text: str) -> None:
    if not 1 <= len(text) <= MAX_CODE or not all("A" <= c <= "Z" for c in text):
        raise ValueError(f"Codes are 1-{MAX_CODE} letters A-Z (the in-game keyboard has nothing else)")


def check_description(text: str) -> None:
    if not 1 <= len(text) <= MAX_DESCRIPTION or not all(32 <= ord(c) < 127 for c in text):
        raise ValueError(f"Descriptions are 1-{MAX_DESCRIPTION} plain ASCII characters")


def problems(original: bytes, raw: bytes) -> tuple[str, ...]:
    """Why the game cannot use ``raw`` as entry 65. Unchanged original strings are always allowed."""
    try:
        before, after = parse(original), parse(raw)
    except (ValueError, struct.error) as error:
        return (str(error),)
    if len(after) != len(before):
        return ("The number of magic codes is fixed: each slot's effect is in the game code",)
    if build(after, len(raw)) != raw:
        return ("The entry must be laid out as the editor writes it (table, then strings, then zero padding)",)
    found: list[str] = []
    for slot, (old, new) in enumerate(zip(before, after)):
        name = EFFECTS[slot] if slot < len(EFFECTS) else f"slot {slot}"
        try:
            if new.code != old.code:
                check_code(new.code.decode("ascii"))
            if new.description != old.description:
                check_description(new.description.decode("ascii"))
        except (ValueError, UnicodeDecodeError) as error:
            found.append(f"{name}: {error}")
        if new.japanese != old.japanese:
            found.append(f"{name}: the Japanese description is not editable")
    codes = [c.code for c in after]
    for slot, code in enumerate(codes):
        first = codes.index(code)
        if first != slot and (code != before[slot].code or code != before[first].code):
            found.append(f"{EFFECTS[slot] if slot < len(EFFECTS) else slot}: the code {code.decode('ascii', 'replace')} "
                         f"is also used by slot {first}; only the first match can be entered")
    return tuple(found)


def with_text(raw: bytes, slot: int, *, code: str | None = None, description: str | None = None) -> bytes:
    """Entry with one slot's code and/or description replaced (checked)."""
    codes = list(parse(raw))
    if not 0 <= slot < len(codes):
        raise ValueError(f"Magic code slot {slot} does not exist")
    item = codes[slot]
    if code is not None:
        code = code.strip().upper()
        check_code(code)
        item = MagicCode(code.encode("ascii"), item.description, item.japanese)
    if description is not None:
        description = description.strip()
        check_description(description)
        item = MagicCode(item.code, description.encode("ascii"), item.japanese)
    codes[slot] = item
    return build(tuple(codes), len(raw))
