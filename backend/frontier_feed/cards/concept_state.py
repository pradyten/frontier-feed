"""Live concept state for the card writer (requirements §7, reader model).

M1 keeps the state on the phone and syncs it; until then a local stub file stands in:
config/concept_state.local.yaml (gitignored: it describes what the reader knows), shaped like
config/concept_state.example.yaml. A concept not in the file is *new*: the state starts empty, so
everything is explained in full at first.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from ..config import ROOT

LOCAL = ROOT / "config" / "concept_state.local.yaml"
EXAMPLE = ROOT / "config" / "concept_state.example.yaml"
STATES = ("new", "learning", "familiar")
# What the writer is told per state (requirements §5, concepts).
INSTRUCTION = {"new": "full", "learning": "reminder", "familiar": "skip"}


def _key(name: str) -> str:
    return " ".join(name.lower().replace("-", " ").split())


def load(path: Path | None = None) -> dict:
    """{"concepts": {normalised name: state}, "field_summary": {field: text}}."""
    path = path or (LOCAL if LOCAL.exists() else None)
    raw = (yaml.safe_load(path.read_text(encoding="utf-8")) if path else None) or {}
    concepts = {}
    for name, state in (raw.get("concepts") or {}).items():
        if state not in STATES:
            raise ValueError(f"concept state for {name!r} must be one of {STATES}, got {state!r}")
        concepts[_key(name)] = state
    return {"concepts": concepts, "field_summary": raw.get("field_summary") or {}}


def statuses(concepts: list[str], state: dict) -> dict:
    """{concept: full | reminder | skip} for the concepts the writer plans to use."""
    return {c: INSTRUCTION[state["concepts"].get(_key(c), "new")] for c in concepts}


def status_block(concepts: list[str], state: dict) -> str:
    st = statuses(concepts, state)
    return "\n".join(f"- {c}: {s}" for c, s in st.items()) or "(no concepts listed)"


def field_summary(field: str, state: dict) -> str:
    """The nightly per-field summary (requirements §7); empty until there is reading."""
    return (state["field_summary"].get(field) or "").strip() or "(nothing recorded yet)"
