"""Day-0 judge (requirements §8 step 6; plan §1 step 6; #55). Built, and OFF until S5 (#35).

On a short-list per group, with authors and affiliations hidden (the request carries title, source
and abstract only), k independent judgements are averaged and the top of the short-list is
compared in pairs, both orders, all in one batch. Papers whose combined score clears
`judge_day0.bar` become fresh picks (why_picked "day0_judge").

S5 sets k, the short-list size, the bar and the prompt; until `judge_day0.enabled` is true and a
bar is set, the stage finishes at once and picks nothing. The short-list rule here (papers with any
signal first, then a seeded shuffle) is a placeholder for S5's.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter, defaultdict
from datetime import date

from . import triage
from .config import PROMPTS
from .jobstate import JobState, add_spend, iso
from .triage import _clean


def schema_score() -> dict:
    props = {"score": {"type": "integer", "enum": list(range(1, 11))}}
    return {"type": "object", "properties": props, "required": ["score"], "additionalProperties": False}


def schema_pair() -> dict:
    props = {"better": {"type": "string", "enum": ["A", "B"]}}
    return {"type": "object", "properties": props, "required": ["better"], "additionalProperties": False}


def paper_text(d: dict) -> str:
    """Title, source and abstract. Never authors or affiliations."""
    src = d.get("venue") or ("arXiv " + ", ".join(d.get("categories", [])[:3]) if d.get("categories") else "")
    return f"Title: {_clean(d['title'])}\nSource: {src or 'unknown'}\nAbstract: {_clean(d.get('abstract') or '')}"


def shortlist(survivors: dict, cfg: dict, night: str) -> dict[str, list[str]]:
    """{group: [cid, ...]}: per group, papers with any signal first, then a seeded shuffle."""
    j = cfg["judge_day0"]
    by_group = defaultdict(list)
    for cid, d in sorted(survivors.items()):
        if d.get("item_type", "frontier") == "frontier":
            by_group[d["group"]].append(cid)
    out = {}
    for g, cids in by_group.items():
        rnd = random.Random(f"{night}:{g}")
        rnd.shuffle(cids)
        cids.sort(key=lambda c: not survivors[c].get("signals"))
        out[g] = cids[: j["shortlist"]]
    return out


def _rid(*parts) -> str:
    return "j" + hashlib.sha1(":".join(parts).encode()).hexdigest()[:30]


def build_requests(survivors: dict, short: dict, cfg: dict) -> tuple[list[dict], dict]:
    j = cfg["judge_day0"]
    sys_p = (PROMPTS / j["prompt"]).read_text(encoding="utf-8")
    reqs, index = [], {}

    def req(rid, content, schema):
        reqs.append({"custom_id": rid, "params": {
            "model": j["model"], "max_tokens": j["max_tokens"], "system": sys_p,
            "output_config": {"format": {"type": "json_schema", "schema": schema}, "effort": j["effort"]},
            "messages": [{"role": "user", "content": content}]}})

    for g, cids in short.items():
        for cid in cids:
            for i in range(j["k"]):
                rid = _rid("s", cid, str(i))
                index[rid] = ("score", g, cid, None)
                req(rid, "Judge this paper.\n\n" + paper_text(survivors[cid]), schema_score())
        top = cids[: j["pairwise_top"]]
        for a in top:
            for b in top:
                if a != b:
                    rid = _rid("p", a, b)
                    index[rid] = ("pair", g, a, b)
                    req(rid, "Which paper is more interesting?\n\nPaper A\n" + paper_text(survivors[a])
                        + "\n\nPaper B\n" + paper_text(survivors[b]), schema_pair())
    return reqs, index


def combine(results: dict[str, dict], index: dict, cfg: dict) -> dict[str, float]:
    """Mean score (1-10) plus the pairwise win rate scaled to the same range's top tenth."""
    scores, wins, games = defaultdict(list), Counter(), Counter()
    for rid, out in results.items():
        kind, _g, a, b = index[rid]
        if kind == "score":
            scores[a].append(out["score"])
        else:
            win = a if out["better"] == "A" else b
            wins[win] += 1
            games[a] += 1
            games[b] += 1
    return {cid: round(sum(s) / len(s) + (wins[cid] / games[cid] if games[cid] else 0.0), 3)
            for cid, s in scores.items()}


class Judge:
    """The night's day-0 judge stage."""
    name, final = "judge", False

    def __init__(self, storage, cfg: dict, client_factory=None):
        from .night import anthropic_client
        self.s, self.cfg = storage, cfg
        self.client_factory = client_factory or anthropic_client

    def _on(self) -> bool:
        j = self.cfg["judge_day0"]
        return bool(j.get("enabled")) and j.get("bar") is not None

    def start(self, night, stage, now):
        if not self._on():
            stage["counts"] = {"off": 1}
            return None
        pre = f"nights/{night['night']}/"
        survivors, _ = self.s.get_json("job", pre + "survivors.json")
        if not survivors:
            stage["counts"] = {"shortlisted": 0}
            return None
        short = shortlist(survivors, self.cfg, night["night"])
        reqs, index = build_requests(survivors, short, self.cfg)
        self.s.put_json("job", pre + "judge-index.json", index)
        stage["counts"] = {"shortlisted": sum(len(v) for v in short.values()), "requests": len(reqs)}
        return triage.submit(self.client_factory(), reqs)

    def check(self, night, stage, now):
        client = self.client_factory()
        if client.messages.batches.retrieve(stage["batch"]).processing_status != "ended":
            return False
        pre = f"nights/{night['night']}/"
        index, _ = self.s.get_json("job", pre + "judge-index.json")
        survivors, _ = self.s.get_json("job", pre + "survivors.json")
        results, usd, tin, tout = {}, 0.0, 0, 0
        for rid, text, usage, err in triage.stream_results(client, stage["batch"]):
            usd += triage.cost(usage, self.cfg["judge_day0"]["model"], self.cfg)
            tin += int(usage.get("input_tokens") or 0)
            tout += int(usage.get("output_tokens") or 0)
            if text and not err and rid in index:
                try:
                    results[rid] = json.loads(text)
                except ValueError:
                    pass
        scores = combine(results, index, self.cfg)
        picks, _ = self.s.get_json("job", pre + "picks.json")
        picks = picks or {}
        n = 0
        for cid, sc in scores.items():
            if sc >= self.cfg["judge_day0"]["bar"]:
                d = survivors[cid]
                picks[d["key"]] = {"key": d["key"], "group": d["group"], "lane": "fresh",
                                   "why_picked": {"kind": "day0_judge", "reason": "judged on day 0"},
                                   "criticism": None, "score": sc, "at": iso(now)}
                n += 1
        self.s.put_json("job", pre + "picks.json", picks)
        JobState(self.s).update_ledger(date.fromisoformat(night["night"]), lambda led: add_spend(
            led, f"{night['night']}:judge:{stage['batch']}", usd, "day0_judge", night["night"]))
        stage["counts"] = {**stage.get("counts", {}), "judged": len(scores), "picks": n, "usd": round(usd, 4),
                           "input_tokens": tin, "output_tokens": tout}
        return True
