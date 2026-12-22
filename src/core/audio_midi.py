"""Standard MIDI files to the game's compact songs (cseq.c). No Qt/OpenGL.

Every MIDI channel becomes one track. In the game, choosing an instrument also resets the channel's volume, pan
and bend, notes carry their length, and only a few controllers do anything, so the events are rewritten to suit.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import struct

from src.core.audio_bank import AudioError, Bank, Instrument
from src.core.audio_sequence import HEADER, TRACKS

MAX_FILE = 16 * 1024 * 1024
MAX_EVENTS = 200_000
MAX_SONG = 0xFFFF  # Bytes. Stock songs are up to 13,031.
NATIVE_TEXT = b"DKR Workshop instruments"  # Written by to_midi: programs are the game's own.
LEVEL_VOICES = 18  # Voice limit of nearly every stock level.
DRUM_CHANNEL = 9
DRUM_KIT = 116
VOLUME, PAN, EXPRESSION, SUSTAIN, REVERB = 7, 10, 11, 64, 91
# Only the game's own songs use these: fade, priority, reverb threshold and channel off/on.
NATIVE_CONTROLS = (8, 16, 95, 106, 108)

# Likely matches for the 16 General MIDI families, chosen by measuring the samples (length, loops, brightness).
FAMILIES = (6, 11, 15, 23, 52, 76, 7, 9, 17, 80, 114, 7, 7, 95, 10, 7)
# The kit already follows the General MIDI drum notes; these are the ones it lacks.
DRUM_NOTES = {35: 36, 37: 30, 40: 39, 55: 53, 56: 54, 57: 53, 58: 54, 59: 51}


@dataclass(frozen=True)
class Raw:
    """One channel event: status without the channel, and its two values (a note's length in `length`)."""
    tick: int
    order: int
    status: int
    a: int
    b: int = 0
    length: int = 0


@dataclass(frozen=True)
class Part:
    """The notes one channel plays with one program."""
    channel: int
    program: int
    notes: int
    low: int
    high: int
    name: str
    keys: tuple[int, ...]


@dataclass(frozen=True)
class MidiFile:
    division: int
    channels: dict[int, tuple[Raw, ...]] = field(repr=False)
    tempos: tuple[tuple[int, int], ...]  # (tick, microseconds per beat).
    end: int
    bar: int  # Ticks in the first bar.
    markers: tuple[int, int] | None  # The file's own loop.
    parts: tuple[Part, ...]
    title: str
    native: bool  # Exported by this editor: programs are the game's instruments.


@dataclass(frozen=True)
class PartChoice:
    instrument: int  # -1 leaves the part out.
    transpose: int = 0
    volume: int = 100  # Percent.
    keys: Mapping[int, int] = field(default_factory=dict)  # Drum notes played as another key.


@dataclass(frozen=True)
class Converted:
    song: bytes = field(repr=False)
    tempo: int  # For the song settings table; the song's own tempo events are exact.
    notes: int
    dropped: int  # Notes on keys without a sound.
    voices: int  # The most notes sounding at once.
    high: int = 0  # Notes more than an octave above their sample: the sound hardware cannot play them in tune.


def _variable(data: bytes, at: int, end: int) -> tuple[int, int]:
    value = 0
    for _ in range(4):
        if at >= end:
            break
        value = value << 7 | data[at] & 0x7F
        at += 1
        if not data[at - 1] & 0x80:
            return value, at
    raise AudioError("The MIDI file is damaged")


def read_midi(data: bytes) -> MidiFile:
    if len(data) > MAX_FILE:
        raise AudioError("The MIDI file is larger than 16 MB")
    if data[:4] == b"RIFF" and data[8:12] == b"RMID" and data[12:16] == b"data":
        data = data[20:]
    if len(data) < 14 or data[:4] != b"MThd":
        raise AudioError("Not a MIDI file")
    size, kind, count, division = struct.unpack_from(">I3H", data, 4)
    if kind == 2:
        raise AudioError("MIDI files of type 2 hold separate patterns, not a song. Save it as type 0 or 1.")
    if kind > 2 or size < 6:
        raise AudioError("Unsupported MIDI file type")
    if not 0 < division < 0x8000:
        raise AudioError("This MIDI file counts video frames instead of beats, which the game cannot")
    at, found = 8 + size, 0
    events: dict[int, list[Raw]] = {}
    names: dict[int, str] = {}
    tempos: list[tuple[int, int]] = []
    loop: dict[str, int] = {}
    end = order = 0
    bar, title, native = division * 4, "", False
    while at + 8 <= len(data) and found < count:
        tag, length = data[at:at + 4], struct.unpack_from(">I", data, at + 4)[0]
        at, stop = at + 8, min(at + 8 + length, len(data))
        if tag != b"MTrk":
            at = stop
            continue
        found += 1
        tick = status = running = 0
        name = ""
        while at < stop:
            delta, at = _variable(data, at, stop)
            tick += delta
            order += 1
            if order > MAX_EVENTS:
                raise AudioError(f"The MIDI file has more than {MAX_EVENTS:,} events")
            if at >= stop:
                raise AudioError("The MIDI file is damaged")
            if data[at] & 0x80:
                status = data[at]
                at += 1
                if status < 0xF0:
                    running = status
            if status in (0xF0, 0xF7, 0xFF):
                meta = -1
                if status == 0xFF:
                    if at >= stop:
                        raise AudioError("The MIDI file is damaged")
                    meta = data[at]
                    at += 1
                length, at = _variable(data, at, stop)
                body = data[at:at + length]
                if at + length > stop:
                    raise AudioError("The MIDI file is damaged")
                at += length
                if status != 0xFF:
                    running = 0
                status = running  # Meta events should end running status too, but some programs go on with it.
                if meta == 0x51 and len(body) == 3 and any(body):
                    tempos.append((tick, int.from_bytes(body, "big")))
                elif meta == 0x58 and len(body) >= 2 and tick == 0 and body[0] and body[1] <= 6:
                    bar = max(division * 4 * body[0] >> body[1], 1)
                elif meta == 3:
                    name = body.decode("utf-8", "replace").strip()
                    title = title or name
                elif meta in (1, 6, 7):
                    native |= body == NATIVE_TEXT
                    word = body.decode("ascii", "replace").strip().casefold().replace(" ", "").replace("_", "")
                    if word in ("loopstart", "loopend", "[", "]"):
                        loop.setdefault({"[": "loopstart", "]": "loopend"}.get(word, word), tick)
                elif meta == 0x2F:
                    end = max(end, tick)
                    break
                continue
            if status < 0x80:
                raise AudioError("The MIDI file is damaged")
            channel, high = status & 15, status & 0xF0
            width = 1 if high in (0xC0, 0xD0) else 2
            values = data[at:at + width]
            if at + width > stop or any(value & 0x80 for value in values):
                raise AudioError("The MIDI file is damaged")
            at += width
            end = max(end, tick)
            if high == 0xB0 and values[0] == 111:  # RPG Maker's loop start.
                loop.setdefault("loopstart", tick)
            if high in (0x80, 0x90, 0xB0, 0xC0, 0xE0):
                events.setdefault(channel, []).append(Raw(tick, order, high, values[0], values[1] if width == 2 else 0))
                if name:
                    names.setdefault(channel, name)
        at = stop
    channels = {channel: _notes(items, end) for channel, items in sorted(events.items())}
    parts = tuple(part for channel, items in channels.items() for part in _parts(channel, items, names.get(channel, "")))
    if not parts:
        raise AudioError("The MIDI file has no notes")
    start, stop = loop.get("loopstart"), loop.get("loopend", end)
    # Format 1 files keep tempos in the first track; ones on the same tick replace each other.
    return MidiFile(division, channels, tuple(sorted(dict(tempos).items())), end, bar,
                    (start, stop) if start is not None and stop - start >= division else None, parts, title, native)


def _notes(items: list[Raw], end: int) -> tuple[Raw, ...]:
    """Pairs note starts and ends."""
    out: list[Raw] = []
    open_notes: dict[int, list[Raw]] = {}

    def close(note: Raw, tick: int) -> None:
        out.append(Raw(note.tick, note.order, 0x90, note.a, note.b, max(tick - note.tick, 1)))
    for item in sorted(items, key=lambda item: (item.tick, item.order)):
        if item.status == 0x90 and item.b:
            open_notes.setdefault(item.a, []).append(item)
        elif item.status in (0x80, 0x90):
            if open_notes.get(item.a):
                close(open_notes[item.a].pop(0), item.tick)
        elif item.status == 0xB0 and item.a in (120, 123):
            for held in open_notes.values():
                while held:
                    close(held.pop(), item.tick)
        else:
            out.append(item)
    for held in open_notes.values():
        for note in held:
            close(note, end)
    return tuple(sorted(out, key=lambda item: (item.tick, item.order)))


def _parts(channel: int, items: tuple[Raw, ...], name: str) -> list[Part]:
    program = 0
    keys: dict[int, list[int]] = {}
    for item in items:
        if item.status == 0xC0:
            program = item.a
        elif item.status == 0x90:
            keys.setdefault(program, []).append(item.a)
    return [Part(channel, program, len(used), min(used), max(used), name, tuple(sorted(set(used))))
            for program, used in keys.items()]


def usable(instrument: Instrument | None) -> bool:
    return instrument is not None and any(instrument.sound_for(key, 100) for key in range(12, 116))


def suggest(part: Part, bank: Bank, native: bool = False) -> PartChoice:
    """A first guess, to be checked by ear."""
    if native:
        return PartChoice(part.program if part.program < len(bank.instruments) else 0)
    if part.channel == DRUM_CHANNEL and DRUM_KIT < len(bank.instruments):
        kit = bank.instruments[DRUM_KIT]
        if kit is not None:
            return PartChoice(DRUM_KIT, keys={key: DRUM_NOTES[key] for key in part.keys
                                              if kit.sound_for(key, 100) is None and key in DRUM_NOTES})
    choice = 28 if part.program == 45 else FAMILIES[part.program // 8]
    if choice < len(bank.instruments) and usable(bank.instruments[choice]):
        return PartChoice(choice)
    return PartChoice(next((i for i, instrument in enumerate(bank.instruments) if usable(instrument)), -1))


def _number(value: int) -> bytes:
    out = [value & 0x7F]
    while value := value >> 7:
        out.append(value & 0x7F | 0x80)
    return bytes(reversed(out))


class _Writer:
    """Song bytes. 0xFE in the data is doubled; repeats of earlier bytes become 0xFE references."""
    LONGEST, FARTHEST = 255, 0xFDFF

    def __init__(self, shortest: int) -> None:
        self.shortest = shortest  # Short references break up text that later ones could copy.
        self.out = bytearray(HEADER)
        self.seen: dict[bytes, list[int]] = {}
        self.indexed = HEADER

    def raw(self, data: bytes) -> None:
        self.out += data
        self.indexed = len(self.out)  # Never copied from.

    def add(self, data: bytes) -> None:
        at = 0
        while at < len(data):
            best = source = 0
            here = len(self.out)
            for start in reversed(self.seen.get(data[at:at + self.shortest], ())):
                if here - start > self.FARTHEST:
                    break
                length = self.shortest
                limit = min(self.LONGEST, len(data) - at, here - start)
                if length > limit:
                    continue
                while length < limit and self.out[start + length] == data[at + length] != 0xFE:
                    length += 1
                if length > best:
                    best, source = length, start
            if best:
                self.raw(bytes((0xFE,)) + struct.pack(">HB", here - source, best))
                at += best
                continue
            self.out += b"\xfe\xfe" if data[at] == 0xFE else data[at:at + 1]
            at += 1
            while self.indexed + self.shortest <= len(self.out):
                key = bytes(self.out[self.indexed:self.indexed + self.shortest])
                if 0xFE not in key:
                    places = self.seen.setdefault(key, [])
                    places.append(self.indexed)
                    del places[:-48]
                self.indexed += 1


BEFORE_LOOP = -4  # The order of events at the loop's first tick that do not repeat.


def _tempo(value: int) -> bytes:
    return b"\xff\x51" + min(max(value, 1), 0xFFFFFF).to_bytes(3, "big")


def _clip(value: float, low: int = 0, high: int = 127) -> int:
    return min(max(round(value), low), high)


def _channel(items: tuple[Raw, ...], channel: int, choices: Mapping[tuple[int, int], PartChoice], bank: Bank, native: bool,
             loop: tuple[int, int] | None, counts: dict[str, int], spans: list[tuple[int, int]]) -> list[tuple[int, int, bytes]]:
    """(tick, order, data) for one channel. Order -1 marks the state repeated at the start of the loop."""
    out: list[tuple[int, int, bytes]] = []
    controls: dict[int, int] = {}
    volume, expression, pan, bend = 100, 127, 64, 8192
    span, selected = 200.0, (127, 127)  # The bend range in cents, and the parameter being set.
    program, shown = 0, -1
    looped = False
    sent = 8192  # The bend the game last got; it stays through program changes.
    repeats = [] if loop is None else [item for item in items if loop[0] <= item.tick < loop[1]]
    bends = any(item.status == 0xE0 for item in repeats)
    # Nothing but another event resets these at a repeat; 127 is the fade's normal level.
    resets = {item.a: 127 if item.a == 8 else 0 for item in repeats if item.status == 0xB0 and item.a in (8, SUSTAIN, REVERB)}

    def choice() -> PartChoice:
        return choices.get((channel, program), PartChoice(-1))

    def level() -> bytes:
        return bytes((0xB0 | channel, VOLUME, _clip(volume * expression / 127 * choice().volume / 100)))

    def bent() -> bytes:
        instrument = bank.instruments[choice().instrument] if choice().instrument >= 0 else None
        reach = instrument.bend_range if instrument is not None and instrument.bend_range > 0 else 200
        value = bend if native else _clip(8192 + (bend - 8192) * span / reach, 0, 16383)
        return bytes((0xE0 | channel, value & 127, value >> 7))

    def send_bend(tick: int, order: int) -> None:
        nonlocal sent
        sent = bend
        out.append((tick, order, bent()))

    def state(tick: int, order: int) -> None:
        out.append((tick, order, bytes((0xC0 | channel, max(choice().instrument, 0)))))
        out.append((tick, order, level()))
        out.append((tick, order, bytes((0xB0 | channel, PAN, pan))))
        if not bend == sent == 8192 or order < 0:
            send_bend(tick, order)
        for controller, value in sorted(controls.items()):
            out.append((tick, order, bytes((0xB0 | channel, controller, value))))
    kept = (*NATIVE_CONTROLS, SUSTAIN, REVERB) if native else (SUSTAIN, REVERB)
    for item in items:
        if loop is not None and item.tick >= loop[1]:
            break
        if loop is not None and not looped and item.tick >= loop[0]:
            looped = True
            for controller, value in resets.items():
                if controller in kept:
                    controls.setdefault(controller, value)
            if shown >= 0:
                state(loop[0], -1)
            else:  # The first note in the loop sets the rest.
                if bends or sent != 8192:
                    out.append((loop[0], -1, bytes((0xE0 | channel, 0, 64))))
                    sent = 8192
                for controller, value in sorted(controls.items()):
                    out.append((loop[0], -1, bytes((0xB0 | channel, controller, value))))
        tick, order = item.tick, item.order
        if item.status == 0xC0:
            program = item.a
            shown = -1 if choice().instrument != shown else shown
        elif item.status == 0xE0:
            bend = item.b << 7 | item.a
            if shown >= 0:
                send_bend(tick, order)
        elif item.status == 0xB0:
            before = level()
            if item.a == VOLUME:
                volume = item.b
            elif item.a == EXPRESSION and not native:
                expression = item.b
            elif item.a == PAN:
                pan = item.b
                if shown >= 0:
                    out.append((tick, order, bytes((0xB0 | channel, PAN, pan))))
            elif item.a == 121:
                expression, bend = 127, 8192
                if controls.get(SUSTAIN):
                    controls[SUSTAIN] = 0
                    out.append((tick, order, bytes((0xB0 | channel, SUSTAIN, 0))))
                if shown >= 0:
                    send_bend(tick, order)
            elif item.a in (100, 101):
                selected = (selected[0], item.b) if item.a == 100 else (item.b, selected[1])
            elif item.a in (98, 99):
                selected = 127, 127
            elif item.a in (6, 38) and selected == (0, 0):
                span = item.b * 100 + span % 100 if item.a == 6 else span // 100 * 100 + min(item.b, 99)
            elif item.a in kept:
                if item.a not in (106, 108):
                    controls[item.a] = item.b
                out.append((tick, order, bytes((0xB0 | channel, item.a, item.b))))
            if shown >= 0 and level() != before:
                out.append((tick, order, level()))
        elif item.status == 0x90:
            part = choice()
            if part.instrument < 0:
                continue
            instrument = bank.instruments[part.instrument]
            key = part.keys.get(item.a, item.a) + part.transpose
            sound = instrument.sound_for(key, item.b) if instrument is not None and 0 <= key <= 127 else None
            if not 0 <= key <= 127 or (sound is None and not native):
                counts["dropped"] += 1
                continue
            if shown != part.instrument:
                shown = part.instrument
                state(tick, order)
            # Like in the original songs, a note may ring on into the repeat, but never into its own next start.
            length = item.length if loop is None else min(item.length, loop[1] - loop[0])
            counts["notes"] += 1
            counts["high"] += sound is not None and (key - sound.keymap.key_base) * 100 + sound.keymap.detune > 1200
            spans.append((tick, tick + length))
            out.append((tick, order, bytes((0x90 | channel, key, item.b)) + _number(length)))
    return out


def _track(writer: _Writer, items: list[tuple[int, int, bytes]], loop: tuple[int, int] | None, end: int) -> None:
    last = status = 0
    pending = bytearray()
    target = -1

    def begin() -> int:
        nonlocal last, status, pending
        assert loop is not None
        writer.add(bytes(pending) + _number(loop[0] - last) + b"\xff\x2e\x00\xff")
        pending = bytearray()
        last, status = loop[0], 0
        return len(writer.out)
    for tick, order, data in items:
        if loop is not None and target < 0 and tick >= loop[0] and order != BEFORE_LOOP:
            target = begin()
        pending += _number(tick - last)
        pending += data[1:] if data[0] == status else data
        last, status = tick, 0 if data[0] == 0xFF else data[0]
    if loop is not None:
        if target < 0:
            target = begin()
        writer.add(bytes(pending) + _number(loop[1] - last) + b"\xff\x2d")
        # The player reads the counts and the distance directly; 255 repeats forever.
        writer.raw(b"\xff\xff" + struct.pack(">I", len(writer.out) + 6 - target))
        writer.add(b"\x00\xff\x2f")
    else:
        writer.add(bytes(pending) + _number(max(end - last, 0)) + b"\xff\x2f")


def _pack(tracks: Mapping[int, list[tuple[int, int, bytes]]], first: int, loop: tuple[int, int] | None, limit: int,
          division: int, shortest: int) -> bytes:
    writer = _Writer(shortest)
    offsets = [0] * TRACKS
    for channel, items in sorted(tracks.items()):
        offsets[channel] = len(writer.out)
        # A channel that is silent in the repeating part just ends.
        inside = loop is None or channel == first or any(
            data[0] & 0xF0 == 0x90 and tick >= loop[0] for tick, _, data in items)
        if not inside:
            assert loop is not None
            items = [item for item in items if item[0] < loop[0]]
        _track(writer, sorted(items, key=lambda item: item[:2]), loop if inside else None, limit if inside else 0)
    writer.raw(b"\0")  # The player reads one number past the last track's end.
    struct.pack_into(f">{TRACKS}II", writer.out, 0, *offsets, division)
    return bytes(writer.out)


def convert(midi: MidiFile, choices: Mapping[tuple[int, int], PartChoice], bank: Bank,
            loop: tuple[int, int] | None = None) -> Converted:
    """`choices` is by (channel, program). `loop` is in ticks and repeats forever."""
    if loop is not None and not 0 <= loop[0] <= loop[1] - midi.division:
        raise AudioError("The repeating part has to be at least one beat long")
    for choice in choices.values():
        if choice.instrument >= min(len(bank.instruments), 128) or (
                choice.instrument >= 0 and bank.instruments[choice.instrument] is None):
            raise AudioError(f"Instrument {choice.instrument} does not exist")
    counts = {"notes": 0, "dropped": 0, "high": 0}
    spans: list[tuple[int, int]] = []
    tracks = {channel: _channel(items, channel, choices, bank, midi.native, loop, counts, spans)
              for channel, items in midi.channels.items()}
    tracks = {channel: items for channel, items in tracks.items() if any(data[0] & 0xF0 == 0x90 for _, _, data in items)}
    if not tracks:
        raise AudioError("No notes are left with these instruments")
    limit = loop[1] if loop is not None else midi.end
    tempos = [(tick, value) for tick, value in midi.tempos if tick < limit]
    if not tempos or tempos[0][0]:
        tempos.insert(0, (0, 500_000))
    first = min(tracks)
    # The final lap plays 12% faster (racer.c:4486), until the next tempo event. A repeat therefore only
    # sets the tempo when it has to: when the tempo changes inside it.
    extra = [(tick, BEFORE_LOOP if loop is not None and tick <= loop[0] else -3, _tempo(value)) for tick, value in tempos]
    if loop is not None and tempos[-1][0] > loop[0]:
        extra.append((loop[0], -2, _tempo([value for tick, value in tempos if tick <= loop[0]][-1])))
    tracks[first] = tracks[first] + extra
    song = min((_pack(tracks, first, loop, limit, midi.division, shortest) for shortest in (6, 10, 16, 24, 36)), key=len)
    if len(song) > MAX_SONG:
        raise AudioError(f"The song is {len(song):,} bytes; the limit is {MAX_SONG:,}")
    sounding = most = 0
    for _, change in sorted([(start, 1) for start, _ in spans] + [(stop, -1) for _, stop in spans]):
        sounding += change
        most = max(most, sounding)
    return Converted(song, _clip(60_000_000 / tempos[0][1], 1, 255), counts["notes"], counts["dropped"], most, counts["high"])
