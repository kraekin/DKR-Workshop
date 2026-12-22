"""Renders songs, sound effects and single notes the way the game's player does. No Qt/OpenGL.

Follows csplayer.c/seqplayer.c (songs), audiosfx.c (effects), env.c (volume, pan and reverb send) and
reverb.c, at the game's 22,050 Hz. Left out: stealing voices between music and effects, and the exact
sample interpolation table of the N64's signal processor.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import heapq
import math
import struct

import numpy as np

from src.core import audio_sequence as sequence
from src.core.audio_bank import AudioData, AudioError, Instrument, Sound, Wave, decode_wave

RATE = 22050  # audiomgr.h:OUTPUT_RATE; a pitch of 1.0 plays one stored sample per output sample.
MAX_RATIO = 1.99996  # resample.c.
MUSIC_VOICES = 24  # audio.c: sound_seqplayer_init(24, 120).
GAIN_CHANGE = 1000  # Microseconds for a volume change once an envelope step has finished.
BLOCK = 160  # Samples per reverb step (AL_MAX_RSP_SAMPLES); no delay is shorter.
FADE_SECONDS = 5.0
# alFxNew's built-in big room, used by sound effects (audio.c: fxType[1]).
EFFECT_REVERB = (4, 4000, 0, 2640, 9830, -9830, 0, 0, 0, 0, 880, 2160, 3276, -3276, 0x3FFF, 0, 0, 0,
                 2640, 3640, 3276, -3276, 0x3FFF, 0, 0, 0, 0, 3760, 8000, 0, 0, 0, 0, 0x5000)
POWER = np.cos(np.arange(128) * math.pi / 254)  # Equal-power curve for pan and reverb send (env.c).


class Cancelled(Exception):
    """The caller no longer wants this sound."""


def cents_ratio(cents: float) -> float:
    return 2.0 ** (cents / 1200)


@dataclass
class _Voice:
    sound: Sound
    start: float  # Microseconds.
    channel: int
    key: int
    velocity: int
    base_ratio: float
    end: float = math.inf
    released: bool = False
    held: bool = False  # By the pedal (AL_PHASE_SUSTAIN).
    let_go: bool = False  # Its key is up, but the pedal holds it (AL_PHASE_SUSTREL).
    gain: int = 0  # Current envelope target (0-127).
    attack_end: float = 0.0
    segment_end: float = 0.0
    in_attack: bool = True
    volumes: list[tuple[float, float, float]] = field(default_factory=list)  # (time, target, microseconds).
    ratios: list[tuple[float, float]] = field(default_factory=list)
    pans: list[tuple[float, int]] = field(default_factory=list)
    mixes: list[tuple[float, int]] = field(default_factory=list)


@dataclass
class _Channel:
    instrument: Instrument
    volume: int
    pan: int
    mix: int = 0
    bend: float = 1.0
    bend_range: int = 200
    pedal: bool = False


class Waves:
    """Decoded samples, padded so interpolation can read past the ends."""

    def __init__(self) -> None:
        self._cache: dict[Wave, np.ndarray] = {}

    def padded(self, wave: Wave) -> np.ndarray:
        if wave not in self._cache:
            samples = decode_wave(wave).astype(np.float32)
            if wave.loop:
                start, end, _ = wave.loop
                turn = samples[start:end]
                samples = np.concatenate([samples[:end], np.resize(turn, 3)])
            else:
                samples = np.concatenate([samples, np.zeros(3, np.float32)])
            self._cache[wave] = np.concatenate([np.zeros(1, np.float32), samples])
        return self._cache[wave]


def _curve(points: Sequence[tuple[float, float]], count: int) -> np.ndarray | float:
    """Values at every sample, stepping over 5 ms so changes do not click."""
    if len(points) == 1 or count == 0:
        return points[-1][1] if count == 0 else points[0][1]
    times, values = [0.0], [points[0][1]]
    for at, value in points[1:]:
        if at <= times[-1]:
            values[-1] = value
            continue
        times += [at, at + RATE / 200]
        values += [values[-1], value]
    order = np.maximum.accumulate(np.array(times))
    return np.interp(np.arange(count), order, np.array(values)).astype(np.float32)


def _volume_curve(points: Sequence[tuple[float, float, float]], count: int) -> np.ndarray:
    """Straight ramps to each target; a new target starts from wherever the last ramp got to."""
    times, values = [0.0], [0.0]
    at, level, target, length = 0.0, 0.0, 0.0, 0.0
    for start, new_target, new_length in points:
        done = 1.0 if length <= 0 else min((start - at) / length, 1.0)
        now = level + (target - level) * done
        if length > 0 and at + length < start:
            times.append(at + length)
            values.append(target)
        times.append(start)
        values.append(now)
        at, level, target, length = start, now, new_target, max(new_length, 0.0)
        if length <= 1:
            times.append(start)
            values.append(target)
            length = 0.0
    times.append(at + length)
    values.append(target)
    return np.interp(np.arange(count), np.array(times), np.array(values)).astype(np.float32)


class _Mixer:
    def __init__(self, length: int, waves: Waves) -> None:
        self.left = np.zeros(length, np.float32)
        self.right = np.zeros(length, np.float32)
        self.send = np.zeros(length, np.float32)
        self.waves = waves

    def add(self, voice: _Voice) -> None:
        first = round(voice.start * RATE / 1e6)
        count = len(self.left) - first
        if math.isfinite(voice.end):
            count = min(count, round((voice.end - voice.start) * RATE / 1e6))
        if count <= 0:
            return
        scale = RATE / 1e6
        ratios = [((at - voice.start) * scale, min(ratio, MAX_RATIO)) for at, ratio in voice.ratios]
        wave = voice.sound.wave
        samples = self.waves.padded(wave)
        length = len(samples) - 4
        if len(ratios) == 1:
            if wave.loop is None:
                count = min(count, int(length / ratios[0][1]) + 1)
            position = np.arange(count, dtype=np.float64) * ratios[0][1]
        else:
            steps = np.empty(count)
            bounds = [min(max(round(at), 0), count) for at, _ in ratios] + [count]
            for (_, ratio), low, high in zip(ratios, bounds, bounds[1:]):
                steps[low:high] = ratio
            position = np.cumsum(steps) - steps[0]
            if wave.loop is None:
                count = min(count, int(np.searchsorted(position, length)))
                position = position[:count]
        if not count:
            return
        if wave.loop is not None:
            start, end, _ = wave.loop
            late = position >= end
            if late.any():
                position[late] = start + np.mod(position[late] - start, end - start)
        whole = position.astype(np.int32)
        t = (position - whole).astype(np.float32)
        a, b, c, d = samples[whole], samples[whole + 1], samples[whole + 2], samples[whole + 3]
        # Four-point interpolation, like the signal processor's resampler.
        out = b + 0.5 * t * (c - a + t * (2 * a - 5 * b + 4 * c - d + t * (3 * (b - c) + d - a)))
        out *= _volume_curve([((at - voice.start) * scale, target, time * scale)
                              for at, target, time in voice.volumes], count) / 32768
        mix = _curve([((at - voice.start) * scale, POWER[value]) for at, value in voice.mixes], count)
        wet = _curve([((at - voice.start) * scale, POWER[127 - value]) for at, value in voice.mixes], count)
        left = _curve([((at - voice.start) * scale, POWER[value]) for at, value in voice.pans], count)
        right = _curve([((at - voice.start) * scale, POWER[127 - value]) for at, value in voice.pans], count)
        part = slice(first, first + count)
        dry = out * mix
        self.left[part] += dry * left
        self.right[part] += dry * right
        if any(value for _, value in voice.mixes):
            self.send[part] += out * wet * (left + right) * 0.70710678

    def finish(self, reverb: Sequence[int] | None) -> np.ndarray:
        if reverb is not None and self.send.any():
            echo = apply_reverb(self.send, reverb)
            self.left += echo
            self.right += echo
        return np.stack([self.left, self.right], axis=1)


def apply_reverb(signal: np.ndarray, params: Sequence[int]) -> np.ndarray:
    """reverb.c:alFxPull, a chain of delay sections, in blocks of 160 samples."""
    sections, length = params[0], params[1]
    if not 0 < sections <= 16 or len(params) < 2 + 8 * sections or not BLOCK <= length <= RATE * 2:
        raise AudioError("Invalid reverb settings")
    rows = [params[2 + i * 8:10 + i * 8] for i in range(sections)]
    if any(not 0 <= r[0] < r[1] or r[1] - r[0] < BLOCK or r[1] + BLOCK > length for r in rows):
        raise AudioError("Invalid reverb delay")
    blocks = -(-len(signal) // BLOCK)
    total = blocks * BLOCK
    line = np.zeros(length + total, np.float32)  # One long line instead of a ring.
    line[length:length + len(signal)] = signal
    output = np.zeros(total, np.float32)
    filters: list[tuple[np.ndarray, np.ndarray] | None] = []
    for row in rows:
        if not row[7]:
            filters.append(None)
            continue
        pole = row[7] / 32768
        powers = pole ** np.arange(BLOCK + 1)
        shift = np.arange(BLOCK)[:, None] - np.arange(BLOCK)[None]
        kernel = np.where(shift >= 0, powers[np.maximum(shift, 0)], 0) * (1 - pole)
        filters.append((kernel.astype(np.float32), powers[1:].astype(np.float32)))
    states = [0.0] * sections
    sway = [1.0] * sections  # Chorus position; reverb.c's triangle wave from -2 to 2.
    ramp = np.arange(BLOCK)
    coefficients = [tuple(value / 32768 for value in row[2:5]) for row in rows]
    for block in range(blocks):
        at = length + block * BLOCK
        for i, row in enumerate(rows):
            early, late = at - row[0], at - row[1]
            feedback, forward, gain = coefficients[i]
            first = line[early:early + BLOCK]
            if row[5]:
                sway[i] += row[5] / 1000 * 2 / RATE * BLOCK
                if sway[i] > 2:
                    sway[i] -= 4
                depth = row[6] / 173123.404906676 * (row[1] - row[0])
                offset = depth * (abs(sway[i]) - 1)
                where = late + ramp + offset
                whole = np.floor(where).astype(np.int64)
                part = (where - whole).astype(np.float32)
                second = line[whole] * (1 - part) + line[whole + 1] * part
            else:
                second = line[late:late + BLOCK].copy()
            if forward:
                second += forward * first
            if feedback:
                first += feedback * second  # In place: written back to the delay line.
            smooth = filters[i]
            if smooth is not None:
                second = smooth[0] @ second + smooth[1] * states[i]
                states[i] = float(second[-1])
            if not row[5]:
                line[late:late + BLOCK] = second
            if gain:
                output[block * BLOCK:(block + 1) * BLOCK] += gain * second
    return output[:len(signal)]


def to_pcm(samples: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(samples), -32768, 32767).astype(np.int16)


class _SongPlayer:
    """The game's sequence player, recording what each voice does."""

    def __init__(self, audio: AudioData, index: int, muted: frozenset[int], voices: int) -> None:
        self.bank = audio.music_bank
        first = next(instrument for instrument in self.bank.instruments if instrument is not None)
        self.channels = [_Channel(first, first.volume, first.pan, bend_range=first.bend_range) for _ in range(16)]
        # The volume slider at full: 256 * volume (audio.c:music_volume_set).
        self.volume = min(audio.song_settings[index].volume * 256, 32767)
        self.muted, self.limit = muted, voices
        self.voices: list[_Voice] = []
        self.active: list[_Voice] = []

    def level(self, voice: _Voice) -> float:
        """seqplayer.c:__vsVol."""
        own = (127 * voice.velocity * voice.gain) >> 6
        shared = (voice.sound.volume * self.volume * self.channels[voice.channel].volume) >> 14
        return (own * shared) >> 15

    def set_volume(self, voice: _Voice, now: float) -> None:
        left = voice.segment_end - now
        voice.volumes.append((now, self.level(voice), left if left >= 0 else GAIN_CHANGE))

    def update(self, now: float) -> None:
        """Moves voices on to their decay, and drops finished ones."""
        for voice in self.active:
            if voice.in_attack and not voice.released and voice.attack_end <= now:
                voice.in_attack = False
                voice.gain = voice.sound.envelope.decay_volume
                decay = voice.sound.envelope.decay
                voice.segment_end = voice.attack_end + decay
                voice.volumes.append((voice.attack_end, self.level(voice), decay))
        self.active = [voice for voice in self.active if voice.end > now]

    def note(self, now: float, event: sequence.Event) -> _Voice | None:
        channel = self.channels[event.channel]
        sound = channel.instrument.sound_for(event.a, event.b)
        if event.channel in self.muted or sound is None or not event.b or not self.room():
            return None
        cents = (event.a - sound.keymap.key_base) * 100 + sound.keymap.detune
        envelope = sound.envelope
        voice = _Voice(sound, now, event.channel, event.a, event.b, cents_ratio(cents))
        voice.gain, voice.attack_end = envelope.attack_volume, now + envelope.attack
        voice.segment_end = voice.attack_end
        voice.held = channel.pedal
        voice.volumes.append((now, self.level(voice), envelope.attack))
        voice.ratios.append((now, voice.base_ratio * channel.bend))
        voice.pans.append((now, self.pan(voice)))
        voice.mixes.append((now, channel.mix))
        self.voices.append(voice)
        self.active.append(voice)
        return voice

    def room(self) -> bool:
        """seqplayer.c:__mapVoice; releasing notes count until they are silent."""
        return len(self.active) <= self.limit and len(self.active) < MUSIC_VOICES

    def pan(self, voice: _Voice) -> int:
        return min(max(self.channels[voice.channel].pan - 64 + voice.sound.pan, 0), 127)

    def note_off(self, voice: _Voice, now: float) -> None:
        """csplayer.c, AL_MIDI_NoteOff: the pedal keeps a note going after its key is up."""
        if voice.held:
            voice.let_go = True
        else:
            self.release(voice, now)

    def pedal(self, channel: _Channel, voices: list[_Voice], down: bool, now: float) -> None:
        """csplayer.c, AL_MIDI_SUSTAIN_CTRL."""
        channel.pedal = down
        for voice in voices:
            if voice.let_go and not down:
                self.release(voice, now)
            elif not voice.let_go:
                voice.held = down

    def release(self, voice: _Voice, now: float) -> None:
        if voice.released:
            return
        length = max(voice.sound.envelope.release, 0)
        voice.released, voice.gain, voice.velocity = True, 0, 0
        voice.segment_end = voice.end = now + length
        voice.volumes.append((now, 0.0, length))

    def handle(self, event: sequence.Event, now: float) -> None:
        channel = self.channels[event.channel]
        voices = [voice for voice in self.active if voice.channel == event.channel]
        if event.kind == sequence.PROGRAM:
            instrument = self.bank.instruments[event.a] if event.a < len(self.bank.instruments) else None
            if instrument is not None:
                channel.instrument, channel.volume = instrument, instrument.volume
                channel.pan, channel.bend_range = instrument.pan, instrument.bend_range
        elif event.kind == sequence.BEND:
            channel.bend = cents_ratio(int(channel.bend_range * event.a / 8192))
            for voice in voices:
                voice.ratios.append((now, voice.base_ratio * channel.bend))
        elif event.kind == sequence.CONTROL and event.a == 7:
            channel.volume = event.b
            for voice in voices:
                if not voice.released:
                    self.set_volume(voice, now)
        elif event.kind == sequence.CONTROL and event.a == 10:
            channel.pan = event.b
            for voice in voices:
                voice.pans.append((now, self.pan(voice)))
        elif event.kind == sequence.CONTROL and event.a == 64:
            self.pedal(channel, voices, event.b > 63, now)
        elif event.kind == sequence.CONTROL and event.a == 91:
            channel.mix = min(event.b, 127)
            for voice in voices:
                voice.mixes.append((now, channel.mix))


