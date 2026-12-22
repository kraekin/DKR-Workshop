"""Animation exchange files: OBJ sequences and glTF 2.0. No Qt/OpenGL.

Units follow the OBJ exchange: 1 file unit = 100 game units, Y up.

- OBJ sequence: one OBJ per keyframe, every file with the same vertex rows.
  Blender writes one with File > Export > Wavefront OBJ > Animation.
- glTF (.glb or .gltf): meshes with skins and/or morph targets, sampled at
  chosen times. Rows are the mesh vertices of every mesh node in the default
  scene, in node and primitive order. Exported models use one joint per
  vertex group so Blender can play and edit the clips.

Clip data for existing models is matched to vertex groups by rest position,
so files survive vertex reordering and seam splitting in other tools.
"""
from __future__ import annotations

import base64
from collections.abc import Sequence
from dataclasses import dataclass, field
import io
import json
import math
from pathlib import Path
import re
import struct
from urllib.parse import unquote

import numpy as np
from numpy.typing import NDArray

from src.core.animation_clips import ClipError, group_bases
from src.core.object_models import ObjectModel
from src.core.obj_units import GAME_UNITS_PER_OBJ_UNIT, OBJ_UNITS_PER_GAME_UNIT

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_SEQUENCE_FILES = 1024
MAX_ROWS = 65536
KEY_TOLERANCE = 5e-4  # Seconds a sample time may miss a file's key by; key times are 32-bit floats.
KEYFRAME_SECONDS = 1 / 3  # Exported keyframe spacing: 8 frames at 24 fps, 10 at 30 fps.
MATCH_TOLERANCE = 1.0  # Game units between a file's rest position and a vertex group base.


class AnimationFileError(ValueError):
    pass


# --- OBJ sequences -------------------------------------------------------------------

def sequence_order(paths: Sequence[Path]) -> list[Path]:
    """Files sorted by the last number in their names (name_1, name_2, ..., name_10)."""
    def key(path: Path) -> tuple[int, str]:
        numbers = re.findall(r'\d+', path.stem)
        return (int(numbers[-1]) if numbers else -1, path.name)
    return sorted(paths, key=key)


def obj_rows(text: str) -> NDArray[np.float64]:
    """Vertex positions of one OBJ in game units, in row order."""
    rows: list[tuple[float, float, float]] = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith('v '):
            words = line.split()
            try:
                rows.append((float(words[1]), float(words[2]), float(words[3])))
            except (IndexError, ValueError) as error:
                raise AnimationFileError(f'Line {number}: invalid vertex') from error
            if len(rows) > MAX_ROWS:
                raise AnimationFileError(f'More than {MAX_ROWS} vertices')
    values = np.array(rows, dtype=np.float64).reshape(-1, 3) * GAME_UNITS_PER_OBJ_UNIT
    if not np.isfinite(values).all():
        raise AnimationFileError('Vertex positions must be finite')
    return values


def read_obj_sequence(paths: Sequence[Path], *, step: int = 1) -> NDArray[np.float64]:
    """Row positions of every `step`-th file, shape (files, rows, 3), in game units."""
    ordered = sequence_order([Path(p) for p in paths])[::max(1, int(step))]
    if not 1 <= len(ordered) <= MAX_SEQUENCE_FILES:
        raise AnimationFileError(f'Choose 1 to {MAX_SEQUENCE_FILES} OBJ files')
    frames: list[NDArray[np.float64]] = []
    for path in ordered:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise AnimationFileError(f'{path.name} is larger than 64 MiB')
        rows = obj_rows(path.read_text(encoding='utf-8-sig', errors='replace'))
        if frames and rows.shape != frames[0].shape:
            raise AnimationFileError(f'{path.name} has {len(rows)} vertices; the first file has {len(frames[0])}. '
                                     'Export every frame from the same mesh.')
        if not len(rows):
            raise AnimationFileError(f'{path.name} has no vertices')
        frames.append(rows)
    return np.stack(frames)


def write_obj_sequence(model: ObjectModel, positions: NDArray[np.integer], folder: Path, stem: str) -> list[Path]:
    """One OBJ per keyframe with the model's vertex rows (positions: keyframes × groups × XYZ)."""
    folder.mkdir(parents=True, exist_ok=True)
    seg = model.mesh.segments[0]
    paths: list[Path] = []
    faces = [f'f {a + 1} {b + 1} {c + 1}' for a, b, c in seg.indices.reshape(-1, 3) if len({int(a), int(b), int(c)}) == 3]
    moving = model.animated_indices >= 0
    for frame, groups in enumerate(positions):
        vertices = seg.vertices.astype(np.float64).copy()
        vertices[moving] = np.asarray(groups)[model.animated_indices[moving]]
        lines = [f'# DKR model {model.mesh.model_id} keyframe {frame}: keep vertex rows; Y up',
                 f'# 1 OBJ unit = {GAME_UNITS_PER_OBJ_UNIT:g} game units']
        lines += [f'v {x * OBJ_UNITS_PER_GAME_UNIT:.9g} {y * OBJ_UNITS_PER_GAME_UNIT:.9g} {z * OBJ_UNITS_PER_GAME_UNIT:.9g}'
                  for x, y, z in vertices]
        lines += faces
        path = folder / f'{stem}_{frame:04d}.obj'
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        paths.append(path)
    return paths


