"""Spike S5 (#35): day-0 judge setups, the triage baseline, the memorisation probe, and the
ICLR 2027 reader.

Setups (plan §3, one change at a time):
  J1  single score, authors and affiliations shown (S4 baseline)
  J2  single score, authors hidden
  J3  mean of k = 1..5 runs (J2's run plus 4 more; the k curve by subsampling)
  J4  within-field pairwise, ~10 opponents per paper, both orders, Bradley-Terry fit
  venue  J3 with the journal name shown (space and quantum only): the ablation
The judge never sees the venue otherwise: "journal article" / "arXiv preprint" / "preprint".

OpenReview API v2 (checked 2026-12-16 in openreview-py 2.11.0, MIT, client source, and
docs.openreview.net): base https://api2.openreview.net; POST /login {id, password} returns
{token}; GET /notes with invitation, details=replies, limit <= 1000, offset; the response is
{"notes": [...]}; note content values sit under ["value"]; reviews are replies whose invitation
ends in /-/Official_Review. The API serves notes only to logged-in requests, even public ones.
"""

from __future__ import annotations

import hashlib
import logging
import os
import random
import re
from collections import defaultdict

from frontier_feed import junk, triage
from frontier_feed.judge_day0 import schema_pair, schema_score
from frontier_feed.triage import _clean

from . import s5_stats as st

log = logging.getLogger("s5.judge")
HIDDEN_TITLE = "[hidden]"


def rid(*parts) -> str:
    """custom_id: ^[a-zA-Z0-9_-]{1,64}$ (Batch API)."""
    return parts[0] + "_" + hashlib.sha1(":".join(map(str, parts)).encode()).hexdigest()[:40]


# ---- paper text -----------------------------------------------------------------------------------
def source_line(item: dict, show_venue: bool) -> str:
    kind = item.get("source_kind")
    if kind == "arxiv":
        cats = ", ".join((item.get("categories") or [])[:3])
        return "arXiv preprint" + (f" ({cats})" if cats else "")
    if kind == "journal":
        return (item.get("venue") or "journal article") if show_venue else "journal article"
    return "preprint"


def paper_text(item: dict, show_authors: bool = False, show_venue: bool = False) -> str:
    lines = [f"Title: {_clean(item['title'])}", f"Source: {source_line(item, show_venue)}"]
    if show_authors:
        names = []
        for a in item.get("authors") or []:
            aff = "; ".join(a.get("affiliations") or [])
            names.append(a["name"] + (f" ({aff})" if aff else ""))
        lines.append("Authors: " + (", ".join(names) if names else "(not available)"))
    lines.append(f"Abstract: {_clean(item.get('abstract') or '')}")
    return "\n".join(lines)


def _req(custom_id: str, model: str, s5: dict, system: str, content: str, schema: dict, max_tokens=None) -> dict:
    j = s5["judge"]
    max_tokens = max_tokens or (j.get("max_tokens_by_model") or {}).get(model) or j["max_tokens"]
    params = {"model": model, "max_tokens": max_tokens, "system": system,
              "output_config": {"format": {"type": "json_schema", "schema": schema}, "effort": j["effort"]},
              "messages": [{"role": "user", "content": content}]}
    thinking = (j.get("thinking") or {}).get(model)
    if thinking:
        params["thinking"] = dict(thinking)      # e.g. Sonnet 5.5: between_tools (no up-front thinking)
    return {"custom_id": custom_id, "params": params}


# ---- judge requests -------------------------------------------------------------------------------
def score_requests(items: list[dict], setup: str, s5: dict, system: str, model: str | None = None) -> tuple[list[dict], dict]:
    """(requests, {custom_id: (setup, jid, run)})."""
    j = s5["judge"]
    model = model or j["model"]
    show_authors = setup == "J1"
    show_venue = setup == "venue"
    if setup in ("J1", "J2"):
        runs = [0]
    elif setup == "J3":
        runs = list(range(1, j["k_max"]))
    elif setup == "venue":
        runs = list(range(j["venue_ablation"]["k"]))
        items = [it for it in items if it["group"] in j["venue_ablation"]["groups"]]
    else:
        raise ValueError(setup)
    text_setup = "J2" if setup == "J3" else setup      # J3's runs repeat J2's exact request
    label = text_setup if model == j["model"] else f"{text_setup}@{model}"
    reqs, index = [], {}
    for it in items:
        content = "Judge this paper.\n\n" + paper_text(it, show_authors, show_venue)
        for r in runs:
            cid = rid(text_setup, it["jid"], r, model)
            index[cid] = (label, it["jid"], r)
            reqs.append(_req(cid, model, s5, system, content, schema_score()))
    return reqs, index


