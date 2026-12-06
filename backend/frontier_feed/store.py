"""Small JSON persistence for run state (data/, gitignored). Candidates round-trip via dicts."""

from __future__ import annotations

import dataclasses
import json
from datetime import date
from pathlib import Path

from .models import Candidate, Signal


def _default(o):
    if isinstance(o, date):
        return o.isoformat()
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    raise TypeError(type(o))


def dump(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, default=_default, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _d(s):
    return date.fromisoformat(s) if s else None


def candidate_from_dict(d: dict) -> Candidate:
    d = dict(d)
    d["published"] = _d(d.get("published"))
    d["signals"] = [Signal(**{**s, "seen": _d(s.get("seen"))}) for s in d.get("signals", [])]
    return Candidate(**d)


def append_spend(path: Path, issue: int, usd: float, what: str) -> float:
    """Append to the gitignored development spend log; returns the running total."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"date": date.today().isoformat(), "issue": issue, "usd": round(usd, 4),
                            "what": what}) + "\n")
    return sum(json.loads(l)["usd"] for l in path.read_text(encoding="utf-8").splitlines() if l.strip())
