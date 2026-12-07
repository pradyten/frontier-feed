"""Stage 5: the junk filter (requirements section 8 step 5; DECISIONS 2026-12-05 and 2026-12-06).

Haiku on the abstract with a short prompt (prompts/junk_v1.txt) and no related papers (#33). It drops
the clearly trivial, untestable, off-scope and non-research, and flags hype. It never assigns a field:
the group comes from metadata (groups.py) and is only passed in, with the group's scope check.
Abstract-less papers are dropped before it, for free.

Requests go through the Message Batches API with structured output, keyed by custom_id (the same
plumbing as triage.py, reused).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from . import groups
from .config import PROMPTS
from .models import Candidate
from .triage import _clean

ITEM_TYPES = ["frontier", "review", "other"]
JUNK_REASONS = ["none", "incremental", "salami", "paper_mill", "ai_filler", "not_research",
                "untestable", "other"]


def schema() -> dict:
    props = {
        "item_type": {"type": "string", "enum": ITEM_TYPES},
        "in_scope": {"type": "boolean"},
        "junk_reason": {"type": "string", "enum": JUNK_REASONS},
        "hype": {"type": "boolean"},
    }
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


@dataclass
class Verdict:
    item_type: str
    in_scope: bool
    junk_reason: str
    hype: bool

    @property
    def keep(self) -> bool:
        return self.in_scope and self.junk_reason == "none" and self.item_type != "other"

    @property
    def drop_reason(self) -> str | None:
        if self.keep:
            return None
        if self.junk_reason != "none":
            return "junk:" + self.junk_reason
        if not self.in_scope:
            return "out_of_scope"
        return "not_research"

    @classmethod
    def from_json(cls, text: str) -> "Verdict":
        d = json.loads(text)
        v = cls(str(d["item_type"]), bool(d["in_scope"]), str(d["junk_reason"]), bool(d["hype"]))
        if v.item_type not in ITEM_TYPES or v.junk_reason not in JUNK_REASONS:
            raise ValueError("value outside the schema")
        return v


def free_drop_reason(c: Candidate, cfg: dict) -> str | None:
    """Drops that need no model call."""
    if cfg["junk_filter"].get("drop_without_abstract", True) and len(_clean(c.abstract or "")) < 40:
        return "no_abstract"
    return None


def system_prompt(cfg: dict) -> str:
    return (PROMPTS / cfg["junk_filter"]["prompt"]).read_text(encoding="utf-8")


def user_message(c: Candidate, cfg: dict) -> str:
    """Title, source, group (with its scope check when it has one) and abstract. No authors."""
    lines = [f"Title: {_clean(c.title)}"]
    src = []
    if c.venue:
        src.append(c.venue)
    if c.categories:
        src.append("arXiv " + ", ".join(c.categories[:4]))
    if src:
        lines.append("Source: " + "; ".join(src))
    if c.work_type:
        lines.append(f"Type: {c.work_type}")
    lines.append(f"Group: {groups.name(c.group, cfg)}")
    check = groups.scope_check(c.group, cfg)
    lines.append("Scope check: " + (" ".join(check.split()) if check else "(none for this group)"))
    lines.append("Abstract: " + _clean(c.abstract))
    return "\n".join(lines)


def build_requests(items: dict[str, Candidate], cfg: dict) -> list[dict]:
    j = cfg["junk_filter"]
    sys_p = system_prompt(cfg)
    fmt = {"format": {"type": "json_schema", "schema": schema()}, "effort": j["effort"]}
    return [{
        "custom_id": cid,
        "params": {"model": j["model"], "max_tokens": j["max_tokens"], "system": sys_p,
                   "output_config": fmt,
                   "messages": [{"role": "user", "content": user_message(c, cfg)}]},
    } for cid, c in items.items()]
