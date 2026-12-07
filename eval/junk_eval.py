"""Junk-filter eval (#54): the new prompt (prompts/junk_v1.txt) against S4's triage on the S4 week.

Non-card prompt rule (CLAUDE.md): compare with S4's triage (#28) on a sample of the S4 week
(16-22 Nov 2026) restricted to the active focus fields; report the kept rate, agreement and cost.

    cd backend
    python ../eval/junk_eval.py prepare      # OpenAlex topics for S4's papers, groups, the sample
    python ../eval/junk_eval.py submit       # one Message Batch (sample + repeats)
    python ../eval/junk_eval.py collect      # waits for the batch, stores verdicts
    python ../eval/junk_eval.py report       # counts only -> data/junk_eval/report.json

After a group's sources change (PR #63: space became astrophysics and cosmology), redraw its part
of the sample under the current config, then re-run that group only:
    python ../eval/junk_eval.py regroup --group space

A later run can re-check some groups only and keep an earlier run's verdicts for the rest:
    python ../eval/junk_eval.py submit --only pharma_health,quantum,space
    python ../eval/junk_eval.py collect --base ../data/junk_eval/run1

Inputs: data/s4/ (S4's candidates, related-paper abstract fills and triage results; gitignored).
Outputs: data/junk_eval/ (gitignored). The report holds counts and rates only; titles appear only in
disagreements_private.md, which stays local for the engineer's own reading.

Sample (seeded): per group up to SAMPLE_PER_GROUP papers from S4's triaged set, split arXiv /
journal in proportion; plus a "new lane" sample S4 never fetched (pharma-and-health journals and
medRxiv/bioRxiv preprints, #50) with no S4 verdict to compare; plus REPEATS papers sent twice to
measure how stable the verdicts are.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from frontier_feed import config as cfgmod  # noqa: E402
from frontier_feed import groups, junk, prior, store, triage  # noqa: E402
from frontier_feed.http import Http  # noqa: E402
from frontier_feed.ingest.openalex import TOPICS_SELECT, OpenAlex, _topics  # noqa: E402
from frontier_feed.models import Candidate  # noqa: E402

S4 = cfgmod.DATA / "s4"
OUT = cfgmod.DATA / "junk_eval"
SPEND_LOG = cfgmod.DATA / "dev_spend.jsonl"
ISSUE = 54
WEEK = (date(2026, 11, 16), date(2026, 11, 22))
SAMPLE_PER_GROUP = {"ai_ml": 400, "robotics": 200, "pharma_health": 200, "quantum": 150, "space": 150}
NEW_LANE = 150          # pharma-and-health journals + preprints S4 never fetched
REPEATS = 200
SEED = 54
REP = "_r"


def http() -> Http:
    return Http(cache_dir=cfgmod.DATA / "cache", min_interval={"api.openalex.org": 0.2})


def s4_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("s4", cfgmod.ROOT / "backend" / "spikes" / "s4_selection.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ---- prepare --------------------------------------------------------------------------------
def _topics_by_openalex_id(oa: OpenAlex, ids: list[str]) -> dict:
    out = {}
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        data = oa._get("/works", filter="openalex:" + "|".join(chunk), select=TOPICS_SELECT, per_page=100)
        oa.list_calls += 1
        for w in data.get("results", []):
            out[w["id"].rsplit("/", 1)[-1]] = _topics(w)
    return out


def cmd_prepare(a, cfg):
    s4 = s4_module()
    rows = {r["key"]: r for r in store.iter_jsonl(S4 / "triage.jsonl") if r["variant"] == "main" and r["ok"]}
    fills = {r["key"]: r.get("abstract_fill") for r in store.iter_jsonl(S4 / "related.jsonl") if r.get("abstract_fill")}
    cands = [store.candidate_from_dict(d) for d in store.load(S4 / "candidates.json")]
    cands = [c for c in cands if c.key in rows]
    for c in cands:
        if not c.abstract and fills.get(c.key):
            c.abstract = fills[c.key]
    oa = OpenAlex(http())
    ax = oa.topics_for_arxiv(sorted({c.arxiv_id for c in cands if c.arxiv_id}))
    by_id = _topics_by_openalex_id(oa, sorted({c.openalex_id for c in cands if c.openalex_id and not c.arxiv_id}))
    found = Counter()
    for c in cands:
        t = ax.get(c.arxiv_id) if c.arxiv_id else by_id.get(c.openalex_id)
        if t:
            c.topic_ids, c.topic_subfields = list(t[0]), list(t[1])
        found["with_topics" if t else "no_topics"] += 1
        c.group = groups.assign(c, cfg) or ""

    legacy = s4.legacy_config(cfg)
    pop = defaultdict(list)
    stats = Counter()
    for c in cands:
        lane = "arxiv" if c.arxiv_id and c.categories else "journal"
        stats[f"s4_triaged:{lane}"] += 1
        if not c.group:
            stats[f"paused:{lane}"] += 1
            continue
        if junk.free_drop_reason(c, cfg):
            stats[f"no_abstract:{c.group}"] += 1
            continue
        stats[f"active:{c.group}:{lane}"] += 1
        pop[c.group].append((lane, c))

    rnd = random.Random(SEED)
    sample = {}
    for g, items in sorted(pop.items()):
        n = min(SAMPLE_PER_GROUP.get(g, 100), len(items))
        by_lane = defaultdict(list)
        for lane, c in items:
            by_lane[lane].append(c)
        for lane, cs in sorted(by_lane.items()):
            k = round(n * len(cs) / len(items))
            for c in rnd.sample(sorted(cs, key=lambda x: x.key), min(k, len(cs))):
                t = triage.TriageResult.from_json(rows[c.key]["text"])
                sample["s" + str(len(sample))] = {
                    "kind": "s4", "lane": lane, "group": g, "key": c.key, "cand": c,
                    "s4": {"junk": t.junk, "junk_reason": t.junk_reason, "in_scope": t.in_scope,
                           "item_type": t.item_type, "hype": t.hype,
                           "qualified": prior.rejected(t, legacy) is None}}

    # new lane: pharma-and-health journals and preprints for the same week (not in S4's harvest)
    f = groups.journal_filters(cfg, *WEEK)
    new = []
    for name in ("pharma_health", "preprints"):
        for c in oa.works(f[name], max_items=400):
            c.group = groups.assign(c, cfg) or ""
            if c.group and not junk.free_drop_reason(c, cfg):
                new.append((name, c))
            else:
                stats[f"new_lane_dropped_free:{name}"] += 1
    stats.update(f"new_lane_pool:{n}" for n, _ in new)
    pre = [x for x in new if x[0] == "preprints"]
    jr = [x for x in new if x[0] != "preprints"]
    pick = pre + rnd.sample(jr, min(NEW_LANE - len(pre), len(jr))) if len(pre) < NEW_LANE else pre[:NEW_LANE]
    for name, c in pick:
        sample["n" + str(len(sample))] = {"kind": "new", "lane": "preprint" if name == "preprints" else "journal",
                                          "group": c.group, "key": c.key, "cand": c, "s4": None}
    reps = rnd.sample(sorted(sample), min(REPEATS, len(sample)))
    store.dump(OUT / "sample.json", {"sample": sample, "repeats": reps, "stats": dict(stats),
                                    "topics": dict(found), "openalex_usd": round(oa.cost_usd, 4),
                                    "openalex_list_calls": oa.list_calls})
    print(f"sample {len(sample)} (+{len(reps)} repeats); topics {dict(found)}; "
          f"OpenAlex ${oa.cost_usd:.4f} in {oa.list_calls} list calls")
    print(json.dumps(dict(sorted(stats.items())), indent=1))


def cmd_regroup(a, cfg):
    """Redraw one group's sample from S4's week under the current config; report its volume."""
    d = store.load(OUT / "sample.json")
    rows = {r["key"]: r for r in store.iter_jsonl(S4 / "triage.jsonl") if r["variant"] == "main" and r["ok"]}
    fills = {r["key"]: r.get("abstract_fill") for r in store.iter_jsonl(S4 / "related.jsonl") if r.get("abstract_fill")}
    cands = [c for c in (store.candidate_from_dict(x) for x in store.load(S4 / "candidates.json")) if c.key in rows]
    oa = OpenAlex(http())                       # cached from `prepare`: no new calls
    ax = oa.topics_for_arxiv(sorted({c.arxiv_id for c in cands if c.arxiv_id}))
    by_id = _topics_by_openalex_id(oa, sorted({c.openalex_id for c in cands if c.openalex_id and not c.arxiv_id}))
    pool, vol = [], Counter()
    for c in cands:
        if not c.abstract and fills.get(c.key):
            c.abstract = fills[c.key]
        t = ax.get(c.arxiv_id) if c.arxiv_id else by_id.get(c.openalex_id)
        if t:
            c.topic_ids, c.topic_subfields = list(t[0]), list(t[1])
        c.group = groups.assign(c, cfg) or ""
        lane = "arxiv" if c.arxiv_id and c.categories else "journal"
        if c.group == a.group:
            vol[f"{lane}:in_group"] += 1
            if junk.free_drop_reason(c, cfg):
                vol[f"{lane}:no_abstract"] += 1
            else:
                pool.append((lane, c))
    # papers already in the sample whose group changed under the current config
    moved = Counter()
    keep = {}
    for cid, v in d["sample"].items():
        c = store.candidate_from_dict(v["cand"])
        g_now = groups.assign(c, cfg) or ""
        if v["group"] == a.group or g_now == a.group:
            moved[f"{v['group'] or 'none'}->{g_now or 'none'}"] += v["group"] != g_now
            continue                                 # redrawn below
        keep[cid] = v
    rnd = random.Random(SEED + 1)
    n = min(a.n, len(pool))
    by_lane = defaultdict(list)
    for lane, c in pool:
        by_lane[lane].append(c)
    new = {}
    for lane, cs in sorted(by_lane.items()):
        for c in rnd.sample(sorted(cs, key=lambda x: x.key), min(round(n * len(cs) / len(pool)), len(cs))):
            t = triage.TriageResult.from_json(rows[c.key]["text"])
            new[f"g{a.group}{len(new)}"] = {
                "kind": "s4", "lane": lane, "group": a.group, "key": c.key, "cand": c,
                "s4": {"junk": t.junk, "junk_reason": t.junk_reason, "in_scope": t.in_scope,
                       "item_type": t.item_type, "hype": t.hype,
                       "qualified": prior.rejected(t, s4_module().legacy_config(cfg)) is None}}
    reps = [r for r in d["repeats"] if r in keep] + rnd.sample(sorted(new), min(a.repeats, len(new)))
    d["sample"] = {**keep, **new}
    d["repeats"] = reps
    d.setdefault("regrouped", {})[a.group] = {"volume_s4_week": dict(vol), "moved_in_sample": dict(moved),
                                              "drawn": len(new)}
    store.dump(OUT / "sample.json", d)
    print(json.dumps(d["regrouped"][a.group], indent=1))


def _load_sample():
    d = store.load(OUT / "sample.json")
    for v in d["sample"].values():
        v["cand"] = store.candidate_from_dict(v["cand"])
    return d


# ---- submit / collect -----------------------------------------------------------------------
def cmd_submit(a, cfg):
    import anthropic
    state = store.load(OUT / "state.json", {})
    if state.get("batch"):
        print("already submitted:", state["batch"][-6:])
        return
    d = _load_sample()
    only = set(a.only.split(",")) if a.only else None
    pick = {cid for cid, v in d["sample"].items() if not only or v["group"] in only}
    items = {cid: d["sample"][cid]["cand"] for cid in sorted(pick)}
    items.update({cid + REP: d["sample"][cid]["cand"] for cid in d["repeats"] if cid in pick})
    reqs = junk.build_requests(items, cfg)
    bid = triage.submit(anthropic.Anthropic(), reqs)
    store.dump(OUT / "state.json", {"batch": bid, "n": len(reqs), "only": sorted(only) if only else None})
    print(f"submitted {len(reqs)} requests: batch …{bid[-6:]}")


def cmd_collect(a, cfg):
    import anthropic
    state = store.load(OUT / "state.json")
    if state.get("collected"):
        print("already collected")
        return
    client = anthropic.Anthropic()
    triage.wait(client, state["batch"])
    model = cfg["junk_filter"]["model"]
    rows, usd, usage_total = [], 0.0, Counter()
    for cid, text, usage, err in triage.stream_results(client, state["batch"]):
        v = None
        if text and not err:
            try:
                v = junk.Verdict.from_json(text).__dict__
            except (ValueError, KeyError, TypeError) as e:
                err = "unparsable:" + type(e).__name__
        rows.append({"cid": cid, "verdict": v, "err": err, "usage": usage})
        usd += triage.cost(usage, model, cfg)
        usage_total.update(usage)
    if a.base:                                  # groups not re-run keep the earlier run's verdicts
        mine = {r["cid"] for r in rows}
        rows += [r for r in store.load(Path(a.base) / "verdicts.json") if r["cid"] not in mine]
        state["base"] = Path(a.base).name
    store.dump(OUT / "verdicts.json", rows)
    state.update(collected=True, usd=round(usd, 4), usage=dict(usage_total))
    store.dump(OUT / "state.json", state)
    total = store.append_spend(SPEND_LOG, ISSUE, usd, f"#54 junk-filter eval batch {state['batch'][-6:]}")
    print(f"collected {len(rows)}: ${usd:.4f}; dev spend running total ${total:.2f}")


# ---- report ---------------------------------------------------------------------------------
def _kappa(pairs) -> float | None:
    n = len(pairs)
    if not n:
        return None
    po = sum(a == b for a, b in pairs) / n
    pa = sum(a for a, _ in pairs) / n
    pb = sum(b for _, b in pairs) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return None if pe == 1 else round((po - pe) / (1 - pe), 3)


def cmd_report(a, cfg):
    d = _load_sample()
    state = store.load(OUT / "state.json")
    verdicts = {r["cid"]: r for r in store.load(OUT / "verdicts.json")}
    rep: dict = {"sample": len(d["sample"]), "repeats": len(d["repeats"]), "ingest": d["stats"],
                 "topics_found": d["topics"], "openalex_usd": d["openalex_usd"],
                 "requests": state["n"], "usd": state["usd"], "usage": state["usage"]}
    errs = Counter(r["err"] for r in verdicts.values() if r["err"] or not r["verdict"])
    rep["errors"] = dict(errs)
    rep["usd_per_paper"] = round(state["usd"] / max(1, state["n"]), 6)
    rep["only"], rep["base"] = state.get("only"), state.get("base")
    rep["regrouped"] = d.get("regrouped")

    kept, reasons, scope = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    agree, agree_q = defaultdict(list), defaultdict(list)
    confusion = defaultdict(Counter)
    hype = defaultdict(Counter)
    private = []
    for cid, s in d["sample"].items():
        r = verdicts.get(cid)
        if not r or not r["verdict"]:
            continue
        v = junk.Verdict(**r["verdict"])
        cell = f"{s['group']}:{s['lane']}"
        kept[cell]["keep" if v.keep else "drop"] += 1
        reasons[s["group"]][v.drop_reason or "kept"] += 1
        if groups.scope_check(s["group"], cfg):
            scope[s["group"]]["in_scope" if v.in_scope else "out_of_scope"] += 1
        hype[s["group"]]["hype" if v.hype else "no"] += 1
        if s["s4"]:
            s4_pass = not s["s4"]["junk"] and s["s4"]["in_scope"] and s["s4"]["item_type"] != "other"
            agree[s["group"]].append((v.keep, s4_pass))
            agree_q[s["group"]].append((v.keep, s["s4"]["qualified"]))
            confusion[s["group"]][f"new_{'keep' if v.keep else 'drop'}/s4_{'pass' if s4_pass else 'drop'}"] += 1
            if v.keep != s4_pass:
                private.append((s["group"], s["lane"], v.drop_reason or "kept",
                                (s["s4"]["junk_reason"] if s["s4"]["junk"] else
                                 "out_of_scope" if not s["s4"]["in_scope"] else s["s4"]["item_type"]),
                                s["cand"].title))
    rep["kept"] = {k: {**dict(c), "rate": round(c["keep"] / sum(c.values()), 3)} for k, c in sorted(kept.items())}
    rep["drop_reasons"] = {k: dict(c) for k, c in sorted(reasons.items())}
    rep["scope_check"] = {k: dict(c) for k, c in sorted(scope.items())}
    rep["hype"] = {k: dict(c) for k, c in sorted(hype.items())}
    allp = [p for ps in agree.values() for p in ps]
    allq = [p for ps in agree_q.values() for p in ps]
    rep["agreement_with_s4_junk_and_scope"] = {
        **{g: {"n": len(ps), "agree": round(sum(x == y for x, y in ps) / len(ps), 3), "kappa": _kappa(ps)}
           for g, ps in sorted(agree.items())},
        "all": {"n": len(allp), "agree": round(sum(x == y for x, y in allp) / len(allp), 3), "kappa": _kappa(allp)}}
    rep["agreement_with_s4_qualified"] = {
        "all": {"n": len(allq), "agree": round(sum(x == y for x, y in allq) / len(allq), 3), "kappa": _kappa(allq)}}
    rep["confusion"] = {k: dict(c) for k, c in sorted(confusion.items())}
    stable = Counter()
    for cid in d["repeats"]:
        a1, a2 = verdicts.get(cid), verdicts.get(cid + REP)
        if a1 and a2 and a1["verdict"] and a2["verdict"]:
            v1, v2 = junk.Verdict(**a1["verdict"]), junk.Verdict(**a2["verdict"])
            stable["same_keep" if v1.keep == v2.keep else "flipped"] += 1
            stable["same_reason" if v1.drop_reason == v2.drop_reason else "reason_changed"] += 1
    rep["repeats_stability"] = dict(stable)
    store.dump(OUT / "report.json", rep)
    with (OUT / "disagreements_private.md").open("w", encoding="utf-8") as fh:
        for row in sorted(private):
            fh.write(" | ".join(row) + "\n")
    print(json.dumps(rep, indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "regroup", "submit", "collect", "report"])
    ap.add_argument("--group", help="regroup: the group to redraw")
    ap.add_argument("--n", type=int, default=200, help="regroup: papers to draw")
    ap.add_argument("--repeats", type=int, default=40, help="regroup: of those, sent twice")
    ap.add_argument("--only", help="submit: comma-separated groups to re-run")
    ap.add_argument("--base", help="collect: an earlier run's folder whose verdicts fill the other groups")
    a = ap.parse_args(argv)
    cfg = cfgmod.load()
    OUT.mkdir(parents=True, exist_ok=True)
    {"prepare": cmd_prepare, "regroup": cmd_regroup, "submit": cmd_submit, "collect": cmd_collect,
     "report": cmd_report}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
