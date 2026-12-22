"""Shared pytest setup."""
from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest

# pyproject.toml sets --basetemp=artifacts/pytest; pytest needs the parent folder.
(Path(__file__).resolve().parents[1] / 'artifacts').mkdir(exist_ok=True)

ROOT = Path(__file__).resolve().parents[1]


def _skip_without_rom(error: BaseException) -> None:
    """Many tests open the ROM directly; without one they are skipped, not failed."""
    missing_rom = isinstance(error, StopIteration) or (
        isinstance(error, FileNotFoundError) and str(error.filename or '').lower().endswith('.z64'))
    if missing_rom and not any(ROOT.glob('*.z64')):
        pytest.skip('No original ROM in the project folder')


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup() -> Generator[None, object, object]:
    try:
        return (yield)
    except (StopIteration, FileNotFoundError) as error:
        _skip_without_rom(error)
        raise


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call() -> Generator[None, object, object]:
    try:
        return (yield)
    except (StopIteration, FileNotFoundError) as error:
        _skip_without_rom(error)
        raise
