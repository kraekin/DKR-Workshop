"""Recovery copies: a project's unsaved edits, kept outside the project file in case the editor stops. No Qt/OpenGL."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any

from src.core.edit_common import EditError
from src.core.rom import read_json
from src.core.rom_writer import atomic_write

if TYPE_CHECKING:
    from src.core.editing import EditSession

SUFFIX = '.dkrproj'  # A recovery copy is an ordinary project with one more record.
RECORD = 'recovery'


@dataclass(frozen=True)
class RecoveryInfo:
    path: Path
    saved: float            # Seconds since 1970.
    project: Path | None    # The project file the edits belong to, if there is one.
    rom: Path

    @property
    def name(self) -> str:
        return self.project.name if self.project is not None else 'Never saved'

    @property
    def outdated(self) -> bool:
        """The project file was written after this copy, so the copy must not replace it."""
        try:
            return self.project is not None and self.project.stat().st_mtime > self.saved
        except OSError:
            return False


def recovery_writer(session: EditSession, selected_level: int, path: Path) -> Callable[[], Path]:
    """Collects the edits now; the returned function writes them and may run in another thread."""
    session._require_idle()
    source = session.rom.source_path
    if source is None:
        raise EditError('The ROM was not opened from a file')
    document: dict[str, Any] = session.project_document(selected_level)
    document['base_rom'] = {**document['base_rom'], 'path': str(source.resolve())}
    document[RECORD] = {'saved': time.time(), 'project': str(session.project_path) if session.project_path is not None else None}
    return lambda: atomic_write(path, json.dumps(document).encode('utf-8'), source)


def read_info(path: Path) -> RecoveryInfo:
    document = read_json(path)
    record, base = document.get(RECORD), document.get('base_rom')
    if not isinstance(record, dict) or not isinstance(base, dict) or not isinstance(base.get('path'), str):
        raise EditError('This is not a recovery copy')
    saved, project = record.get('saved'), record.get('project')
    if type(saved) not in (int, float) or not isinstance(project, str | None):
        raise EditError('This recovery copy is damaged')
    return RecoveryInfo(path, float(saved), Path(project) if project else None, Path(base['path']))


def load_recovery(session_type: type[EditSession], info: RecoveryInfo, *, base_path: Path | None = None) -> EditSession:
    """The edits as an unsaved project. Saving goes to the original project file, unless that is newer."""
    session = session_type.load_project(info.path, base_path=base_path)
    session.project_path = None if info.outdated else info.project
    session._saved_signature = ''  # Nothing in a file the user knows about matches it.
    return session