# --- Matching file rows to vertex groups ---------------------------------------------------

@dataclass(frozen=True)
class GroupMatch:
    samples: NDArray[np.float64]  # keyframes × groups × XYZ
    warnings: tuple[str, ...]


def match_groups(model: ObjectModel, rest: NDArray[np.floating] | None, samples: NDArray[np.floating],
                 joints: dict[int, NDArray[np.floating]] | None = None,
                 joint_rest: dict[int, NDArray[np.floating]] | None = None) -> GroupMatch:
    """Group positions per sample from file rows.

    With `rest` None the rows must be the model's own vertex rows (OBJ
    sequences of an exported mesh). Otherwise groups come from `joints` (the
    group_N joints of an exported glTF, positions per sample, whose rest
    positions `joint_rest` must be the group bases), then from the
    rows whose rest position is the group's base position. A group the file
    does not cover follows the nearest covered group.
    """
    samples = np.asarray(samples, dtype=np.float64)
    groups = model.animated_count
    if not groups:
        raise ClipError('This model has no animated vertex groups')
    vertices = model.mesh.segments[0].vertices.astype(np.float64)
    warnings: list[str] = []
    if rest is None:
        if samples.shape[1] != len(vertices):
            raise ClipError(f'The files have {samples.shape[1]} vertices; model {model.mesh.model_id} has {len(vertices)}. '
                            'Animate a copy of the exported model OBJ without adding or removing vertices.')
        members = [np.flatnonzero(model.animated_indices == g) for g in range(groups)]
        result = np.stack([samples[:, m].mean(axis=1) for m in members], axis=1)
        still = np.flatnonzero(model.animated_indices < 0)
        if len(still) and np.abs(samples[:, still] - vertices[still]).max() > MATCH_TOLERANCE:
            warnings.append('Some vertices that never move in this model move in the files; they stay still in the game.')
        return GroupMatch(result, tuple(warnings))
    rest = np.asarray(rest, dtype=np.float64)
    if rest.shape != samples.shape[1:]:
        raise ClipError('Rest positions and samples have different rows')
    bases = group_bases(model).astype(np.float64)
    result = np.empty((len(samples), groups, 3))
    covered = np.zeros(groups, bool)
    shared = 0
    for g, base in enumerate(bases):
        # A joint is used when its rest pose sits at the group's base (clips may start elsewhere).
        if joints and g in joints and (joint_rest is None or g in joint_rest
                                       and np.abs(joint_rest[g] - base).max() <= MATCH_TOLERANCE):
            result[:, g] = joints[g]
            covered[g] = True
            continue
        rows = np.flatnonzero(np.abs(rest - base).max(axis=1) <= MATCH_TOLERANCE) if len(rest) else np.zeros(0, int)
        if not len(rows):
            continue
        motion = samples[:, rows]
        if np.abs(motion - motion[:, :1]).max() > MATCH_TOLERANCE:
            shared += 1
        result[:, g] = motion.mean(axis=1)
        covered[g] = True
    if not covered.any():
        raise ClipError('No vertex group of the model is at a vertex position in the file. '
                        'Keep the model\'s rest shape; use Import animated model to change the mesh.')
    missing = np.flatnonzero(~covered)
    if len(missing):
        known = np.flatnonzero(covered)
        for g in missing:
            nearest = known[np.argmin(np.abs(bases[known] - bases[g]).sum(axis=1))]
            result[:, g] = bases[g] + (result[:, nearest] - bases[nearest])
        warnings.append(f'{len(missing)} vertex group(s) are not in the file (hidden reference points, for example); '
                        'they follow the nearest group.')
    if shared:
        warnings.append(f'{shared} group position(s) are shared by vertices that move differently; their motion is averaged.')
    return GroupMatch(result, tuple(warnings))


def row_trajectory_groups(rest: NDArray[np.floating], fitted: Sequence[NDArray[np.integer]]) -> list[int]:
    """Vertex group per row for a new animated mesh: rows that move the same way at one place share a group."""
    rest_int = np.rint(np.asarray(rest, dtype=np.float64)).astype(np.int64)
    keys: dict[bytes, int] = {}
    groups: list[int] = []
    for row in range(len(rest_int)):
        moving = any(np.any(f[:, row] != rest_int[row]) for f in fitted)
        if not moving:
            groups.append(-1)
            continue
        key = rest_int[row].tobytes() + b''.join(np.ascontiguousarray(f[:, row]).tobytes() for f in fitted)
        groups.append(keys.setdefault(key, len(keys)))
    return groups


# --- glTF reading ----------------------------------------------------------------------

_COMPONENTS = {5120: ('b', 1), 5121: ('B', 1), 5122: ('h', 2), 5123: ('H', 2), 5125: ('I', 4), 5126: ('f', 4)}
_WIDTHS = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}
_NORMALIZE = {5120: 127.0, 5121: 255.0, 5122: 32767.0, 5123: 65535.0}


@dataclass(frozen=True)
class GltfAnimation:
    name: str
    start: float
    end: float
    times: tuple[float, ...]  # Every key time of every channel.


@dataclass
class _Node:
    translation: NDArray[np.float64]
    rotation: NDArray[np.float64]
    scale: NDArray[np.float64]
    matrix: NDArray[np.float64] | None
    children: list[int]
    mesh: int  # -1: no mesh
    skin: int | None
    weights: NDArray[np.float64] | None