def _check(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise Cancelled


def render_song(audio: AudioData, index: int, *, passes: int = 1, muted: frozenset[int] = frozenset(),
                voices: int = MUSIC_VOICES, waves: Waves | None = None,
                cancelled: Callable[[], bool] | None = None) -> np.ndarray:
    """Stereo int16 at 22,050 Hz. A looping song plays its loop `passes` times, then fades out."""
    song = audio.songs[index]
    info = sequence.song_info(song)
    player = _SongPlayer(audio, index, muted, min(max(voices, 1), MUSIC_VOICES))
    stop = info.end + (passes - 1) * info.loop_length if info.loops else None
    beat = sequence.start_tempo(audio.song_settings[index])
    now, last_tick, fade_from = 0.0, 0, None
    ends: list[tuple[int, int, _Voice]] = []

    def advance(tick: int) -> None:
        nonlocal now, last_tick
        now += (tick - last_tick) * beat / info.division
        last_tick = tick

    def finish_notes(tick: int) -> None:
        while ends and ends[0][0] <= tick:
            at, _, voice = heapq.heappop(ends)
            advance(at)
            player.update(now)
            player.note_off(voice, now)

    for number, event in enumerate(sequence.events(song, passes=None if info.loops else 1)):
        if number % 256 == 0:
            _check(cancelled)
        if stop is not None and event.tick >= stop and fade_from is None:
            finish_notes(stop)
            advance(stop)
            fade_from = now
        if fade_from is not None:
            seconds = (now + (event.tick - last_tick) * beat / info.division - fade_from) / 1e6
            if seconds > FADE_SECONDS:
                break
        finish_notes(event.tick)
        advance(event.tick)
        player.update(now)
        if event.kind == sequence.TEMPO:
            beat = event.a
        elif event.kind == sequence.NOTE:
            voice = player.note(now, event)
            if voice is not None and event.length:
                heapq.heappush(ends, (event.tick + event.length, number, voice))
        else:
            player.handle(event, now)
    if fade_from is None:
        finish_notes(1 << 60)
        tail = max([now, *(voice.end for voice in player.voices if math.isfinite(voice.end))])
        length = round(min(tail + 1.5e6, now + 15e6) * RATE / 1e6)
        for voice in player.active:
            voice.end = min(voice.end, now + 15e6)
    else:
        length = round((fade_from / 1e6 + FADE_SECONDS) * RATE)
    player.update(1e18)
    mixer = _Mixer(length, waves or Waves())
    for number, voice in enumerate(player.voices):
        if number % 32 == 0:
            _check(cancelled)
        mixer.add(voice)
    _check(cancelled)
    out = mixer.finish(audio.music_reverb if audio.song_settings[index].reverb else None)
    if fade_from is not None:
        first = round(fade_from * RATE / 1e6)
        out[first:] *= np.linspace(1, 0, length - first, dtype=np.float32)[:, None]
    return to_pcm(out)


def _finish_effect(voices: list[_Voice], limit: float, waves: Waves | None, reverb: bool) -> np.ndarray:
    mixer = _Mixer(round(limit * RATE / 1e6), waves or Waves())
    for voice in voices:
        mixer.add(voice)
    return to_pcm(mixer.finish(EFFECT_REVERB if reverb else None))


def render_sound(audio: AudioData, number: int, *, volume: int = 32767, pitch: float = 1.0,
                 hold: float = 4.0, waves: Waves | None = None) -> np.ndarray:
    """One sound of the effect bank (counted from 1) with the sounds chained to it (audiosfx.c).

    Sounds that never stop by themselves play for `hold` seconds, then release.
    """
    sounds = audio.sounds
    if not 0 < number <= len(sounds) or not 0 < pitch < 100:
        raise AudioError("No such sound")
    chain, current = [], number
    while current and len(chain) < 32:  # The game has 32 sound slots.
        if current > len(sounds):
            raise AudioError("A sound continues with a missing sound")
        chain.append(sounds[current - 1])
        current = chain[-1].next_sound
    stop = hold * 1e6
    repeat = next((sound.delay + 1 for sound in reversed(chain) if sound.repeats), 0)
    voices: list[_Voice] = []
    starts = np.arange(0, stop, max(repeat, 20000)).tolist() if repeat else [0.0]
    for begin in starts:
        total = 0
        for position, sound in enumerate(chain):
            start = begin + (total if sound.repeats else sound.delay) + 1
            total += sound.delay
            # A pitch change reaches only the last sound of a chain; a volume change reaches all of them.
            speed = pitch if position == len(chain) - 1 else 1.0
            slide = cents_ratio(sound.effect_cents)
            envelope = sound.envelope
            attack = envelope.attack / speed / slide
            voice = _Voice(sound, start, 0, 0, 127, speed * slide)

            def level(gain: int, sound: Sound = sound) -> float:
                return max(gain * volume * sound.volume // 16129 - 1, 0)

            voice.volumes.append((start, level(envelope.attack_volume), attack))
            voice.ratios.append((start, speed * slide))
            voice.pans.append((start, min(max(sound.pan, 0), 127)))
            voice.mixes.append((start, min(sound.effect_mix, 127)))
            if envelope.decay == -1:
                finish = max(stop, start + attack)
            else:
                decay = envelope.decay / slide / speed
                voice.volumes.append((start + attack, level(envelope.decay_volume), decay))
                finish = start + attack + decay
                if sound.slides:
                    at = start + attack
                    while at < min(finish, start + 20e6) and 0.01 < speed < 100:
                        speed *= cents_ratio(sound.keymap.detune)
                        voice.ratios.append((at, speed * slide))
                        at += 33333
            release = envelope.release / slide / speed
            voice.volumes.append((finish, 0.0, release))
            voice.end = finish + release
            voices.append(voice)
    natural = 0.0
    for voice in voices:
        end = voice.end
        if voice.sound.wave.loop is None:
            slowest = min(ratio for _, ratio in voice.ratios)
            end = min(end, voice.start + voice.sound.wave.length / slowest / RATE * 1e6)
        natural = max(natural, end)
    wet = any(voice.mixes[0][1] for voice in voices)
    return _finish_effect(voices, min(natural, 30e6) + (4e5 if wet else 2e4), waves, wet)


def render_effect(audio: AudioData, index: int, *, hold: float = 4.0, waves: Waves | None = None) -> np.ndarray:
    """A row of the sound effect table at full volume distance (audio.c:sound_play)."""
    row = audio.effects[index]
    if not row.sound:
        return np.zeros((0, 2), np.int16)
    # The game keeps volume * 256 in a signed 16-bit field, so 128 and up turn negative: silence (audio.c:834).
    volume = row.volume * 256 if row.volume < 128 else 0
    return render_sound(audio, row.sound, volume=volume, pitch=max(row.pitch, 1) / 100,
                        hold=hold, waves=waves)


def render_note(audio: AudioData, instrument: int, key: int, *, velocity: int = 110, hold: float = 1.0,
                waves: Waves | None = None) -> np.ndarray:
    """One key of a music instrument, without reverb."""
    chosen = audio.music_bank.instruments[instrument]
    sound = chosen.sound_for(key, velocity) if chosen is not None else None
    if chosen is None or sound is None:
        return np.zeros((0, 2), np.int16)
    envelope = sound.envelope
    ratio = cents_ratio((key - sound.keymap.key_base) * 100 + sound.keymap.detune)
    voice = _Voice(sound, 0.0, 0, key, velocity, ratio)
    full = 32767 * velocity / 127 * sound.volume / 127
    voice.volumes = [(0.0, full * envelope.attack_volume / 127, envelope.attack)]
    stop = hold * 1e6
    if envelope.attack < stop:
        voice.volumes.append((envelope.attack, full * envelope.decay_volume / 127, envelope.decay))
    voice.volumes.append((stop, 0.0, envelope.release))
    voice.end = stop + min(envelope.release, 3_000_000)
    voice.ratios = [(0.0, ratio)]
    voice.pans = [(0.0, min(max(chosen.pan - 64 + sound.pan, 0), 127))]
    voice.mixes = [(0.0, 0)]
    end = voice.end
    if sound.wave.loop is None:
        end = min(end, sound.wave.length / min(ratio, MAX_RATIO) / RATE * 1e6)
    return _finish_effect([voice], end + 2e4, waves, False)


def wav_bytes(samples: np.ndarray, rate: int = RATE, *, key: int | None = None, detune: int = 0,
              loop: tuple[int, int] | None = None) -> bytes:
    """16-bit WAV. `key` and `loop` (end exclusive) go into a sampler chunk that music software reads."""
    data = np.asarray(samples, dtype="<i2")
    channels = 1 if data.ndim == 1 else data.shape[1]
    raw = data.tobytes()
    chunks = [b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * channels * 2, channels * 2, 16)]
    if key is not None or loop is not None:
        # The unity key is the one that plays at the stored speed; detune raises the sound, so it lowers that key.
        unity = (60 if key is None else key) * 100 - detune
        note, fraction = divmod(unity, 100)
        body = struct.pack("<9I", 0, 0, round(1e9 / rate), min(max(note, 0), 127), round(fraction / 100 * 2 ** 32) & 0xFFFFFFFF,
                           0, 0, 1 if loop else 0, 0)
        if loop:
            body += struct.pack("<6I", 0, 0, loop[0], loop[1] - 1, 0, 0)
        chunks.append(b"smpl" + struct.pack("<I", len(body)) + body)
    chunks.append(b"data" + struct.pack("<I", len(raw)) + raw)
    body = b"WAVE" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def sample_wav(sound: Sound, *, effect: bool = False) -> bytes:
    """The stored sample as recorded, with its key and loop."""
    wave = sound.wave
    loop = (wave.loop[0], wave.loop[1]) if wave.loop else None
    key, detune = sound.keymap.key_base, sound.keymap.detune
    if effect:  # Effects have no keys; at key 60 the sample sounds as it does in the game.
        key, detune = 120 - sound.keymap.key_base, 0 if sound.slides else sound.keymap.detune
    return wav_bytes(decode_wave(wave), RATE, key=key, detune=detune, loop=loop)
