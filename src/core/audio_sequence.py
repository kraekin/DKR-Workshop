"""Songs: libultra compact MIDI (cseq.c), read into events and exported as standard MIDI. No Qt/OpenGL.

A song has 16 tracks. Notes carry their own length, tempo events have no length byte, 0xFE copies earlier
bytes, and loops jump back inside one track. A loop count of 255 repeats forever.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import heapq
import struct

from src.core.audio_bank import AudioError, Bank, SongSettings

TRACKS = 16
HEADER = TRACKS * 4 + 4
NOTE, CONTROL, PROGRAM, BEND, TEMPO, LOOP_START, LOOP_END, TRACK_END = (
    "note", "control", "program", "bend", "tempo", "loop start", "loop end", "track end")
MAX_EVENTS = 1_000_000


@dataclass(frozen=True)
class Event:
    tick: int
    track: int
    kind: str
    channel: int = 0
    a: int = 0  # Key, controller, program, bend (-8192..8191), microseconds per beat, or loop count.
    b: int = 0  # Velocity or controller value.
    length: int = 0  # Ticks, for notes.


@dataclass(frozen=True)
class SongInfo:
    division: int  # Ticks per beat.
    end: int  # Tick where the last track ends, or where the longest endless loop turns back.
    loop_length: int  # Ticks of the longest endless loop; 0 when the song ends by itself.
    channels: tuple[int, ...]
    programs: tuple[tuple[int, tuple[int, ...]], ...]  # Instruments each channel plays notes with.
    notes: int
    tempos: tuple[tuple[int, int], ...]  # (tick, microseconds per beat).

    @property
    def loops(self) -> bool:
        return self.loop_length > 0


class _Track:
    def __init__(self, data: bytes, start: int, track: int, passes: int | None) -> None:
        self.data = bytearray(data)  # Loop counters are stored in the song itself.
        self.at, self.track, self.passes = start, track, passes
        self.copy_at = self.copy_left = 0
        self.status = 0
        self.endless: dict[int, int] = {}

    def raw(self) -> int:
        if not 0 <= self.at < len(self.data):
            raise AudioError("A song track runs past its data")
        self.at += 1
        return self.data[self.at - 1]

    def byte(self) -> int:
        if not self.copy_left:
            value = self.raw()
            if value != 0xFE:
                return value
            high = self.raw()
            if high == 0xFE:
                return 0xFE  # An escaped literal.
            back = high << 8 | self.raw()
            self.copy_left = self.raw()
            self.copy_at = self.at - 4 - back
            if self.copy_at < HEADER or not self.copy_left:
                raise AudioError("A song copies bytes from outside its data")
        if self.copy_at >= len(self.data):
            raise AudioError("A song copies bytes from outside its data")
        self.copy_left -= 1
        self.copy_at += 1
        return self.data[self.copy_at - 1]

    def number(self) -> int:
        value = 0
        for _ in range(5):
            part = self.byte()
            value = value << 7 | part & 0x7F
            if not part & 0x80:
                return value
        raise AudioError("Invalid number in a song")

    def events(self) -> Iterator[Event]:
        tick = self.number()
        for _ in range(MAX_EVENTS):
            event = self.event(tick)
            yield event
            if event.kind == TRACK_END:
                return
            tick += self.number()
        raise AudioError("A song track never ends")

    def event(self, tick: int) -> Event:
        status = self.byte()
        if status == 0xFF:
            return self.meta(tick)
        if status & 0x80:
            self.status = status
            first = self.byte()
        else:
            first = status
        if not self.status:
            raise AudioError("A song event has no status")
        kind, channel = self.status & 0xF0, self.status & 15
        if kind == 0xC0:
            return Event(tick, self.track, PROGRAM, channel, first)
        if kind == 0xD0:
            raise AudioError("Unsupported song event 0xD0")
        second = self.byte()
        if kind == 0x90:
            return Event(tick, self.track, NOTE, channel, first, second, self.number())
        if kind == 0xB0:
            return Event(tick, self.track, CONTROL, channel, first, second)
        if kind == 0xE0:
            return Event(tick, self.track, BEND, channel, (second << 7 | first) - 8192)
        raise AudioError(f"Unsupported song event 0x{kind:02X}")

    def meta(self, tick: int) -> Event:
        kind = self.byte()
        self.status = 0
        if kind == 0x51:
            return Event(tick, self.track, TEMPO, 0, self.byte() << 16 | self.byte() << 8 | self.byte())
        if kind == 0x2F:
            return Event(tick, self.track, TRACK_END)
        if kind == 0x2E:
            number = self.byte()
            self.byte()
            return Event(tick, self.track, LOOP_START, 0, number)
        if kind != 0x2D:
            raise AudioError(f"Unsupported song event 0xFF{kind:02X}")
        at = self.at
        count, left = self.raw(), self.raw()
        back = int.from_bytes(bytes(self.raw() for _ in range(4)), "big")
        if left == 0:
            self.data[at + 1] = count  # Ready for the next time an outer loop gets here.
            return Event(tick, self.track, LOOP_END, 0, count)
        if left == 0xFF:
            done = self.endless[at] = self.endless.get(at, 0) + 1
            if self.passes is not None and done >= self.passes:
                return Event(tick, self.track, LOOP_END, 0, count)
        else:
            self.data[at + 1] = left - 1
        self.at -= back
        if self.at < HEADER:
            raise AudioError("A song loop jumps outside its data")
        return Event(tick, self.track, LOOP_END, 0, count)


def division(song: bytes) -> int:
    if len(song) < HEADER:
        raise AudioError("A song is shorter than its header")
    value = struct.unpack_from(">I", song, TRACKS * 4)[0]
    if not 0 < value <= 0x7FFF:
        raise AudioError("Invalid song timing")
    return value


def events(song: bytes, *, passes: int | None = 1) -> Iterator[Event]:
    """Every event in playing order. Endless loops play `passes` times (None: forever)."""
    division(song)
    offsets = struct.unpack_from(f">{TRACKS}I", song, 0)
    tracks = [_Track(song, offset, i, passes).events() for i, offset in enumerate(offsets) if offset]
    return heapq.merge(*tracks, key=lambda event: (event.tick, event.track))


def song_info(song: bytes) -> SongInfo:
    end = loop_length = notes = 0
    tempos, starts = [], {}
    current: dict[int, int] = {}
    programs: dict[int, list[int]] = {}
    for event in events(song):
        if event.kind == NOTE:
            notes += 1
            end = max(end, event.tick + (0 if event.track in starts else event.length))
            used = programs.setdefault(event.channel, [])
            program = current.get(event.channel, 0)
            if program not in used:
                used.append(program)
        elif event.kind == PROGRAM:
            current[event.channel] = event.a
        elif event.kind == TEMPO:
            tempos.append((event.tick, event.a))
        elif event.kind == LOOP_START:
            starts.setdefault(event.track, event.tick)
        elif event.kind == LOOP_END and event.a == 0xFF:
            loop_length = max(loop_length, event.tick - starts.get(event.track, 0))
        if event.kind in (LOOP_END, TRACK_END):
            end = max(end, event.tick)
    return SongInfo(division(song), end, loop_length, tuple(sorted(programs)),
                    tuple((channel, tuple(used)) for channel, used in sorted(programs.items())), notes, tuple(tempos))


def start_tempo(settings: SongSettings) -> int:
    """Microseconds per beat before the song's own tempo events (audio.c:music_tempo_set)."""
    return int(60_000_000 / settings.tempo) if settings.tempo else 488 * 384


