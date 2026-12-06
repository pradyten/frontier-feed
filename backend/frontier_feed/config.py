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


def arxiv_field(categories: list[str], cfg: dict) -> str:
    """Field for an arXiv paper from its primary category (longest matching prefix)."""
    if not categories:
        return "Other"
    cat = categories[0]
    best, best_len = "Other", -1
    for prefix, fld in cfg["arxiv_field_map"].items():
        if cat.startswith(prefix) and len(prefix) > best_len:
            best, best_len = fld, len(prefix)
    return best