@dataclass
class _Primitive:
    positions: NDArray[np.float64]
    targets: list[NDArray[np.float64]]
    joints: NDArray[np.int64] | None
    weights: NDArray[np.float64] | None
    uvs: NDArray[np.float64] | None
    colors: NDArray[np.float64] | None
    indices: NDArray[np.int64]
    material: str


@dataclass
class GltfScene:
    """Meshes and animations of one glTF file, sampled in game units."""
    nodes: list[_Node]
    parents: dict[int, int]
    mesh_nodes: list[int]
    primitives: dict[int, list[_Primitive]]
    mesh_weights: dict[int, NDArray[np.float64]]
    skins: list[tuple[list[int], NDArray[np.float64]]]
    channels: list[list[tuple[int, str, str, NDArray[np.float64], NDArray[np.float64]]]]
    animations: tuple[GltfAnimation, ...]
    row_count: int = field(default=0)
    names: tuple[str, ...] = ()

    def sample(self, animation: int | None, times: Sequence[float]) -> NDArray[np.float64]:
        """Row positions (times × rows × XYZ) in game units; animation None samples the rest pose."""
        return np.stack([self._pose(animation, float(t)) for t in times]) if len(times) else np.zeros((0, self.row_count, 3))

    def group_joints(self, animation: int | None, times: Sequence[float]) -> dict[int, NDArray[np.float64]]:
        """World positions (game units) of nodes named group_N per sample, as an exported model writes them."""
        named = {int(m[1]): i for i, n in enumerate(self.names) if (m := re.fullmatch(r'group_(\d+)(?:\.\d+)?', n))}
        if not named:
            return {}
        out: dict[int, list[NDArray[np.float64]]] = {g: [] for g in named}
        for t in times:
            world = self._worlds(animation, float(t))
            for g, node in named.items():
                out[g].append(world(node)[:3, 3] * GAME_UNITS_PER_OBJ_UNIT)
        return {g: np.array(v) for g, v in out.items()}

    @property
    def workshop_export(self) -> bool:
        """Whether the file started as a write_gltf export (group_N joints), so its clips use that keyframe spacing."""
        return any(re.fullmatch(r'group_\d+(?:\.\d+)?', name) for name in self.names)

    def group_joint_rest(self) -> dict[int, NDArray[np.float64]]:
        """Rest-pose world positions (game units) of the group_N joints."""
        return {g: v[0] for g, v in self.group_joints(None, (0.0,)).items()}

    def rest(self) -> NDArray[np.float64]:
        return self._pose(None, 0.0)

    def _state(self, animation: int | None, time: float) -> dict[int, list]:
        trs = {i: [n.translation, n.rotation, n.scale, n.weights] for i, n in enumerate(self.nodes)}
        if animation is not None:
            for node, path, interpolation, inputs, outputs in self.channels[animation]:
                value = _sample_channel(interpolation, inputs, outputs, time, path)
                slot = {'translation': 0, 'rotation': 1, 'scale': 2, 'weights': 3}[path]
                trs[node][slot] = value
        return trs

    def _worlds(self, animation: int | None, time: float, trs: dict[int, list] | None = None):
        trs = trs if trs is not None else self._state(animation, time)
        cache: dict[int, NDArray[np.float64]] = {}

        def world(index: int) -> NDArray[np.float64]:
            if index not in cache:
                node = self.nodes[index]
                # glTF never animates a node that uses a matrix.
                local = node.matrix if node.matrix is not None else _compose(*trs[index][:3])
                parent = self.parents.get(index)
                cache[index] = local if parent is None else world(parent) @ local
            return cache[index]
        return world

    def _pose(self, animation: int | None, time: float) -> NDArray[np.float64]:
        trs = self._state(animation, time)
        world = self._worlds(animation, time, trs)

        out: list[NDArray[np.float64]] = []
        for index in self.mesh_nodes:
            node = self.nodes[index]
            weights = trs[index][3]
            if weights is None:
                weights = self.mesh_weights.get(node.mesh)
            joints = self._joints(node, world)
            for primitive in self.primitives[node.mesh]:
                points = primitive.positions.copy()
                if primitive.targets and weights is not None:
                    for weight, target in zip(weights, primitive.targets):
                        if weight:
                            points += weight * target
                homogeneous = np.column_stack((points, np.ones(len(points))))
                blended = self._blended(primitive, joints)
                if blended is not None:
                    points = np.einsum('vij,vj->vi', blended, homogeneous)[:, :3]
                else:
                    points = (homogeneous @ world(index).T)[:, :3]
                out.append(points)
        return np.concatenate(out) * GAME_UNITS_PER_OBJ_UNIT if out else np.zeros((0, 3))

    def _joints(self, node: _Node, world) -> NDArray[np.float64] | None:
        if node.skin is None:
            return None
        names, inverse = self.skins[node.skin]
        return np.stack([world(j) @ inverse[k] for k, j in enumerate(names)])

    @staticmethod
    def _blended(primitive: _Primitive, joints: NDArray[np.float64] | None) -> NDArray[np.float64] | None:
        """Each vertex's skin matrix, or None when the node's own transform moves the mesh."""
        if joints is None or primitive.joints is None or primitive.weights is None:
            return None
        if primitive.joints.max(initial=0) >= len(joints):
            raise AnimationFileError('A vertex uses a joint outside its skin')
        return np.einsum('vk,vkij->vij', primitive.weights, joints[primitive.joints])

    def _outward(self, index: int, primitive: _Primitive, world) -> NDArray[np.int64]:
        """Triangles with their front outside in the rest pose: a mirroring transform turns them around."""
        triangles = primitive.indices.reshape(-1, 3)
        blended = self._blended(primitive, self._joints(self.nodes[index], world))
        if blended is None:
            return triangles[:, ::-1] if np.linalg.det(world(index)[:3, :3]) < 0 else triangles
        mirrored = np.linalg.det(blended[:, :3, :3])[triangles].sum(axis=1) < 0
        return np.where(mirrored[:, None], triangles[:, ::-1], triangles)

    def obj_text(self) -> str:
        """The rest pose as compact OBJ text with batch_N materials, UVs and colours (topology rebuilds)."""
        rest = self.rest() * OBJ_UNITS_PER_GAME_UNIT
        world = self._worlds(None, 0.0)
        vertex_lines: list[str] = []
        uv_lines: list[str] = []
        face_lines: list[str] = []
        row = 0
        for index in self.mesh_nodes:
            for primitive in self.primitives[self.nodes[index].mesh]:
                uv_start = len(uv_lines)
                for k in range(len(primitive.positions)):
                    x, y, z = rest[row + k]
                    text = f'v {x:.9g} {y:.9g} {z:.9g}'
                    if primitive.colors is not None:
                        text += ' ' + ' '.join(f'{min(max(float(c), 0.0), 1.0):.6g}' for c in primitive.colors[k][:4])
                    vertex_lines.append(text)
                    if primitive.uvs is not None:
                        u, v = primitive.uvs[k]
                        uv_lines.append(f'vt {float(u):.9g} {1 - float(v):.9g}')
                face_lines.append(f'usemtl {primitive.material}')
                for triangle in self._outward(index, primitive, world):
                    if primitive.uvs is not None:
                        face_lines.append('f ' + ' '.join(f'{row + int(v) + 1}/{uv_start + int(v) + 1}' for v in triangle))
                    else:
                        face_lines.append('f ' + ' '.join(str(row + int(v) + 1) for v in triangle))
                row += len(primitive.positions)
        return '\n'.join(['# DKR mesh converted from a glTF rest pose', *vertex_lines, *uv_lines, *face_lines]) + '\n'


