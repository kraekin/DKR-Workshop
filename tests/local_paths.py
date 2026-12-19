"""Optional local test inputs, configurable without editing tests.

DKR_DECOMP   Diddy Kong Racing decompilation checkout (default: research/Diddy-Kong-Racing).
DKR_SAMPLES  Folder of personal sample assets (default: artifacts/samples).
Tests that need an absent input skip instead of failing.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DECOMP = Path(os.environ.get('DKR_DECOMP', ROOT / 'research/Diddy-Kong-Racing'))
SAMPLES = Path(os.environ.get('DKR_SAMPLES', ROOT / 'artifacts/samples'))
