"""Object animation clips: format, limits, encoding and resampling. No Qt/OpenGL.

Clip data (object_models.c:892 model_anim_init; src/hasm/obj_animate.s):

- u32 keyframe count F (at least 2; the last keyframe is the interpolation
  endpoint, so a clip plays F-1 keyframe steps of 16 sub-frames).
- Every keyframe starts with a 12-byte header: s16 x, y, z head pivot
  (ModelInstance offsetX/Y/Z), 4 unused bytes, s16 head tilt (headTilt). The
  game interpolates the pivot and tilt like the vertices; camera.c
  mtx_head_push turns a racer's head around that pivot.
- Keyframe 0: header, then s16 x, y, z per vertex group, relative to the
  group's base-mesh position.
- Keyframes 1..F-1: header, then s8 x, y, z increments per group.
- Decoded clips are zero-padded to 16 bytes, like every stock clip.

Limits from the game: at most 512 vertex groups (the 0xC00-byte group buffer,
object_models.c:57); at most 127 clips per model (the clip number is an s8 in
Object.animationID and in animation nodes' objAnimIndex); loading a model
allocates each clip's decoded size + 0x80 (in-place inflate).
"""
from __future__ import annotations

from collections.abc import Sequence
import struct

import numpy as np
from numpy.typing import NDArray

from src.core.object_models import AnimationClip, ObjectModel

HEADER_SIZE = 12
MAX_GROUPS = 0xC00 // 6
MAX_CLIPS = 127
MIN_FRAMES = 2
MAX_FRAMES = 1024  # Editor bound; the game's s16 sub-frame counter allows 2048.
CLIP_SLACK = 0x80


class ClipError(ValueError):
    pass


def group_bases(model: ObjectModel) -> NDArray[np.int32]:
    vertices = model.mesh.segments[0].vertices
    return np.array([vertices[np.flatnonzero(model.animated_indices == g)[0]]
                     for g in range(model.animated_count)], dtype=np.int32).reshape(-1, 3)


def frame_count(raw: bytes) -> int:
    if len(raw) < 4:
        raise ClipError('Truncated animation length')
    return struct.unpack_from('>I', raw)[0]


def _header_offsets(frames: int, groups: int) -> list[int]:
    stride = HEADER_SIZE + 3 * groups
    return [4] + [16 + 6 * groups + i * stride for i in range(frames - 1)]


def clip_headers(raw: bytes, model: ObjectModel) -> NDArray[np.uint8]:
    """The 12-byte header of every keyframe, shape (F, 12)."""
    frames = frame_count(raw)
    return np.array([np.frombuffer(raw, np.uint8, HEADER_SIZE, offset)
                     for offset in _header_offsets(frames, model.animated_count)], dtype=np.uint8)


def clip_positions(raw: bytes, model: ObjectModel) -> NDArray[np.int32]:
    """Absolute group positions per keyframe, shape (F, groups, 3)."""
    clip = AnimationClip.from_bytes(raw, model)
    bases = group_bases(model)
    offsets = (clip.positions.astype(np.int32) - bases).astype(np.int16).astype(np.int32)
    return offsets + bases


def validate_clip_data(model: ObjectModel, raw: bytes) -> AnimationClip:
    """Checks a whole clip against a model's vertex groups (new or replaced clips)."""
    if type(raw) is not bytes:
        raise ClipError('Clip data must be bytes')
    if not 0 < model.animated_count <= MAX_GROUPS:
        raise ClipError(f'The model needs 1 to {MAX_GROUPS} animated vertex groups to take clips')
    frames = frame_count(raw)
    if not MIN_FRAMES <= frames <= MAX_FRAMES:
        raise ClipError(f'A clip needs {MIN_FRAMES} to {MAX_FRAMES} keyframes')
    used = 16 + 6 * model.animated_count + (frames - 1) * (HEADER_SIZE + 3 * model.animated_count)
    if len(raw) != used + (-used % 16) or any(raw[used:]):
        raise ClipError('Clip data must end at its last keyframe, zero-padded to 16 bytes')
    try:
        return AnimationClip.from_bytes(raw, model)
    except ValueError as error:
        raise ClipError(str(error)) from error


def encode_clip(model: ObjectModel, positions: object, headers: object) -> bytes:
    """Builds clip data from absolute group positions (F, groups, 3) and headers (F, 12)."""
    groups = model.animated_count
    if not 0 < groups <= MAX_GROUPS:
        raise ClipError(f'The model needs 1 to {MAX_GROUPS} animated vertex groups to take clips')
    values = np.asarray(positions)
    if values.ndim != 3 or values.shape[1:] != (groups, 3) or not MIN_FRAMES <= values.shape[0] <= MAX_FRAMES:
        raise ClipError(f'Positions must be {MIN_FRAMES} to {MAX_FRAMES} keyframes of {groups} groups × XYZ')
    if not np.issubdtype(values.dtype, np.integer):
        if not np.isfinite(values).all():
            raise ClipError('Positions must be finite')
        values = np.rint(values)
    values = values.astype(np.int64)
    frames = values.shape[0]
    head = np.asarray(headers, dtype=np.int64)
    if head.shape != (frames, HEADER_SIZE) or np.any(head < 0) or np.any(head > 255):
        raise ClipError(f'Frame headers must be {frames} rows of {HEADER_SIZE} bytes')
    first = values[0] - group_bases(model)
    if np.any(first < -32768) or np.any(first > 32767) or np.any(values < -32768) or np.any(values > 32767):
        raise ClipError('Animated positions must stay within signed 16-bit model coordinates')
    steps = values[1:] - values[:-1]
    if np.any(steps < -128) or np.any(steps > 127):
        frame, group = np.argwhere((steps < -128) | (steps > 127))[0][:2]
        raise ClipError(f'Keyframe {frame + 1}, group {group} moves more than 127 units in one keyframe step; '
                        'use more keyframes')
    out = bytearray(struct.pack('>I', frames))
    out += bytes(head[0].astype(np.uint8))
    out += first.astype('>i2').tobytes()
    for frame in range(1, frames):
        out += bytes(head[frame].astype(np.uint8))
        out += steps[frame - 1].astype(np.int8).tobytes()
    out += bytes(-len(out) % 16)
    raw = bytes(out)
    validate_clip_data(model, raw)
    return raw


