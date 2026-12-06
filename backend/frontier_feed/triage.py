"""Stage 5: Haiku triage on abstracts plus related papers, via the Message Batches API.

Structured output (output_config.format, JSON schema) so every answer parses. Results are keyed by
custom_id, never by position. Items missing from the results are retried once in a new batch.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

from .config import PROMPTS
from .models import TIER_NAMES, Candidate

log = logging.getLogger(__name__)

JUNK_REASONS = ["none", "incremental", "salami", "paper_mill", "predatory_venue", "ai_filler",
                "press_without_paper", "not_research", "other"]
ITEM_TYPES = ["frontier", "review", "other"]
SCORES = ["idea_clarity", "surprise", "consequence", "substance"]


def schema(fields: list[str]) -> dict:
    score = {"type": "integer", "enum": [1, 2, 3, 4, 5]}
    props = {
        "field": {"type": "string", "enum": fields},
        "subfield": {"type": "string"},
        "item_type": {"type": "string", "enum": ITEM_TYPES},
        **{s: score for s in SCORES},
        "hype": {"type": "boolean"},
        "junk": {"type": "boolean"},
        "junk_reason": {"type": "string", "enum": JUNK_REASONS},
        "in_scope": {"type": "boolean"},
        "summary": {"type": "string"},
    }
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}


@dataclass
class TriageResult:
    field: str
    subfield: str
    item_type: str
    idea_clarity: int
    surprise: int
    consequence: int
    substance: int
    hype: bool
    junk: bool
    junk_reason: str
    in_scope: bool
    summary: str
    usage: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, text: str, usage: dict | None = None) -> "TriageResult":
        d = json.loads(text)
        for s in SCORES:
            d[s] = int(d[s])
            if not 1 <= d[s] <= 5:
                raise ValueError(f"{s} out of range: {d[s]}")
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k != "usage"}, usage=usage or {})


def system_prompt() -> str:
    return (PROMPTS / "triage_v1.txt").read_text(encoding="utf-8")


def user_message(c: Candidate, related: list[dict], max_related: int,
                 include_related: bool = True) -> str:
    """The per-paper input. Related papers: title plus the first sentence of the abstract.
    include_related=False drops the section entirely (the #33 with/without comparison)."""
    lines = [f"Title: {c.title}"]
    src = []
    if c.venue:
        src.append(c.venue)
    if c.categories:
        src.append("arXiv " + ", ".join(c.categories[:4]))
    tiers = sorted({TIER_NAMES[s.tier] for s in c.signals})
    if tiers:
        src.append("curation signals: " + ", ".join(tiers))
    if src:
        lines.append("Source: " + "; ".join(src))
    if c.work_type:
        lines.append(f"Type: {c.work_type}")
    lines.append("Abstract: " + (_clean(c.abstract) if c.abstract else "(missing)"))
    if not include_related:
        return "\n".join(lines)
    rel = [r for r in related if r.get("title")][:max_related]
    if rel:
        lines.append("Related papers:")
        for r in rel:
            first = _first_sentence(r.get("abstract") or "")
            lines.append(f"- {r['title']}" + (f": {first}" if first else ""))
    else:
        lines.append("Related papers: (none found)")
    return "\n".join(lines)


def build_requests(items: dict[str, tuple[Candidate, list[dict]]], cfg: dict,
                   include_related: bool = True) -> list[dict]:
    tcfg = cfg["triage"]
    sys_p = system_prompt()
    fmt = {"format": {"type": "json_schema", "schema": schema(cfg["fields"])},
           "effort": tcfg["effort"]}
    return [{
        "custom_id": cid,
        "params": {
            "model": tcfg["model"],
            "max_tokens": tcfg["max_tokens"],
            "system": sys_p,
            "output_config": fmt,
            "messages": [{"role": "user",
                          "content": user_message(c, rel, tcfg["related_papers"], include_related)}],
        },
    } for cid, (c, rel) in items.items()]


def submit(client, requests: list[dict]) -> str:
    return client.messages.batches.create(requests=requests).id


def wait(client, batch_id: str, poll_s: int = 30) -> None:
    while True:
        b = client.messages.batches.retrieve(batch_id)
        if b.processing_status == "ended":
            return
        log.info("batch %s: %s, processing %d", batch_id[-6:], b.processing_status,
                 b.request_counts.processing)
        time.sleep(poll_s)


def stream_results(client, batch_id: str):
    """Yields (custom_id, text|None, usage, error|None) one result at a time (results are streamed
    from the API, so nothing is held in memory)."""
    for r in client.messages.batches.results(batch_id):
        res = r.result
        if res.type == "succeeded":
            msg = res.message
            text = next((blk.text for blk in msg.content if blk.type == "text"), None)
            usage = {"input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens}
            err = None if msg.stop_reason != "max_tokens" else "max_tokens"
            yield r.custom_id, text, usage, err
        else:
            yield r.custom_id, None, {}, res.type


def cost(usage: dict, model: str, cfg: dict) -> float:
    p = cfg["prices"][model]
    return (usage.get("input_tokens", 0) * p["input"] + usage.get("output_tokens", 0) * p["output"]) / 1e6


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _first_sentence(s: str, limit: int = 220) -> str:
    s = _clean(s)
    m = re.match(r"(.+?[.!?])(\s|$)", s)
    s = m.group(1) if m else s
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0] + "…"