def seconds(info: SongInfo, settings: SongSettings, ticks: int | None = None) -> float:
    """Time from the start of the song to a tick (its end by default)."""
    ticks = info.end if ticks is None else ticks
    total, last, beat = 0.0, 0, start_tempo(settings)
    for tick, tempo in info.tempos:
        if tick >= ticks:
            break
        total += (tick - last) * beat
        last, beat = tick, tempo
    return (total + (ticks - last) * beat) / info.division / 1e6


def _number(value: int) -> bytes:
    out = [value & 0x7F]
    while value := value >> 7:
        out.append(value & 0x7F | 0x80)
    return bytes(reversed(out))


def to_midi(song: bytes, settings: SongSettings, bank: Bank, name: str = "") -> bytes:
    """A standard MIDI file (type 1) of one pass through the song.

    Choosing an instrument also resets a channel's volume and pan in the game, so those are written out,
    with the instrument's pitch-bend range. Endless loops become loopStart/loopEnd markers.
    """
    tracks: dict[int, list[tuple[int, int, bytes]]] = {}

    def add(track: int, tick: int, order: int, data: bytes) -> None:
        tracks.setdefault(track, []).append((tick, order, data))

    def text(kind: int, value: str) -> bytes:
        raw = value.encode("ascii", "replace")
        return bytes((0xFF, kind)) + _number(len(raw)) + raw

    all_events = list(events(song))
    if name:
        add(-1, 0, 0, text(3, name))
    add(-1, 0, 0, text(1, "DKR Workshop instruments"))  # Read by audio_midi: programs are the game's own.
    if not any(event.kind == TEMPO and event.tick == 0 for event in all_events):
        add(-1, 0, 1, b"\xff\x51\x03" + min(start_tempo(settings), 0xFFFFFF).to_bytes(3, "big"))
    starts: dict[int, int] = {}
    longest: tuple[int, int] | None = None  # Channels can loop separately; markers can only show one.
    for event in all_events:
        if event.kind == LOOP_START:
            starts.setdefault(event.track, event.tick)
        elif event.kind == LOOP_END and event.a == 0xFF:
            start = starts.get(event.track, 0)
            if longest is None or event.tick - start > longest[1] - longest[0]:
                longest = start, event.tick
    if longest is not None:
        add(-1, longest[0], 1, text(6, "loopStart"))
        add(-1, longest[1], 1, text(6, "loopEnd"))
    for event in all_events:
        channel, tick = event.channel, event.tick
        if event.kind == NOTE:
            add(event.track, tick, 2, bytes((0x90 | channel, event.a & 127, event.b & 127)))
            # Note ends sort before the notes that start on the same tick, except for its own start.
            add(event.track, tick + max(event.length, 1), 0, bytes((0x80 | channel, event.a & 127, 0)))
        elif event.kind == CONTROL:
            add(event.track, tick, 1, bytes((0xB0 | channel, event.a & 127, event.b & 127)))
        elif event.kind == BEND:
            value = event.a + 8192
            add(event.track, tick, 1, bytes((0xE0 | channel, value & 127, value >> 7)))
        elif event.kind == PROGRAM:
            data = bytes((0xC0 | channel, event.a & 127))
            instrument = bank.instruments[event.a] if event.a < len(bank.instruments) else None
            add(event.track, tick, 1, data)
            if instrument is not None:
                semitones, cents = divmod(max(instrument.bend_range, 0), 100)
                for controller, value in ((7, instrument.volume), (10, instrument.pan), (101, 0), (100, 0),
                                          (6, min(semitones, 127)), (38, cents)):
                    add(event.track, tick, 1, bytes((0xB0 | channel, controller, value & 127)))
        elif event.kind == TEMPO:
            add(-1, tick, 1, b"\xff\x51\x03" + event.a.to_bytes(3, "big"))
    chunks = [b"MThd" + struct.pack(">I3H", 6, 1, len(tracks), division(song))]
    for _, items in sorted(tracks.items()):
        body, last = bytearray(), 0
        for tick, _, data in sorted(items, key=lambda item: item[:2]):
            body += _number(tick - last) + data
            last = tick
        body += b"\x00\xff\x2f\x00"
        chunks.append(b"MTrk" + struct.pack(">I", len(body)) + body)
    return b"".join(chunks)