def keyframes_needed(samples: NDArray[np.floating]) -> int:
    """Fewest evenly spaced keyframes whose steps all fit in signed 8 bits."""
    span = len(samples) - 1
    if span < 1:
        return MIN_FRAMES
    steps = np.diff(np.rint(samples), axis=0)  # As stored: float noise around -128 needs no extra keyframe.
    largest = float(np.abs(steps).max(initial=0.0))
    count = max(MIN_FRAMES, len(samples))
    if steps.max(initial=0.0) > 127 or steps.min(initial=0.0) < -128:
        count = max(count, int(np.ceil(span * largest / 120.0)) + 1)
    return count


def resample(samples: NDArray[np.floating], count: int) -> NDArray[np.float64]:
    """Linear resampling of keyframes (first axis) to `count` evenly spaced keyframes."""
    samples = np.asarray(samples, dtype=np.float64)
    if len(samples) == count:
        return samples.copy()
    if len(samples) == 1:
        return np.repeat(samples, count, axis=0)
    t = np.linspace(0, len(samples) - 1, count)
    low = np.floor(t).astype(int)
    high = np.minimum(low + 1, len(samples) - 1)
    weight = (t - low).reshape((-1,) + (1,) * (samples.ndim - 1))
    return samples[low] * (1 - weight) + samples[high] * weight


def fit_positions(samples: object, keyframes: int | None = None, *, loop: bool = False) -> NDArray[np.int64]:
    """Turns sampled group positions (T, groups, 3) into storable keyframes.

    `keyframes` None keeps the samples as keyframes, adding more only where a
    step exceeds the signed 8-bit range. `loop` makes the last keyframe equal
    the first so the clip repeats without a jump.
    """
    values = np.asarray(samples, dtype=np.float64)
    if values.ndim != 3 or values.shape[2] != 3 or len(values) < 1:
        raise ClipError('Samples must be keyframes × groups × XYZ')
    if not np.isfinite(values).all():
        raise ClipError('Animation samples must be finite')
    if loop and not np.allclose(values[-1], values[0], atol=0.5):
        values = np.concatenate((values, values[:1]))
    count = keyframes_needed(values) if keyframes is None else keyframes
    if not MIN_FRAMES <= count <= MAX_FRAMES:
        raise ClipError(f'The clip needs {count} keyframes; the limit is {MAX_FRAMES}')
    fitted = np.rint(resample(values, count)).astype(np.int64)
    steps = np.diff(fitted, axis=0)
    if np.any(steps > 127) or np.any(steps < -128):
        raise ClipError('Some vertices move more than 127 units between keyframes; use more keyframes')
    return fitted


def resample_headers(headers: object, count: int) -> NDArray[np.uint8]:
    """Resamples frame headers: pivot and tilt linearly, unused bytes from the nearest keyframe."""
    head = np.asarray(headers, dtype=np.uint8)
    if head.ndim != 2 or head.shape[1] != HEADER_SIZE or not len(head):
        raise ClipError('Frame headers must be rows of 12 bytes')
    if len(head) == count:
        return head.copy()
    fields = np.array([[struct.unpack_from('>h', bytes(row), o)[0] for o in (0, 2, 4, 10)] for row in head], np.float64)
    values = np.rint(resample(fields, count)).astype(np.int64)
    nearest = np.rint(np.linspace(0, len(head) - 1, count)).astype(int)
    out = head[nearest].copy()
    for row, (x, y, z, tilt) in zip(out, values):
        packed = bytearray(row)
        struct.pack_into('>3h', packed, 0, x, y, z)
        struct.pack_into('>h', packed, 10, tilt)
        row[:] = np.frombuffer(bytes(packed), np.uint8)
    return out


def header_template(model: ObjectModel, clips: Sequence[bytes]) -> NDArray[np.uint8]:
    """One frame header for a new clip: the model's first clip's first keyframe, else zeros."""
    for raw in clips:
        try:
            return clip_headers(raw, model)[0].copy()
        except (ValueError, IndexError):
            continue
    return np.zeros(HEADER_SIZE, np.uint8)


def describe_header(row: Sequence[int]) -> str:
    data = bytes(int(v) for v in row)
    x, y, z = struct.unpack_from('>3h', data)
    tilt = struct.unpack_from('>h', data, 10)[0]
    return f'pivot ({x}, {y}, {z}), tilt {tilt}'


def clip_memory(raw: bytes) -> int:
    """Bytes the game allocates for one loaded clip."""
    return len(raw) + CLIP_SLACK


def instance_memory(model: ObjectModel) -> int:
    """Bytes for one animated instance of the model (object_models.c:model_instance_init)."""
    return model.mesh.vertex_count * 2 * 10 + 0x24 + model.animated_count * 6