def _quat_matrix(q: NDArray[np.float64]) -> NDArray[np.float64]:
    x, y, z, w = q / (np.linalg.norm(q) or 1.0)
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def _compose(t: NDArray[np.float64], r: NDArray[np.float64], s: NDArray[np.float64]) -> NDArray[np.float64]:
    m = np.eye(4)
    m[:3, :3] = _quat_matrix(np.asarray(r, np.float64)) * np.asarray(s, np.float64)
    m[:3, 3] = t
    return m


def _slerp(a: NDArray[np.float64], b: NDArray[np.float64], t: float) -> NDArray[np.float64]:
    dot = float(np.dot(a, b))
    if dot < 0:
        b, dot = -b, -dot
    if dot > 0.9995:
        q = a + t * (b - a)
    else:
        theta = math.acos(min(1.0, dot))
        q = (math.sin((1 - t) * theta) * a + math.sin(t * theta) * b) / math.sin(theta)
    return q / (np.linalg.norm(q) or 1.0)


def _sample_channel(interpolation: str, inputs: NDArray[np.float64], outputs: NDArray[np.float64],
                    time: float, path: str) -> NDArray[np.float64]:
    cubic = interpolation == 'CUBICSPLINE'
    values = outputs.reshape(len(inputs), 3, -1)[:, 1] if cubic else outputs.reshape(len(inputs), -1)
    if time <= inputs[0] or len(inputs) == 1:
        return values[0].copy()
    if time >= inputs[-1]:
        return values[-1].copy()
    if interpolation == 'STEP':  # A time just before a key means that key, not the pose it ends.
        return values[int(np.searchsorted(inputs, time + KEY_TOLERANCE, side='right')) - 1].copy()
    k = int(np.searchsorted(inputs, time, side='right')) - 1
    t0, t1 = inputs[k], inputs[k + 1]
    u = (time - t0) / (t1 - t0) if t1 > t0 else 0.0
    if cubic:
        parts = outputs.reshape(len(inputs), 3, -1)
        dt = t1 - t0
        p0, m0 = parts[k, 1], parts[k, 2] * dt
        p1, m1 = parts[k + 1, 1], parts[k + 1, 0] * dt
        u2, u3 = u * u, u * u * u
        value = (2 * u3 - 3 * u2 + 1) * p0 + (u3 - 2 * u2 + u) * m0 + (-2 * u3 + 3 * u2) * p1 + (u3 - u2) * m1
        return value / (np.linalg.norm(value) or 1.0) if path == 'rotation' else value
    if path == 'rotation':
        return _slerp(values[k], values[k + 1], u)
    return values[k] * (1 - u) + values[k + 1] * u


