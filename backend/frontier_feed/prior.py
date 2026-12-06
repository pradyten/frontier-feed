"""Stage 6: prior score = triage composite + capped signal bonus - hype penalty.

All weights live in config/pipeline.yaml (architecture brief component 5).
"""

from __future__ import annotations

from .models import Candidate
from .triage import TriageResult


def composite(t: TriageResult, cfg: dict) -> float:
    w = cfg["triage"]["weights"]
    total = sum(w.values())
    return sum(w[k] * getattr(t, k) for k in w) / total


def signal_bonus(c: Candidate, cfg: dict) -> float:
    """Requirements §4: outlets covering one announcement count as one signal, so the bonus is
    the strongest tier's, not a sum over outlets; then capped (§7, capped signals)."""
    tb = {int(k): v for k, v in cfg["signals"]["tier_bonus"].items()}
    best = max((tb.get(s.tier, 0.0) for s in c.signals), default=0.0)
    return min(best, cfg["signals"]["cap"])


def rejected(t: TriageResult, cfg: dict) -> str | None:
    """Triage reject reason, or None when the item qualifies."""
    if t.junk:
        return "junk:" + (t.junk_reason or "other")
    if not t.in_scope:
        return "out_of_scope"
    if composite(t, cfg) < cfg["triage"]["reject_below"]:
        return "below_threshold"
    return None


def prior_score(c: Candidate, t: TriageResult, cfg: dict) -> float:
    s = composite(t, cfg) + signal_bonus(c, cfg)
    if t.hype:
        s -= cfg["triage"]["hype_penalty"]
    return round(s, 3)
