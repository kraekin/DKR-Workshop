"""T.T.'s ghost run in the track view: his line, the half-second nodes and T.T. himself."""
from __future__ import annotations

import ctypes
from dataclasses import replace

import numpy as np
from OpenGL import GL

from src.core.object_models import ModelInstance, ObjectLibrary
from src.core.tt_ghosts import NODE_FRAMES, Ghost, Pose, path_points
from src.renderer.camera import FloatArray, project_point
from src.renderer.object_mesh import ObjectMesh

STEPS = 6  # Line pieces between two nodes.
LINE, AFTER, POINT, FINISH = (1., .8, .25), (.55, .5, .4), (1., .95, .7), (.35, 1., .5)
PICK_PIXELS = 10


class GhostOverlay:
    """GL resources belong to the viewport's context; everything else is plain data."""

    def __init__(self) -> None:
        self.ghost: Ghost | None = None
        self.selected = -1
        self.library: ObjectLibrary | None = None
        self.racer: ModelInstance | None = None  # The model; its place comes from the pose.
        self.pose: Pose | None = None
        self._vao = self._vbo = self._line_count = 0
        self._dirty = False
        self._mesh: ObjectMesh | None = None
        self._mesh_key: object = None

    @property
    def center(self) -> FloatArray | None:
        """Position of the selected node."""
        if self.ghost is None or not 0 <= self.selected < len(self.ghost.nodes):
            return None
        return np.asarray(self.ghost.nodes[self.selected][:3], np.float32)

    def set_ghost(self, ghost: Ghost | None) -> None:
        if ghost is not self.ghost:
            self.ghost = ghost
            self._dirty = True

    def node_at(self, x: float, y: float, matrix: FloatArray, width: int, height: int) -> int:
        """The node under the pointer, or -1."""
        if self.ghost is None:
            return -1
        hits = []
        for index, node in enumerate(self.ghost.nodes):
            pixel = project_point(np.asarray(node[:3], np.float32), matrix, width, height)
            if pixel is not None:
                distance = float(np.hypot(pixel[0] - x, pixel[1] - y))
                if distance <= PICK_PIXELS:
                    hits.append((round(distance), float((matrix @ np.array([*node[:3], 1.], np.float32))[3]), index))
        return min(hits)[2] if hits else -1

    def _upload(self, ghost: Ghost) -> None:
        points = path_points(ghost, STEPS)
        ends = np.arange(1, len(points)) * NODE_FRAMES / STEPS <= ghost.time
        lines = np.empty(((len(points) - 1) * 2, 6), np.float32)
        lines[0::2, :3], lines[1::2, :3] = points[:-1], points[1:]
        lines[:, 3:] = np.repeat(np.where(ends[:, None], LINE, AFTER), 2, axis=0)
        nodes = np.empty((len(ghost.nodes), 6), np.float32)
        nodes[:, :3] = [node[:3] for node in ghost.nodes]
        nodes[:, 3:] = POINT
        finish = min(round(ghost.time / NODE_FRAMES), len(ghost.nodes) - 1)
        nodes[finish, 3:] = FINISH
        data = np.ascontiguousarray(np.vstack((lines, nodes)), np.float32)
        if not self._vao:
            self._vao, self._vbo = int(GL.glGenVertexArrays(1)), int(GL.glGenBuffers(1))
        GL.glBindVertexArray(self._vao)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self._vbo)
        GL.glBufferData(GL.GL_ARRAY_BUFFER, data.nbytes, data, GL.GL_DYNAMIC_DRAW)
        for location, offset in ((0, 0), (1, 12)):
            GL.glEnableVertexAttribArray(location)
            GL.glVertexAttribPointer(location, 3, GL.GL_FLOAT, GL.GL_FALSE, 24, ctypes.c_void_p(offset))
        GL.glBindVertexArray(0)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
        self._line_count, self._dirty = len(lines), False

    def draw_racer(self, matrix: FloatArray, camera: FloatArray, *, textured: bool, wireframe: bool) -> None:
        if self.ghost is None or self.pose is None or self.racer is None or self.library is None:
            return
        key = id(self.library), self.racer.model_id
        if key != self._mesh_key:
            if self._mesh is not None:
                self._mesh.delete()
            self._mesh, self._mesh_key = ObjectMesh(self.library, (self.racer,)), key
        assert self._mesh is not None
        placed = (replace(self.racer, position=self.pose.position, angles=self.pose.angles),)
        for transparent in (False, True):
            self._mesh.draw(placed, matrix, camera, 0., -1, -1, textured=textured, wireframe=wireframe,
                            culling=True, transparent=transparent)

    def draw_path(self, matrix: FloatArray, uniform: int) -> None:
        """Drawn with the viewport's line shader, visible through the track."""
        if self.ghost is None:
            return
        if self._dirty:
            self._upload(self.ghost)
        GL.glBindVertexArray(self._vao)
        GL.glDisable(GL.GL_DEPTH_TEST)
        try:
            GL.glUniformMatrix4fv(uniform, 1, GL.GL_FALSE, np.ascontiguousarray(matrix.T))
            GL.glDrawArrays(GL.GL_LINES, 0, self._line_count)
            GL.glPointSize(5.)
            GL.glDrawArrays(GL.GL_POINTS, self._line_count, len(self.ghost.nodes))
            if self.center is not None:
                GL.glPointSize(11.)
                GL.glDrawArrays(GL.GL_POINTS, self._line_count + self.selected, 1)
        finally:
            GL.glPointSize(1.)
            GL.glEnable(GL.GL_DEPTH_TEST)
            GL.glBindVertexArray(0)

    def delete(self) -> None:
        if self._mesh is not None:
            self._mesh.delete()
        self._mesh = self._mesh_key = None
        if self._vbo:
            GL.glDeleteBuffers(1, [self._vbo])
        if self._vao:
            GL.glDeleteVertexArrays(1, [self._vao])
        self._vao = self._vbo = 0
        self._dirty = self.ghost is not None
