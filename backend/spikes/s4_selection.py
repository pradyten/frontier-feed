#!/usr/bin/env python3
"""
Spike S4 (#28): does selection pick good papers?

One past week through ingestion (both lanes) -> merge -> retraction check -> free filters ->
Haiku triage (abstract + related papers, Batch API) -> prior score, then a blind review set for
the owner and, once the owner's marks are in, the report numbers.

Run from backend/ (stages are resumable; each reads the previous stage's output):
    python spikes/s4_selection.py ingest  [--from 2026-11-16 --to 2026-11-22] [--journal-max 3000]
    python spikes/s4_selection.py related           # Semantic Scholar related papers (slow: ~1 req/s)
    python spikes/s4_selection.py triage            # Batch API; re-attaches to a submitted batch
    python spikes/s4_selection.py review            # writes the blind review set + private key
    python spikes/s4_selection.py report --marks data/s4/marks.txt

Env: ANTHROPIC_API_KEY, OPENALEX_API_KEY, SEMANTIC_SCHOLAR_API_KEY (optional CROSSREF_MAILTO).
Outputs in data/s4/ (gitignored: titles, abstracts, summaries and marks never go in the repo).
Logs carry counts only: no titles, abstracts or summaries.
"""

from __future__ import annotations

import argparse
import logging
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frontier_feed import config as cfgmod                                   # noqa: E402
from frontier_feed import filters, merge, prior, store, triage                 # noqa: E402
from frontier_feed.http import Http                                           # noqa: E402
from frontier_feed.ingest import arxiv, community, crossref, feeds            # noqa: E402
from frontier_feed.ingest.openalex import OpenAlex                            # noqa: E402
from frontier_feed.ingest.semantic_scholar import SemanticScholar, s2_id      # noqa: E402
from frontier_feed.models import Candidate, norm_doi                          # noqa: E402

log = logging.getLogger("s4")
OUT = cfgmod.DATA / "s4"
CACHE = cfgmod.DATA / "cache"
SPEND_LOG = cfgmod.DATA / "dev_spend.jsonl"
ISSUE = 28
INTERVALS = {"oaipmh.arxiv.org": arxiv.MIN_INTERVAL, "export.arxiv.org": arxiv.MIN_INTERVAL,
             "api.semanticscholar.org": 1.5, "api.crossref.org": 1.1, "hn.algolia.com": 1.0,
             "huggingface.co": 1.0, "www.quantamagazine.org": 2.0, "www.nature.com": 2.0,
             "spectrum.ieee.org": 2.0, "aasnova.org": 2.0, "feeds.aps.org": 2.0,
             "physics.aps.org": 2.0, "api.openalex.org": 0.2}


def http(offline: bool = False) -> Http:
    return Http(cache_dir=CACHE, min_interval=INTERVALS, offline=offline)


def pre_field(c: Candidate, cfg: dict) -> str:
    """Field before triage: arXiv category map; journal items by OpenAlex field."""
    if c.categories:
        return cfgmod.arxiv_field(c.categories, cfg)
    if c.topics:
        return "journal: " + c.topics[0]
    return "unknown"


