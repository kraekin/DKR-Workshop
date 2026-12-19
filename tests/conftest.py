"""Shared pytest setup."""
from __future__ import annotations

from pathlib import Path

# pyproject.toml sets --basetemp=artifacts/pytest; pytest needs the parent folder.
(Path(__file__).resolve().parents[1] / 'artifacts').mkdir(exist_ok=True)