def _load_document(path: Path) -> tuple[dict, list[bytes]]:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise AnimationFileError('The glTF file is larger than 64 MiB')
    data = path.read_bytes()
    chunk = None
    if data[:4] == b'glTF':
        if len(data) < 20 or struct.unpack_from('<I', data, 4)[0] != 2:
            raise AnimationFileError('Only glTF 2.0 binary files are supported')
        offset, document = 12, None
        while offset + 8 <= len(data):
            length, kind = struct.unpack_from('<II', data, offset)
            body = data[offset + 8:offset + 8 + length]
            if kind == 0x4E4F534A:
                document = json.loads(body.decode('utf-8'))
            elif kind == 0x004E4942 and chunk is None:
                chunk = body
            offset += 8 + length + (-length % 4)
        if document is None:
            raise AnimationFileError('The binary glTF has no JSON chunk')
    else:
        try:
            document = json.loads(data.decode('utf-8-sig'))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise AnimationFileError(f'Not a glTF file: {error}') from error
    if not isinstance(document, dict) or str(document.get('asset', {}).get('version', '')).split('.')[0] != '2':
        raise AnimationFileError('Only glTF 2.0 files are supported')
    if document.get('extensionsRequired'):
        raise AnimationFileError('The file requires glTF extensions: ' + ', '.join(map(str, document['extensionsRequired'])))
    buffers: list[bytes] = []
    for index, buffer in enumerate(document.get('buffers', [])):
        uri = buffer.get('uri')
        if uri is None:
            if chunk is None:
                raise AnimationFileError('A buffer has no data')
            buffers.append(chunk)
        elif isinstance(uri, str) and uri.startswith('data:'):
            buffers.append(base64.b64decode(uri.split(',', 1)[1]))
        else:
            decoded = unquote(str(uri))
            name = Path(decoded)
            if name.is_absolute() or name.drive or '..' in name.parts or ':' in decoded:
                raise AnimationFileError('Buffers must be files next to the glTF')
            source = path.parent / name
            if source.stat().st_size > MAX_FILE_BYTES:
                raise AnimationFileError('A glTF buffer is larger than 64 MiB')
            buffers.append(source.read_bytes())
        if len(buffers[-1]) < int(buffer.get('byteLength', 0)):
            raise AnimationFileError(f'Buffer {index} is shorter than declared')
    return document, buffers