# ---- ingest --------------------------------------------------------------------------------------
def cmd_ingest(a, cfg):
    h = http()
    d0, d1 = a.date_from, a.date_to
    stats: dict = {"window": [d0.isoformat(), d1.isoformat()]}
    cands: list[Candidate] = []

    # Firehose: arXiv (dedupe cross-lists across sets)
    seen = set()
    n_arxiv = 0
    for c in arxiv.harvest(h, cfg["scope"]["arxiv_sets"], d0, d1):
        if c.arxiv_id in seen:
            continue
        seen.add(c.arxiv_id)
        cands.append(c)
        n_arxiv += 1
    stats["arxiv_new"] = n_arxiv
    log.info("arxiv: %d new papers", n_arxiv)

    # Firehose: journals via OpenAlex (count first; sample when over --journal-max)
    oa = OpenAlex(h)
    by_day = oa.count_by_day(d0, d1)
    total = sum(by_day.values())
    stats["journal_by_day"] = by_day
    stats["journal_by_field"] = oa.count_by_field(d0, d1)
    stats["journal_total"] = total
    sampled = total > a.journal_max
    n = 0
    for c in oa.journal_works(d0, d1, max_items=a.journal_max if sampled else None,
                              sample_seed=28 if sampled else None):
        cands.append(c)
        n += 1
    stats["journal_fetched"] = n
    stats["journal_sampled"] = sampled
    log.info("journals: %d in window, %d fetched (sampled=%s)", total, n, sampled)

    # Curated: commentary, editor picks, blogs
    items = feeds.collect(h, cfg["sources"], d0, d1)
    stats["feed_items"] = dict(Counter(i.source for i in items))
    stats["feed_items_unlinked"] = dict(Counter(i.source for i in items if not i.refs))
    refs_signals: list[tuple[tuple[str, str], object]] = [(r, feeds.to_signal(i)) for i in items for r in i.refs]

    # Community
    cc = cfg["community"]
    refs_signals += community.hf_daily(h, d0, d1)
    refs_signals += community.hn_stories(h, d0, d1, cc["hn_domains"], cc["hn_min_points"])
    stats["signals_by_source"] = dict(Counter(s.source for _, s in refs_signals))

    # Resolve referenced papers: already in the firehose, else look them up
    index = {}
    for c in cands:
        for k in c.keys():
            index[k] = c
    missing_arxiv, missing_doi = set(), set()
    for (kind, ident), sig in refs_signals:
        key = f"{kind}:{ident}"
        if key not in index:
            (missing_arxiv if kind == "arxiv" else missing_doi).add(ident)
    looked = arxiv.lookup(h, sorted(missing_arxiv)) if missing_arxiv else []
    for doi in sorted(missing_doi):
        c = oa.by_doi(doi)
        if c:
            c.doi = c.doi or doi
            looked.append(c)
    for c in looked:
        c.source = c.source if c.source != "openalex" else "openalex_lookup"
        cands.append(c)
        for k in c.keys():
            index.setdefault(k, c)
    unresolved = 0
    linked_old = Counter()
    for (kind, ident), sig in refs_signals:
        c = index.get(f"{kind}:{ident}")
        if c is None:
            unresolved += 1
            continue
        if not filters.signal_fresh(c, sig.seen, cfg):
            linked_old[sig.source] += 1
            continue
        c.signals.append(sig)
    stats["refs_unresolved"] = unresolved
    stats["refs_linked_old"] = dict(linked_old)
    stats["signals_attached_by_source"] = dict(Counter(s.source for c in cands for s in c.signals))
    stats["refs_looked_up"] = len(looked)

    merged = merge.merge(cands)
    stats["after_merge"] = len(merged)

    # Retractions: OpenAlex lists already drop retracted works; Crossref for every DOI
    # not from the OpenAlex list (curated lookups, arXiv papers with a DOI).
    dois = sorted({norm_doi(c.doi) for c in merged if c.doi and not c.source.startswith("openalex")})
    bad = crossref.retracted(h, dois)
    for c in merged:
        if c.doi and norm_doi(c.doi) in bad:
            c.is_retracted = True
    stats["crossref_checked"] = len(dois)
    stats["retracted"] = sum(c.is_retracted for c in merged)

    stats["openalex_usage_usd"] = round(oa.cost_usd, 4)
    stats["openalex_list_calls"] = oa.list_calls
    stats["http_calls"] = dict(h.calls)
    store.dump(OUT / "candidates.json", merged)
    store.dump(OUT / "ingest_stats.json", stats)
    log.info("ingest done: %d candidates after merge; OpenAlex usage $%.4f", len(merged), oa.cost_usd)


