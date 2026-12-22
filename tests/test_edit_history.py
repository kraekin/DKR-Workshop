"""Every kind of recorded change can be undone, redone and focused. Needs no ROM."""
from __future__ import annotations

from dataclasses import is_dataclass
from types import SimpleNamespace

import pytest

from src.core import edit_changes
from src.core.edit_common import EditError
from src.core.edit_history import CHANGE_TYPES, focus_change, install_change
from src.core.object_structure import StructureChange
from src.core.rom import AssetType


def test_every_change_record_has_a_history_entry() -> None:
    records = {value for name, value in vars(edit_changes).items() if name.endswith('Change') and is_dataclass(value)}
    assert len(records) == 14
    assert set(CHANGE_TYPES) == records | {StructureChange}


def test_an_unknown_change_is_refused() -> None:
    with pytest.raises(EditError, match='Unknown history entry'):
        install_change(SimpleNamespace(), object(), undone=True)


def test_a_compound_change_runs_backwards_when_undone_and_leads_with_its_first_change() -> None:
    calls: list[tuple[object, bytes]] = []
    session = SimpleNamespace(_install_asset=lambda key, raw: calls.append((key, raw)))
    first, second = (edit_changes.AssetChange((AssetType.OBJECT_MODELS, i), b'old', b'new', 'x') for i in (1, 2))
    change = edit_changes.CompoundChange((first, second), 'x')
    install_change(session, change, undone=True)
    install_change(session, change, undone=False)
    assert calls == [(second.key, b'old'), (first.key, b'old'), (first.key, b'new'), (second.key, b'new')]
    assert focus_change(session, change, undone=True) is None
    assert session.last_asset_key == first.key and session.last_keys == () and session.last_maps_changed