def _accessor(document: dict, buffers: list[bytes], index: int) -> NDArray[np.float64]:
    accessors = document.get('accessors', [])
    if not isinstance(index, int) or not 0 <= index < len(accessors):
        raise AnimationFileError('Accessor index outside the file')
    accessor = accessors[index]
    if 'sparse' in accessor:
        raise AnimationFileError('Sparse glTF accessors are not supported; export without sparse data')
    kind, size = _COMPONENTS.get(accessor.get('componentType'), (None, 0))
    width = _WIDTHS.get(accessor.get('type'))
    count = int(accessor.get('count', 0))
    if kind is None or width is None or not 0 < count <= 4 * MAX_ROWS:
        raise AnimationFileError('Unsupported glTF accessor')
    if 'bufferView' not in accessor:
        return np.zeros((count, width))
    view = document['bufferViews'][accessor['bufferView']]
    data = buffers[view['buffer']]
    start = int(view.get('byteOffset', 0)) + int(accessor.get('byteOffset', 0))
    stride = int(view.get('byteStride', 0)) or size * width
    end = start + stride * (count - 1) + size * width
    if end > len(data) or end > int(view.get('byteOffset', 0)) + int(view['byteLength']):
        raise AnimationFileError('A glTF accessor reaches past its buffer')
    dtype = np.dtype(kind).newbyteorder('<')
    values = np.lib.stride_tricks.as_strided(np.frombuffer(data, dtype, offset=start, count=(end - start) // size),
                                             shape=(count, width), strides=(stride, size)).astype(np.float64)
    if accessor.get('normalized') and accessor['componentType'] in _NORMALIZE:
        values = np.maximum(values / _NORMALIZE[accessor['componentType']], -1.0)
    if not np.isfinite(values).all():
        raise AnimationFileError('A glTF accessor holds non-finite numbers')
    return values


def read_gltf(path: Path) -> GltfScene:
    """A checked glTF file; anything wrong with it is an AnimationFileError."""
    try:
        scene = _read_gltf(Path(path))
        scene.rest()  # Finds joints, parents and targets that do not exist.
        for number, animation in enumerate(scene.animations):
            scene.sample(number, (animation.start,))
        return scene
    except AnimationFileError:
        raise
    except RecursionError as error:
        raise AnimationFileError('The glTF file is nested too deeply') from error
    except (LookupError, TypeError, AttributeError, ArithmeticError, ValueError) as error:
        raise AnimationFileError(f'The glTF file is damaged ({type(error).__name__}: {error})') from error


def _read_gltf(path: Path) -> GltfScene:
    document, buffers = _load_document(path)
    raw_nodes = document.get('nodes', [])
    nodes: list[_Node] = []
    for raw in raw_nodes:
        matrix = np.array(raw['matrix'], np.float64).reshape(4, 4).T if 'matrix' in raw else None
        nodes.append(_Node(np.array(raw.get('translation', (0, 0, 0)), np.float64),
                           np.array(raw.get('rotation', (0, 0, 0, 1)), np.float64),
                           np.array(raw.get('scale', (1, 1, 1)), np.float64), matrix,
                           [int(c) for c in raw.get('children', [])], int(raw.get('mesh', -1)), raw.get('skin'),
                           np.array(raw['weights'], np.float64) if 'weights' in raw else None))
    parents = {child: index for index, node in enumerate(nodes) for child in node.children}
    scenes = document.get('scenes', [])
    roots = scenes[int(document.get('scene', 0))].get('nodes', []) if scenes else [i for i in range(len(nodes)) if i not in parents]
    mesh_nodes: list[int] = []

    def visit(index: int, depth: int = 0) -> None:
        if depth > 256:
            raise AnimationFileError('The node hierarchy is too deep')
        if nodes[index].mesh >= 0:
            mesh_nodes.append(index)
        for child in nodes[index].children:
            visit(child, depth + 1)
    for root in roots:
        visit(int(root))
    if not mesh_nodes:
        raise AnimationFileError('The glTF scene has no mesh')
    materials = document.get('materials', [])
    primitives: dict[int, list[_Primitive]] = {}
    mesh_weights: dict[int, NDArray[np.float64]] = {}
    rows = 0
    for index in mesh_nodes:
        mesh_id = nodes[index].mesh
        if mesh_id in primitives:
            rows += sum(len(p.positions) for p in primitives[mesh_id])
            continue
        mesh = document['meshes'][mesh_id]
        if 'weights' in mesh:
            mesh_weights[mesh_id] = np.array(mesh['weights'], np.float64)
        items: list[_Primitive] = []
        for primitive in mesh.get('primitives', []):
            if primitive.get('mode', 4) != 4:
                raise AnimationFileError('Only triangle meshes are supported')
            attributes = primitive.get('attributes', {})
            positions = _accessor(document, buffers, attributes['POSITION'])
            indices = (_accessor(document, buffers, primitive['indices']).astype(np.int64).reshape(-1)
                       if 'indices' in primitive else np.arange(len(positions)))
            if len(indices) % 3 or (len(indices) and (indices.min() < 0 or indices.max() >= len(positions))):
                raise AnimationFileError('Invalid triangle indices')
            targets = [_accessor(document, buffers, t['POSITION']) if 'POSITION' in t else np.zeros_like(positions)
                       for t in primitive.get('targets', [])]
            joints = _accessor(document, buffers, attributes['JOINTS_0']).astype(np.int64) if 'JOINTS_0' in attributes else None
            weights = _accessor(document, buffers, attributes['WEIGHTS_0']) if 'WEIGHTS_0' in attributes else None
            if weights is not None:
                total = weights.sum(axis=1, keepdims=True)
                weights = np.divide(weights, total, out=np.zeros_like(weights), where=total > 0)
            uvs = _accessor(document, buffers, attributes['TEXCOORD_0']) if 'TEXCOORD_0' in attributes else None
            colors = _accessor(document, buffers, attributes['COLOR_0']) if 'COLOR_0' in attributes else None
            if colors is not None and colors.shape[1] == 3:
                colors = np.column_stack((colors, np.ones(len(colors))))
            material = primitive.get('material')
            name = str(materials[material].get('name', f'material_{material}')) if isinstance(material, int) and material < len(materials) else '(default)'
            items.append(_Primitive(positions, targets, joints, weights, uvs, colors, indices, re.sub(r'\s+', '_', name)))
        primitives[mesh_id] = items
        rows += sum(len(p.positions) for p in items)
    if rows > MAX_ROWS:
        raise AnimationFileError(f'The glTF meshes have more than {MAX_ROWS} vertices')
    skins = [([int(j) for j in skin['joints']],
              _accessor(document, buffers, skin['inverseBindMatrices']).reshape(-1, 4, 4).transpose(0, 2, 1)
              if 'inverseBindMatrices' in skin else np.repeat(np.eye(4)[None], len(skin['joints']), axis=0))
             for skin in document.get('skins', [])]
    channels: list[list[tuple[int, str, str, NDArray[np.float64], NDArray[np.float64]]]] = []
    animations: list[GltfAnimation] = []
    for number, animation in enumerate(document.get('animations', [])):
        samplers = animation.get('samplers', [])
        entries: list[tuple[int, str, str, NDArray[np.float64], NDArray[np.float64]]] = []
        times: set[float] = set()
        for channel in animation.get('channels', []):
            target = channel.get('target', {})
            if 'node' not in target or target.get('path') not in ('translation', 'rotation', 'scale', 'weights'):
                continue
            sampler = samplers[channel['sampler']]
            inputs = _accessor(document, buffers, sampler['input']).reshape(-1)
            outputs = _accessor(document, buffers, sampler['output'])
            interpolation = sampler.get('interpolation', 'LINEAR')
            if interpolation not in ('LINEAR', 'STEP', 'CUBICSPLINE') or np.any(np.diff(inputs) < 0):
                raise AnimationFileError('Unsupported or unordered animation keys')
            entries.append((int(target['node']), target['path'], interpolation, inputs, outputs))
            times.update(round(float(t), 6) for t in inputs)
        if entries:
            ordered = tuple(sorted(times))
            channels.append(entries)
            animations.append(GltfAnimation(str(animation.get('name') or f'animation_{number}'), ordered[0], ordered[-1], ordered))
    names = tuple(str(raw.get('name', '')) for raw in raw_nodes)
    return GltfScene(nodes, parents, mesh_nodes, primitives, mesh_weights, skins, channels, tuple(animations), rows, names)


def clip_number(name: str) -> int | None:
    """The clip index in an animation name written by write_gltf (clip_N; Blender may add a prefix or .001)."""
    match = re.search(r'clip_(\d+)', name)
    return int(match[1]) if match else None


def clip_order(names: Sequence[str]) -> list[int]:
    """Animation indices sorted by clip number; animations without one keep their place after them."""
    numbers = [clip_number(n) for n in names]
    return sorted(range(len(names)), key=lambda i: (numbers[i] is None, numbers[i] or 0, i))


def exported_keyframes(animation: GltfAnimation) -> int:
    """Keyframes at the spacing write_gltf uses. Blender adds a key on every frame when it saves the file again."""
    return max(2, round((animation.end - animation.start) / KEYFRAME_SECONDS) + 1)


def sample_times(animation: GltfAnimation, keyframes: int | None) -> tuple[float, ...]:
    """Evenly spaced sample times: as many as the file has keys (None), or `keyframes`.

    Game keyframes are evenly spaced in time, so uneven file keys are respaced.
    """
    count = max(2, len(animation.times)) if keyframes is None else max(2, int(keyframes))
    if keyframes is None and len(animation.times) >= 2:
        steps = np.diff(animation.times)
        if np.allclose(steps, steps.mean(), rtol=0.01, atol=1e-5):
            return animation.times
    return tuple(float(t) for t in np.linspace(animation.start, animation.end, count))


def build_clip(model: ObjectModel, samples: NDArray[np.floating], keyframes: int | None, *, loop: bool = False,
               headers: NDArray[np.integer] | None = None) -> bytes:
    """Clip data from group positions per sample (samples × groups × XYZ).

    headers: frame headers to stretch over the new keyframes (one row repeats).
    """
    from src.core.animation_clips import HEADER_SIZE, encode_clip, fit_positions, resample_headers
    positions = fit_positions(samples, keyframes, loop=loop)
    rows = np.zeros((1, HEADER_SIZE), np.uint8) if headers is None else np.asarray(headers, np.uint8).reshape(-1, HEADER_SIZE)
    return encode_clip(model, positions, resample_headers(rows, len(positions)))


# --- glTF writing ----------------------------------------------------------------------

def write_gltf(path: Path, model: ObjectModel, clips: Sequence[tuple[str, NDArray[np.integer]]],
               textures: dict | None = None) -> Path:
    """A .glb of the model with one joint per vertex group and one animation per clip.

    clips: (name, positions keyframes × groups × XYZ). Materials keep the
    batch_N names; textures (texture ID → Texture) add the artwork.
    """
    from src.core.textures import model_uvs
    path = Path(path)
    if path.suffix.lower() != '.glb':
        path = path.with_suffix('.glb')
    seg = model.mesh.segments[0]
    groups = model.animated_count
    blob = bytearray()
    views: list[dict] = []
    accessors: list[dict] = []

    def add(data: bytes, target: int | None = None) -> int:
        while len(blob) % 4:
            blob.append(0)
        view = {'buffer': 0, 'byteOffset': len(blob), 'byteLength': len(data)}
        if target:
            view['target'] = target
        blob.extend(data)
        views.append(view)
        return len(views) - 1

    def accessor(array: NDArray, component: int, kind: str, *, normalized: bool = False, target: int | None = None,
                 bounds: bool = False) -> int:
        dtype = {5121: '<u1', 5123: '<u2', 5125: '<u4', 5126: '<f4'}[component]
        data = np.ascontiguousarray(array, dtype=dtype)
        item = {'bufferView': add(data.tobytes(), target), 'componentType': component, 'count': int(len(data)), 'type': kind}
        if normalized:
            item['normalized'] = True
        if bounds:
            item['min'] = [float(v) for v in data.reshape(len(data), -1).min(axis=0)]
            item['max'] = [float(v) for v in data.reshape(len(data), -1).max(axis=0)]
        accessors.append(item)
        return len(accessors) - 1

    uvs = model_uvs(model.mesh, textures, obj=False) if textures else None
    colors = seg.colors.astype(np.float64) / 255  # Stored bytes, like the OBJ export (lit batches hold normals).
    primitives: list[dict] = []
    materials: list[dict] = []
    images: list[dict] = []
    texture_items: list[dict] = []
    samplers: list[dict] = []
    image_of: dict[tuple[int, int], int] = {}
    for number, (batch, end) in enumerate(zip(seg.batches, (*seg.batches[1:], seg.terminal_batch))):
        corners: dict[tuple[int, float, float], int] = {}
        rows: list[int] = []
        uv_rows: list[tuple[float, float]] = []
        triangles: list[int] = []
        for face in range(batch.faces_offset, end.faces_offset):
            indices = [int(v) for v in seg.indices[face]]
            if len(set(indices)) < 3:
                continue
            for corner, vertex in enumerate(indices):
                u, v = (float(uvs[face, corner, 0]), float(uvs[face, corner, 1])) if uvs is not None and batch.texture_index != 255 else (0.0, 0.0)
                key = vertex, round(u, 6), round(v, 6)
                if key not in corners:
                    corners[key] = len(rows)
                    rows.append(vertex)
                    uv_rows.append((u, v))
                triangles.append(corners[key])
        if not triangles:
            continue
        rows_array = np.array(rows)
        weights_joint = np.where(model.animated_indices[rows_array] >= 0, model.animated_indices[rows_array] + 1, 0)
        attributes = {
            'POSITION': accessor(seg.vertices[rows_array].astype(np.float64) * OBJ_UNITS_PER_GAME_UNIT, 5126, 'VEC3',
                                 target=34962, bounds=True),
            'COLOR_0': accessor(np.rint(colors[rows_array] * 255), 5121, 'VEC4', normalized=True, target=34962),
            'JOINTS_0': accessor(np.column_stack((weights_joint, np.zeros((len(rows), 3)))), 5123, 'VEC4', target=34962),
            'WEIGHTS_0': accessor(np.column_stack((np.ones(len(rows)), np.zeros((len(rows), 3)))), 5126, 'VEC4', target=34962),
        }
        if uvs is not None:
            attributes['TEXCOORD_0'] = accessor(np.array(uv_rows), 5126, 'VEC2', target=34962)
        material: dict = {'name': f'batch_{number}', 'pbrMetallicRoughness': {'metallicFactor': 0.0, 'roughnessFactor': 1.0}}
        if batch.flags & 0x100:
            material['alphaMode'] = 'BLEND'
            material['pbrMetallicRoughness']['baseColorFactor'] = [1, 1, 1, 0]
        if textures and batch.texture_index != 255:
            texture = textures[model.mesh.textures[batch.texture_index].texture_id]
            frame_index = texture.frame_index(batch.texture_offset)
            key = (model.mesh.textures[batch.texture_index].texture_id, frame_index)
            if key not in image_of:
                frame = texture.frames[frame_index]
                stream = io.BytesIO()
                frame.to_image().save(stream, format='PNG')
                images.append({'bufferView': add(stream.getvalue()), 'mimeType': 'image/png', 'name': f'texture_{key[0]}_frame_{key[1]}'})
                samplers.append({'magFilter': 9729, 'minFilter': 9729,
                                 'wrapS': 33071 if frame.header.clamp_u else 10497, 'wrapT': 33071 if frame.header.clamp_v else 10497})
                texture_items.append({'sampler': len(samplers) - 1, 'source': len(images) - 1})
                image_of[key] = len(texture_items) - 1
                if (frame.pixels[:, :, 3] < 255).any():
                    material['alphaMode'] = 'MASK' if set(np.unique(frame.pixels[:, :, 3])) <= {0, 255} else 'BLEND'
            material['pbrMetallicRoughness']['baseColorTexture'] = {'index': image_of[key]}
        materials.append(material)
        primitives.append({'attributes': attributes, 'material': len(materials) - 1,
                           'indices': accessor(np.array(triangles), 5125, 'SCALAR', target=34963)})
    if not primitives:
        raise ClipError('The model has no visible triangles to export')
    bases = group_bases(model).astype(np.float64) * OBJ_UNITS_PER_GAME_UNIT if groups else np.zeros((0, 3))
    nodes: list[dict] = [{'name': f'model_{model.mesh.model_id}', 'mesh': 0, 'skin': 0},
                         {'name': 'root', 'children': list(range(2, 2 + groups))}]
    nodes += [{'name': f'group_{g}', 'translation': [float(v) for v in bases[g]]} for g in range(groups)]
    inverse = np.repeat(np.eye(4)[None], groups + 1, axis=0)
    for g in range(groups):
        inverse[g + 1, :3, 3] = -bases[g]
    skin = {'joints': list(range(1, 2 + groups)), 'skeleton': 1,
            'inverseBindMatrices': accessor(inverse.transpose(0, 2, 1).reshape(-1, 16), 5126, 'MAT4')}
    animations: list[dict] = []
    for name, positions in clips:
        positions = np.asarray(positions, dtype=np.float64) * OBJ_UNITS_PER_GAME_UNIT
        times = accessor(np.arange(len(positions)) * KEYFRAME_SECONDS, 5126, 'SCALAR', bounds=True)
        anim_samplers, channels = [], []
        for g in range(groups):
            anim_samplers.append({'input': times, 'output': accessor(positions[:, g], 5126, 'VEC3'), 'interpolation': 'LINEAR'})
            channels.append({'sampler': g, 'target': {'node': 2 + g, 'path': 'translation'}})
        animations.append({'name': re.sub(r'[^A-Za-z0-9_.-]', '_', name), 'samplers': anim_samplers, 'channels': channels})
    document = {'asset': {'version': '2.0', 'generator': 'DKR Workshop'}, 'scene': 0,
                'scenes': [{'nodes': [0, 1]}], 'nodes': nodes, 'meshes': [{'name': f'model_{model.mesh.model_id}', 'primitives': primitives}],
                'materials': materials, 'skins': [skin], 'accessors': accessors, 'bufferViews': views,
                'buffers': [{'byteLength': len(blob)}]}
    if animations:
        document['animations'] = animations
    if images:
        document.update(images=images, textures=texture_items, samplers=samplers)
    text = json.dumps(document, separators=(',', ':')).encode('utf-8')
    text += b' ' * (-len(text) % 4)
    while len(blob) % 4:
        blob.append(0)
    total = 12 + 8 + len(text) + 8 + len(blob)
    out = struct.pack('<III', 0x46546C67, 2, total) + struct.pack('<II', len(text), 0x4E4F534A) + text
    out += struct.pack('<II', len(blob), 0x004E4942) + bytes(blob)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_bytes(out)
    temporary.replace(path)
    return path