# ---- related papers ------------------------------------------------------------------------------
def cmd_related(a, cfg):
    h = http()
    cands = [store.candidate_from_dict(d) for d in store.load(OUT / "candidates.json")]
    todo = [c for c in cands if filters.free_filter_reason(c, cfg) is None and filters.lane(c, cfg)]
    s2 = SemanticScholar(h)
    ids = sorted({s2_id(c) for c in todo if s2_id(c)})
    recs = s2.batch(ids)
    log.info("s2 batch: %d of %d known", len(recs), len(ids))
    related = store.load(OUT / "related.json", {})
    abstracts_filled = 0
    for i, c in enumerate(todo):
        sid = s2_id(c)
        rec = recs.get(sid) if sid else None
        if rec and not c.abstract and rec.get("abstract"):
            c.abstract = rec["abstract"]
            abstracts_filled += 1
        if c.key in related:
            continue
        if a.mode == "references":
            refs = [r for r in ((rec or {}).get("references") or []) if r.get("title")]
            related[c.key] = {"how": "references" if refs else "none",
                              "papers": refs[: cfg["triage"]["related_papers"]]}
        else:
            papers, how = s2.related(c, cfg["triage"]["related_papers"], rec)
            related[c.key] = {"how": how, "papers": [{"title": p.get("title"),
                                                      "abstract": p.get("abstract")} for p in papers]}
        if i % 200 == 0:
            store.dump(OUT / "related.json", related)
            log.info("related: %d / %d", i, len(todo))
    store.dump(OUT / "related.json", related)
    store.dump(OUT / "candidates.json", cands)
    st = store.load(OUT / "ingest_stats.json", {})
    st["related_how"] = dict(Counter(v["how"] for v in related.values()))
    st["abstracts_filled_from_s2"] = abstracts_filled
    st["abstract_missing"] = sum(1 for c in todo if not c.abstract)
    store.dump(OUT / "ingest_stats.json", st)
    log.info("related done: %s", st["related_how"])


# ---- triage --------------------------------------------------------------------------------------
def cmd_triage(a, cfg):
    import anthropic
    cands = [store.candidate_from_dict(d) for d in store.load(OUT / "candidates.json")]
    related = store.load(OUT / "related.json", {})
    todo = {}
    for c in cands:
        if filters.free_filter_reason(c, cfg) is None and filters.lane(c, cfg):
            cid = "c" + re.sub(r"[^A-Za-z0-9_-]", "_", c.key)[:60]
            todo[cid] = (c, (related.get(c.key) or {}).get("papers") or [])
    results = store.load(OUT / "triage.json", {})
    state = store.load(OUT / "triage_state.json", {})
    client = anthropic.Anthropic()
    for attempt in (1, 2):           # second pass only for items missing from the first
        pending = {k: v for k, v in todo.items() if k not in results}
        if not pending:
            break
        if attempt == 2:
            state = {}
        state.setdefault("attempt", attempt)
        reqs = triage.build_requests(pending, cfg)
        log.info("triage pass %d: %d requests", attempt, len(reqs))
        got = triage.run_batch(client, reqs, state, lambda: store.dump(OUT / "triage_state.json", state))
        for cid, (text, usage, err) in got.items():
            if text and not err:
                try:
                    triage.TriageResult.from_json(text, usage)
                    results[cid] = {"key": pending[cid][0].key, "text": text, "usage": usage}
                except (ValueError, KeyError, TypeError) as e:
                    log.warning("unparsable triage result (%s)", type(e).__name__)
            state.setdefault("usage", []).append(usage)
        store.dump(OUT / "triage.json", results)
        store.dump(OUT / "triage_state.json", state)
    model = cfg["triage"]["model"]
    usd = sum(triage.cost(r["usage"], model, cfg) for r in results.values())
    st = store.load(OUT / "ingest_stats.json", {})
    st["triage_items"] = len(todo)
    st["triage_ok"] = len(results)
    st["triage_usd"] = round(usd, 4)
    st["triage_tokens"] = {"input": sum(r["usage"].get("input_tokens", 0) for r in results.values()),
                           "output": sum(r["usage"].get("output_tokens", 0) for r in results.values())}
    store.dump(OUT / "ingest_stats.json", st)
    if not state.get("spend_logged"):
        total = store.append_spend(SPEND_LOG, ISSUE, usd, "S4 triage batch")
        state["spend_logged"] = True
        store.dump(OUT / "triage_state.json", state)
        log.info("triage: %d/%d ok, $%.3f; dev spend running total $%.2f", len(results), len(todo), usd, total)


