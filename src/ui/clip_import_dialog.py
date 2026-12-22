"""Choose how an animation file becomes a clip, or a new animated mesh with clips (Phase 13)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
                               QListWidget, QListWidgetItem, QSpinBox, QVBoxLayout, QWidget)

from src.core import animation_clips as ac
from src.core import animation_io as aio
from src.core.object_models import ObjectModel
from src.core.object_rebuild import ClipSamples


class ClipImportDialog(QDialog):
    """Reads the chosen files once; `clip` (or `rebuild`) holds the result after OK."""

    def __init__(self, model: ObjectModel, model_id: int, clips: list[bytes], paths: list[Path], *,
                 replace: int | None = None, rebuild: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model, self.model_id, self.clips, self.replace, self.rebuild_mode = model, model_id, clips, replace, rebuild
        self.clip: bytes | None = None
        self.warnings: tuple[str, ...] = ()
        self.scene: aio.GltfScene | None = None
        self.sequence: np.ndarray | None = None
        self.paths = paths
        self.setWindowTitle('Import animated model' if rebuild else
                            f'Replace clip {replace} of model {model_id}' if replace is not None else f'Add a clip to model {model_id}')
        self.setMinimumWidth(560)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)
        form = QFormLayout()
        form.setSpacing(8)
        root.addLayout(form)
        gltf = len(paths) == 1 and paths[0].suffix.lower() in ('.glb', '.gltf')
        if gltf:
            scene = aio.read_gltf(paths[0])
            if not scene.animations:
                raise aio.AnimationFileError('The glTF file has no animations' + ('; an animated model needs at least one' if rebuild else ''))
            self.scene = scene
        elif all(p.suffix.lower() == '.obj' for p in paths) and not rebuild:
            self.sequence_paths = aio.sequence_order(paths)
        else:
            raise aio.AnimationFileError('Choose one .glb/.gltf file, or the OBJ files of one sequence')
        names = paths[0].name if len(paths) == 1 else f'{len(paths)} OBJ files: {self.sequence_paths[0].name} … {self.sequence_paths[-1].name}'
        source = QLabel(names, self)
        source.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow('File', source)
        self.animation = QComboBox(self)
        self.animations = QListWidget(self)
        if self.scene is not None:
            # Clip-number order, so a file exported with the selected clip first still rebuilds in clip order.
            for index in aio.clip_order([a.name for a in self.scene.animations]):
                animation = self.scene.animations[index]
                label = f'{animation.name} · {animation.end - animation.start:.2f} s · {len(animation.times)} keys'
                self.animation.addItem(label, index)
                item = QListWidgetItem(label, self.animations)
                item.setData(Qt.ItemDataRole.UserRole, index)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
            if replace is not None:
                match = next((i for i in range(self.animation.count()) if aio.clip_number(
                    self.scene.animations[self.animation.itemData(i)].name) == replace), -1)
                if match >= 0:
                    self.animation.setCurrentIndex(match)
            if rebuild:
                self.animations.setMaximumHeight(140)
                form.addRow('Clips, in order', self.animations)
            else:
                form.addRow('Animation', self.animation)
        # Controls that this mode does not use stay hidden rather than floating over the form.
        self.animation.setVisible(self.scene is not None and not rebuild)
        self.animations.setVisible(self.scene is not None and rebuild)
        self.step = QSpinBox(self)
        self.step.setRange(1, 64)
        self.step.setSuffix(' (every Nth file)')
        if self.scene is None:
            form.addRow('Use files', self.step)
        else:
            self.step.hide()
        self.mode = QComboBox(self)
        self.mode.addItem('As many as the file has', 'file')
        self.mode.addItem('Set the number', 'count')
        if self.scene is not None and self.scene.workshop_export:
            # Blender keys every frame when it saves; keeping those would play the clip many times slower.
            self.mode.insertItem(0, 'Same timing as the exported model', 'export')
            self.mode.setCurrentIndex(0)
        self.count = QSpinBox(self)
        self.count.setRange(ac.MIN_FRAMES, ac.MAX_FRAMES)
        self.count.setValue(16)
        keys = QWidget(self)
        row = QVBoxLayout(keys)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.mode)
        row.addWidget(self.count)
        form.addRow('Keyframes', keys)
        self.loop = QCheckBox('End on the first pose (looping clip)', self)
        form.addRow('', self.loop)
        self.header = QComboBox(self)
        if rebuild:
            self.header.addItem('Keep each clip\'s own', -2)
        for index, raw in enumerate(clips):
            try:
                self.header.addItem(f'Copy from clip {index} ({ac.describe_header(ac.clip_headers(raw, model)[0])})', index)
            except ValueError:
                continue
        self.header.addItem('None (zero)', -1)
        self.header.setToolTip('Each keyframe also stores the head pivot and tilt that racers turn their head around. '
                               'Copy them from an existing clip of this model to keep heads in place.')
        form.addRow('Head pivot and tilt', self.header)
        if replace is not None:
            old = ac.clip_positions(clips[replace], model)
            self.mode.setCurrentIndex(self.mode.findData('count'))
            self.count.setValue(len(old))
            self.loop.setChecked(bool(np.array_equal(old[0], old[-1])))
            self.header.setCurrentIndex(max(0, self.header.findData(replace)))
        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        self.summary.setMinimumHeight(self.summary.fontMetrics().lineSpacing() * 4)
        root.addWidget(self.summary)
        self.note = QLabel('A clip plays one keyframe step every 16 sub-frames at the speed its object sets, so more '
                           'keyframes make it play longer. Keep the keyframe count of the clip you replace to keep its timing.', self)
        self.note.setWordWrap(True)
        self.note.setEnabled(False)
        root.addWidget(self.note)
        root.addStretch(1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText('Rebuild model' if rebuild else f'Replace clip {replace}' if replace is not None else 'Add clip')
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)
        for signal in (self.animation.currentIndexChanged, self.step.valueChanged, self.mode.currentIndexChanged,
                       self.count.valueChanged, self.loop.toggled, self.header.currentIndexChanged, self.animations.itemChanged):
            signal.connect(self._update)
        self._update()

    # --- Results -----------------------------------------------------------------------

    def keyframes(self, animation: int | None = None) -> int | None:
        """Keyframes to sample from one of the file's animations; None keeps the file's own."""
        mode = self.mode.currentData()
        if mode == 'export' and self.scene is not None and animation is not None:
            return aio.exported_keyframes(self.scene.animations[animation])
        return self.count.value() if mode == 'count' else None

    def _fixed_count(self) -> int | None:
        """A keyframe count the user set; otherwise keyframes are added where a step is too large."""
        return self.count.value() if self.mode.currentData() == 'count' else None

    def rebuild_samples(self, animation: int) -> ClipSamples:
        """One of the file's animations for a rebuilt model, with its frame headers."""
        assert self.scene is not None
        name = self.scene.animations[animation].name
        if self.header.currentData() == -2:
            number = aio.clip_number(name)
            if number is not None and number < len(self.clips):
                headers = ac.clip_headers(self.clips[number], self.model)
            else:  # An animation this model did not have: hold the first clip's first pose.
                headers = ac.header_template(self.model, self.clips)[None]
        else:
            headers = self.header_rows()
        return ClipSamples(name, self.samples(animation)[0], self._fixed_count(), self.loop.isChecked(), headers)

    def header_rows(self) -> np.ndarray | None:
        index = self.header.currentData()
        if index is None or index < 0:
            return None
        rows = ac.clip_headers(self.clips[index], self.model)
        # A replaced clip keeps its own header motion; another clip lends its first pose.
        return rows if index == self.replace else rows[:1]

    def chosen_animations(self) -> list[int]:
        return [int(self.animations.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.animations.count())
                if self.animations.item(i).checkState() == Qt.CheckState.Checked]

    def samples(self, animation: int) -> tuple[np.ndarray, dict[int, np.ndarray]]:
        assert self.scene is not None
        times = aio.sample_times(self.scene.animations[animation], self.keyframes(animation))
        return self.scene.sample(animation, times), self.scene.group_joints(animation, times)

    def _clip(self) -> bytes:
        if self.scene is not None:
            samples, joints = self.samples(int(self.animation.currentData()))
            match = aio.match_groups(self.model, self.scene.rest(), samples, joints, self.scene.group_joint_rest())
        else:
            if self.sequence is None or getattr(self, '_sequence_step', None) != self.step.value():
                self.sequence = aio.read_obj_sequence(self.sequence_paths, step=self.step.value())
                self._sequence_step = self.step.value()
            match = aio.match_groups(self.model, None, self.sequence)
        self.warnings = match.warnings
        return aio.build_clip(self.model, match.samples, self._fixed_count(), loop=self.loop.isChecked(), headers=self.header_rows())

    def _update(self, *_: object) -> None:
        self.count.setEnabled(self.mode.currentData() == 'count')
        if self.rebuild_mode:
            chosen = self.chosen_animations()
            self.ok.setEnabled(bool(chosen))
            assert self.scene is not None
            self.summary.setText(f'{len(chosen)} clip(s) from {self.scene.row_count} mesh vertices. Materials must keep their '
                                 'batch_N names. Vertices that move together from the same place become one vertex group '
                                 f'(the game allows {ac.MAX_GROUPS}). All of the model\'s clips are replaced.')
            return
        try:
            self.clip = self._clip()
            frames = ac.frame_count(self.clip)
            text = (f'{frames} keyframes · {self.model.animated_count} vertex groups · {len(self.clip):,} bytes, '
                    f'{ac.clip_memory(self.clip):,} B when the model loads.')
            if self.replace is not None:
                before = ac.frame_count(self.clips[self.replace])
                if before != frames:
                    text += f' The replaced clip has {before} keyframes, so at the same speed this plays {frames - 1}/{before - 1} as long.'
            self.summary.setText(text + ''.join(f'\n{w}' for w in self.warnings))
            self.ok.setEnabled(True)
        except (ValueError, OSError) as error:
            self.clip = None
            self.summary.setText(f'Cannot use this yet: {error}')
            self.ok.setEnabled(False)

    def _accept(self) -> None:
        if self.rebuild_mode or self.clip is not None:
            self.accept()
