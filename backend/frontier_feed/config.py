"""Load config/pipeline.yaml. Paths are relative to the repo root."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = ROOT / "config" / "pipeline.yaml"
PROMPTS = ROOT / "prompts"
DATA = ROOT / "data"          # gitignored: caches, run outputs


@lru_cache
def load(path: Path = CONFIG_FILE) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))