def pair_plan(items: list[dict], opponents: int, seed: int) -> list[tuple[str, str]]:
    """Unordered pairs within each (group, target): opponents/2 rounds of a random cycle, so each
    paper meets ~`opponents` others."""
    by = defaultdict(list)
    for it in items:
        by[(it["group"], it["target"])].append(it["jid"])
    pairs = set()
    for key, ids in sorted(by.items()):
        if len(ids) < 2:
            continue
        rnd = random.Random(f"{seed}:{key}")
        for _ in range(max(1, opponents // 2)):
            order = sorted(ids)
            rnd.shuffle(order)
            for i in range(len(order)):
                a, b = order[i], order[(i + 1) % len(order)]
                if a != b:
                    pairs.add(tuple(sorted((a, b))))
    return sorted(pairs)


def pair_requests(items: list[dict], s5: dict, system: str, seed: int, model: str | None = None):
    j = s5["judge"]
    model = model or j["model"]
    by_id = {it["jid"]: it for it in items}
    reqs, index = [], {}
    for a, b in pair_plan(items, j["pairs_per_paper"], seed):
        for x, y in ((a, b), (b, a)):                       # both orders
            cid = rid("J4", x, y, model)
            index[cid] = ("J4" if model == j["model"] else f"J4@{model}", x, y)
            content = ("Which paper is more interesting?\n\nPaper A\n" + paper_text(by_id[x])
                       + "\n\nPaper B\n" + paper_text(by_id[y]))
            reqs.append(_req(cid, model, s5, system, content, schema_pair()))
    return reqs, index


def collect_scores(results: dict, index: dict) -> dict[str, dict[str, dict[int, float]]]:
    """{setup: {jid: {run: score}}} from parsed results."""
    out = defaultdict(lambda: defaultdict(dict))
    for cid, res in results.items():
        if cid in index and not index[cid][0].startswith("J4") and "score" in res:
            setup, jid, run = index[cid]
            out[setup][jid][run] = float(res["score"])
    return out


def collect_pairs(results: dict, index: dict) -> tuple[list[tuple[str, str]], float | None]:
    """((winner, loser) list, share of answers that were "A" — position bias)."""
    comps, a_share = [], []
    for cid, res in results.items():
        if cid in index and index[cid][0] == "J4" and res.get("better") in ("A", "B"):   # Haiku pairs only
            _, x, y = index[cid]
            comps.append((x, y) if res["better"] == "A" else (y, x))
            a_share.append(res["better"] == "A")
    return comps, (sum(a_share) / len(a_share) if a_share else None)


def k_curve(runs: dict[str, dict[int, float]], positives: set[str], k_max: int, subsamples: int, seed: int) -> dict[int, float | None]:
    """AUC of the mean of k runs, averaged over random k-subsets of each paper's runs."""
    rnd = random.Random(seed)
    curve = {}
    for k in range(1, k_max + 1):
        vals = []
        for _ in range(subsamples):
            sc = {}
            for jid, rr in runs.items():
                keys = sorted(rr)
                if len(keys) < k:
                    continue
                pick = rnd.sample(keys, k)
                sc[jid] = sum(rr[p] for p in pick) / k
            a = st.auc(sc, positives & set(sc))
            if a is not None:
                vals.append(a)
        curve[k] = sum(vals) / len(vals) if vals else None
    return curve


# ---- triage baseline and junk filter ----------------------------------------------------------------
def triage_requests(recs: list[dict], cfg: dict, hide_title: bool) -> list[dict]:
    """triage_v1 on the abstract only (no related papers), authors never shown; title and venue
    hidden when hide_title (C1: contamination control). Field enum = the active groups."""
    from frontier_feed import store
    tc = cfg["triage"]
    sys_p = triage.system_prompt()
    fmt = {"format": {"type": "json_schema", "schema": triage.schema(sorted(cfg["fields"]["active"]))},
           "effort": tc["effort"]}
    out = []
    for r in recs:
        c = store.candidate_from_dict(r["c"])
        if hide_title:
            c.title = HIDDEN_TITLE
            c.venue = ""                                 # a journal name would leak prestige too
        c.signals = []                                   # curation signals would leak the outcome
        out.append({"custom_id": rid("T", c.key), "params": {
            "model": tc["model"], "max_tokens": tc["max_tokens"], "system": sys_p, "output_config": fmt,
            "messages": [{"role": "user", "content": triage.user_message(c, [], 0, include_related=False)}]}})
    return out


def triage_composite(res: dict, cfg: dict) -> float | None:
    w = cfg["triage"]["weights"]
    try:
        return sum(float(res[k]) * w[k] for k in w)
    except (KeyError, TypeError, ValueError):
        return None


def junk_requests(recs: list[dict], cfg: dict) -> list[dict]:
    from frontier_feed import store
    items = {}
    for r in recs:
        c = store.candidate_from_dict(r["c"])
        items[rid("F", c.key)] = c
    return junk.build_requests(items, cfg)


# ---- memorisation probe ------------------------------------------------------------------------------
def probe_schema() -> dict:
    props = {"title": {"type": "string"}, "first_author": {"type": "string"}}
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def probe_requests(recs: list[dict], s5: dict, system: str) -> list[dict]:
    out = []
    for r in recs:
        content = "Abstract: " + _clean(r["c"].get("abstract") or "")
        out.append(_req(rid("P", r["c"]["arxiv_id"] or r["c"].get("doi")), s5["judge"]["model"], s5, system,
                        content, probe_schema()))
    return out


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (s or "").lower()))