# ---- scoring, review set -------------------------------------------------------------------------
def scored(cfg):
    cands = {c.key: c for c in (store.candidate_from_dict(d) for d in store.load(OUT / "candidates.json"))}
    rows = []
    for cid, r in store.load(OUT / "triage.json", {}).items():
        c = cands[r["key"]]
        t = triage.TriageResult.from_json(r["text"], r["usage"])
        rows.append({"cid": cid, "c": c, "t": t, "lane": filters.lane(c, cfg),
                     "reject": prior.rejected(t, cfg), "prior": prior.prior_score(c, t, cfg),
                     "composite": round(prior.composite(t, cfg), 3)})
    return cands, rows


def cmd_review(a, cfg):
    _, rows = scored(cfg)
    rng = random.Random(28)
    picks = []
    per_field = defaultdict(list)
    for r in rows:
        if not r["reject"]:
            per_field[r["t"].field].append(r)
    for fld in cfg["fields"]:
        top = sorted(per_field.get(fld, []), key=lambda r: -r["prior"])[: a.per_field]
        picks += [("top", fld, r) for r in top]
    rejects = [r for r in rows if r["reject"]]
    picks += [("reject", r["t"].field, r) for r in rng.sample(rejects, min(a.rejects, len(rejects)))]
    rng.shuffle(picks)
    lines = ["# S4 review set", "",
             "Mark each item: **i** = interesting, **m** = meh, **h** = hype or junk. "
             "Reply as `1 i, 2 m, 3 h, ...`.", ""]
    key = []
    for n, (kind, fld, r) in enumerate(picks, 1):
        c = r["c"]
        where = r["lane"] + (" (" + ", ".join(sorted({s.source for s in c.signals})) + ")" if c.signals else "")
        src = c.venue or ("arXiv " + c.categories[0] if c.categories else c.source)
        lines += [f"**{n}. {c.title}**", f"{r['t'].summary}", f"_{src} · {where}_", ""]
        key.append({"n": n, "kind": kind, "field": fld, "cid": r["cid"], "lane": r["lane"],
                    "prior": r["prior"], "reject": r["reject"]})
    (OUT / "review_set.md").write_text("\n".join(lines), encoding="utf-8")
    store.dump(OUT / "review_key.json", key)
    thin = {f: len(per_field.get(f, [])) for f in cfg["fields"] if len(per_field.get(f, [])) < a.per_field}
    log.info("review set: %d items (%d top, %d rejects); thin fields: %s", len(key),
             sum(k["kind"] == "top" for k in key), sum(k["kind"] == "reject" for k in key), thin)


# ---- report numbers ------------------------------------------------------------------------------
def cmd_report(a, cfg):
    cands, rows = scored(cfg)
    st = store.load(OUT / "ingest_stats.json", {})
    rep = {"ingest": st}
    # stage counts
    allc = list(cands.values())
    ff = Counter(filters.free_filter_reason(c, cfg) or "pass" for c in allc)
    lanes = Counter(str(filters.lane(c, cfg)) for c in allc if filters.free_filter_reason(c, cfg) is None)
    rep["free_filters"] = dict(ff)
    rep["lanes_before_triage"] = dict(lanes)
    rep["pre_triage_by_field"] = dict(Counter(pre_field(c, cfg) for c in allc
                                              if filters.free_filter_reason(c, cfg) is None
                                              and filters.lane(c, cfg)))
    rep["triage_rejects"] = dict(Counter(r["reject"] or "qualified" for r in rows))
    q = [r for r in rows if not r["reject"]]
    rep["qualified"] = len(q)
    rep["qualified_by_field"] = dict(Counter(r["t"].field for r in q))
    rep["qualified_by_lane"] = dict(Counter(r["lane"] for r in q))
    days = defaultdict(Counter)
    for r in q:
        d = r["c"].published.isoformat() if r["c"].published else "undated"
        days[r["t"].field][d] += 1
    rep["qualified_by_field_day"] = {f: dict(v) for f, v in days.items()}
    lane_day = defaultdict(Counter)
    for r in q:
        lane_day[r["lane"]][r["c"].published.isoformat() if r["c"].published else "undated"] += 1
    rep["qualified_by_lane_day"] = {k: dict(v) for k, v in lane_day.items()}
    rep["hype_flagged"] = sum(r["t"].hype for r in rows)
    rep["item_types"] = dict(Counter(r["t"].item_type for r in q))
    top30 = sorted(q, key=lambda r: -r["prior"])[:30]
    rep["overall_top30_field_mix"] = dict(Counter(r["t"].field for r in top30))
    rep["overall_top30_lane_mix"] = dict(Counter(r["lane"] for r in top30))
    rep["score_distribution"] = {s: dict(Counter(getattr(r["t"], s) for r in rows)) for s in triage.SCORES}
    # marks (aggregates only)
    if a.marks:
        marks = parse_marks(Path(a.marks).read_text(encoding="utf-8"))
        key = store.load(OUT / "review_key.json")
        agg = {"top": Counter(), "reject": Counter()}
        by_field = defaultdict(Counter)
        by_lane = defaultdict(Counter)
        top_hype = []
        for k in key:
            m = marks.get(k["n"])
            if not m:
                continue
            agg[k["kind"]][m] += 1
            if k["kind"] == "top":
                by_field[k["field"]][m] += 1
                by_lane[k["lane"]][m] += 1
                if m == "h":
                    top_hype.append(k["n"])
        rep["marks"] = {"top": dict(agg["top"]), "reject": dict(agg["reject"]),
                        "top_by_field": {f: dict(v) for f, v in by_field.items()},
                        "top_by_lane": {f: dict(v) for f, v in by_lane.items()},
                        "unmarked": [k["n"] for k in key if k["n"] not in marks]}
        # private, local only: which numbers were hype at the top / interesting among rejects
        store.dump(OUT / "marks_detail_private.json",
                   {"top_hype": top_hype,
                    "rejects_interesting": [k["n"] for k in key if k["kind"] == "reject" and marks.get(k["n"]) == "i"]})
    store.dump(OUT / "report.json", rep)
    log.info("report numbers written to %s", OUT / "report.json")


def parse_marks(text: str) -> dict[int, str]:
    return {int(n): m.lower() for n, m in re.findall(r"(\d+)\s*[:.)=-]?\s*([imhIMH])\b", text)}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("ingest")
    pi.add_argument("--from", dest="date_from", type=date.fromisoformat, default=date(2026, 11, 16))
    pi.add_argument("--to", dest="date_to", type=date.fromisoformat, default=date(2026, 11, 22))
    pi.add_argument("--journal-max", type=int, default=3000,
                    help="journal works to triage; above this, a seeded random sample")
    pr = sub.add_parser("related")
    pr.add_argument("--mode", choices=["recommendations", "references"], default="recommendations")
    sub.add_parser("triage")
    pv = sub.add_parser("review")
    pv.add_argument("--per-field", type=int, default=3)
    pv.add_argument("--rejects", type=int, default=10)
    pp = sub.add_parser("report")
    pp.add_argument("--marks")
    a = p.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(OUT / "run.log", encoding="utf-8")])
    # httpx logs full request URLs at INFO, which would include API keys: keep it quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = cfgmod.load()
    {"ingest": cmd_ingest, "related": cmd_related, "triage": cmd_triage,
     "review": cmd_review, "report": cmd_report}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