def recalled(res: dict, title: str, first_author: str, min_jaccard: float) -> bool:
    """The model named the paper: title words overlap >= min_jaccard, or the first author's
    surname matches (and the answer isn't "unknown")."""
    t = (res.get("title") or "").strip().lower()
    a = (res.get("first_author") or "").strip().lower()
    hit_t = t not in ("", "unknown") and (st.jaccard(_words(t), _words(title)) or 0) >= min_jaccard
    sur = (first_author or "").strip().split(" ")[-1].lower() if first_author else ""
    hit_a = a not in ("", "unknown") and bool(sur) and sur in _words(a)
    return hit_t or hit_a


# ---- OpenReview (ICLR 2027) ----------------------------------------------------------------------
def _v(content: dict, key: str):
    x = (content or {}).get(key)
    return x.get("value") if isinstance(x, dict) else x


def parse_rating(v) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)", str(v or ""))
    return float(m.group(1)) if m else None


def parse_submission(note: dict, ic: dict) -> dict | None:
    """One submission with its reviews' ratings and decision; None for withdrawn or desk-rejected."""
    c = note.get("content") or {}
    venueid = str(_v(c, "venueid") or "")
    if re.search(r"withdrawn|desk_rejected", venueid, re.I):
        return None
    reps = ((note.get("details") or {}).get("replies") or (note.get("details") or {}).get("directReplies") or [])
    ratings, decision = [], None
    for r in reps:
        invs = r.get("invitations") or ([r["invitation"]] if r.get("invitation") else [])
        if any(i.endswith(ic["review_suffix"]) for i in invs):
            x = parse_rating(_v(r.get("content"), ic["rating_field"]))
            if x is not None:
                ratings.append(x)
        elif any(i.endswith(ic["decision_suffix"]) for i in invs):
            decision = str(_v(r.get("content"), "decision") or "")
    area = str(_v(c, "primary_area") or "")
    group = "robotics" if any(a in area.lower() for a in ic["robotics_areas"]) else "ai_ml"
    return {"jid": "or_" + str(note.get("id")), "number": note.get("number"),
            "title": str(_v(c, "title") or ""), "abstract": str(_v(c, "abstract") or ""),
            "authors": [], "source_kind": "iclr", "group": group, "target": "iclr",
            "ratings": ratings, "decision": decision or str(_v(c, "venue") or ""), "venueid": venueid}


class OpenReview:
    def __init__(self, http, ic: dict):
        self.http, self.ic = http, ic
        self.headers = {}

    def login(self) -> bool:
        user, pw = os.environ.get("OPENREVIEW_USERNAME"), os.environ.get("OPENREVIEW_PASSWORD")
        if not (user and pw):
            return False
        res = self.http.post(self.ic["baseurl"] + "/login", json_body={"id": user, "password": pw},
                             expect_json=True, cache=False)
        if res.get("mfaPending"):
            raise RuntimeError("OpenReview account needs MFA; use an account without it or log in by token")
        self.headers = {"Authorization": "Bearer " + str(res["token"])}
        return True

    def notes(self, limit: int | None = None):
        offset = 0
        while True:
            n = limit or self.ic["page_size"]
            res = self.http.get(self.ic["baseurl"] + "/notes", headers=self.headers, expect_json=True,
                                params={"invitation": self.ic["submission_invitation"], "details": "replies",
                                        "limit": n, "offset": offset})
            notes = res.get("notes") or []
            yield from notes
            if limit or len(notes) < n:
                return
            offset += n


def iclr_targets(subs: list[dict], ic: dict, seed: int) -> list[dict]:
    """Positives: top `top_share` by mean rating within field (>= min_reviews); second cut: decision
    names an oral or spotlight. Negatives: other submissions of the field, sampled."""
    out = []
    for g in sorted({s["group"] for s in subs}):
        rated = {s["jid"]: sum(s["ratings"]) / len(s["ratings"]) for s in subs
                 if s["group"] == g and len(s["ratings"]) >= ic["min_reviews"]}
        top = st.outcome_top(rated, ic["top_share"])
        by = {s["jid"]: s for s in subs}
        pos = sorted(top)
        random.Random(f"{seed}:iclr:{g}").shuffle(pos)
        pos = pos[: ic["max_positives"].get(g, len(pos))]
        neg = sorted(set(rated) - top)
        random.Random(f"{seed}:iclrneg:{g}").shuffle(neg)
        neg = neg[: ic["negatives_per_positive"] * len(pos)]
        for jid in pos + neg:
            it = dict(by[jid])
            it["positive"] = jid in top
            it["positive_cut2"] = any(w in (it["decision"] or "").lower() for w in ic["second_cut"])
            it["mean_rating"] = rated[jid]
            out.append(it)
    return out
