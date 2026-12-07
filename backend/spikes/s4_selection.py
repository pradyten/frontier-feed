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
import hashlib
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


def legacy_config(cfg: dict) -> dict:
    """S4 ran with the hand-written field list and its arXiv map, which #54 replaced with the
    focus-field groups; they're frozen in s4_legacy_fields.yaml so this spike still re-runs."""
    import yaml
    leg = yaml.safe_load((Path(__file__).with_name("s4_legacy_fields.yaml")).read_text(encoding="utf-8"))
    return {**cfg, "fields": leg["legacy_fields"], "arxiv_field_map": leg["legacy_arxiv_field_map"],
            "scope": {**cfg["scope"], **leg["legacy_scope"]}}


def arxiv_field(categories: list[str], cfg: dict) -> str:
    """Field for an arXiv paper from its primary category (longest matching prefix)."""
    if not categories:
        return "Other"
    best, best_len = "Other", -1
    for prefix, fld in cfg["arxiv_field_map"].items():
        if categories[0].startswith(prefix) and len(prefix) > best_len:
            best, best_len = fld, len(prefix)
    return best


def pre_field(c: Candidate, cfg: dict) -> str:
    """Field before triage: arXiv category map; journal items by OpenAlex field."""
    if c.categories:
        return arxiv_field(c.categories, cfg)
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
    oa_fields = cfg["scope"].get("openalex_fields")
    by_day = oa.count_by_day(d0, d1, oa_fields)
    total = sum(by_day.values())
    stats["journal_by_day"] = by_day
    stats["journal_by_field"] = oa.count_by_field(d0, d1, oa_fields)
    stats["journal_total"] = total
    sampled = total > a.journal_max
    n = 0
    for c in oa.journal_works(d0, d1, oa_fields, max_items=a.journal_max if sampled else None,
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

    # Retractions: OpenAlex lists already drop retracted works; Crossref for every other DOI
    # (curated lookups, arXiv papers with a DOI, merged items).
    dois = sorted({norm_doi(c.doi) for c in merged if c.doi and c.source != "openalex"})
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
RELATED = OUT / "related.jsonl"
TRIAGE = OUT / "triage.jsonl"


def triage_set(cfg) -> list[Candidate]:
    cands = [store.candidate_from_dict(d) for d in store.load(OUT / "candidates.json")]
    return [c for c in cands if filters.free_filter_reason(c, cfg) is None and filters.lane(c, cfg)]


def cmd_related(a, cfg):
    """Related papers per item, written block by block to related.jsonl (resumable).
    Default (#33): the paper's own references from the batch endpoint."""
    h = http()
    todo = triage_set(cfg)
    done = {r["key"] for r in store.iter_jsonl(RELATED)}
    by_sid = defaultdict(list)
    no_id = []
    for c in todo:
        if c.key in done:
            continue
        sid = s2_id(c)
        (by_sid[sid].append(c) if sid else no_id.append(c))
    store.append_jsonl(RELATED, ({"key": c.key, "how": "no_id", "papers": []} for c in no_id))
    s2 = SemanticScholar(h)
    n_rel = cfg["triage"]["related_papers"]
    written = 0
    for chunk, recs in s2.batch_blocks(sorted(by_sid)):
        rows = []
        for sid in chunk:
            rec = recs.get(sid)
            for c in by_sid[sid]:
                if rec is None and s2.failed_blocks and not recs:
                    continue            # failed block: leave for a re-run instead of marking "none"
                if a.mode == "references":
                    refs = [{"title": r["title"]} for r in ((rec or {}).get("references") or [])
                            if r.get("title")][:n_rel]
                    how = "references" if refs else ("none" if rec else "not_in_s2")
                else:
                    papers, how = s2.related(c, n_rel, rec)
                    refs = [{"title": p.get("title"), "abstract": p.get("abstract")} for p in papers]
                row = {"key": c.key, "how": how, "papers": refs}
                if rec and not c.abstract and rec.get("abstract"):
                    row["abstract_fill"] = rec["abstract"]
                rows.append(row)
        store.append_jsonl(RELATED, rows)        # one block on disk before the next is fetched
        written += len(rows)
        log.info("related: %d written this run (%d blocks failed so far)", written, s2.failed_blocks)
    hows = Counter()
    filled = 0
    for r in store.iter_jsonl(RELATED):
        hows[r["how"]] += 1
        filled += "abstract_fill" in r
    st = store.load(OUT / "ingest_stats.json", {})
    st["related_mode"] = a.mode
    st["related_how"] = dict(hows)
    st["related_missing"] = len(todo) - sum(hows.values())
    st["abstracts_filled_from_s2"] = filled
    store.dump(OUT / "ingest_stats.json", st)
    log.info("related done: %s; missing %d (re-run to retry failed blocks)", dict(hows), st["related_missing"])


# ---- triage --------------------------------------------------------------------------------------
BATCH_MAX = 4000       # requests per batch: bounds memory when building the request body
COMPARE_N = 300        # #33: papers triaged both with and without related papers
MAX_ATTEMPTS = 2       # submissions per item: the first, plus one retry
NOREF = "__noref"


def cid_for(c: Candidate) -> str:
    """Batch custom_id (<= 64 chars of [A-Za-z0-9_-], with room for the NOREF suffix). Readable
    for short keys; a hash for long ones, so truncation can't make two items collide."""
    s = re.sub(r"[^A-Za-z0-9_-]", "_", c.key)
    if len(s) <= 50:
        return "c" + s
    return "h" + hashlib.sha1(c.key.encode()).hexdigest()[:32]


def cmd_triage(a, cfg):
    import anthropic
    related = {}
    for r in store.iter_jsonl(RELATED):
        related[r["key"]] = r
    items: dict[str, tuple[Candidate, list[dict]]] = {}
    for c in triage_set(cfg):
        r = related.get(c.key) or {}
        if r.get("abstract_fill") and not c.abstract:
            c.abstract = r["abstract_fill"]
        items[cid_for(c)] = (c, r.get("papers") or [])
    # #33 comparison: a seeded random sample of papers that have references, triaged again without
    with_refs = sorted(cid for cid, (c, rel) in items.items() if rel)
    compare = random.Random(33).sample(with_refs, min(COMPARE_N, len(with_refs)))
    cmp_set = set(compare)
    all_ids = [x for cid in items for x in ([cid, cid + NOREF] if cid in cmp_set else [cid])]

    state = store.load(OUT / "triage_state.json", {"batches": [], "submissions": 0})
    save = lambda: store.dump(OUT / "triage_state.json", state)          # noqa: E731
    client = anthropic.Anthropic()
    model = cfg["triage"]["model"]

    def collect():
        for b in state["batches"]:
            if b["collected"]:
                continue
            triage.wait(client, b["id"])
            usd, n_ok, rows = 0.0, 0, []
            for cid, text, usage, err in triage.stream_results(client, b["id"]):
                ok = False
                if text and not err:
                    try:
                        triage.TriageResult.from_json(text, usage)
                        ok = True
                    except (ValueError, KeyError, TypeError) as e:
                        err = "unparsable:" + type(e).__name__
                base = cid.removesuffix(NOREF)
                rows.append({"batch": b["id"], "cid": base,
                             "variant": "noref" if cid.endswith(NOREF) else "main",
                             "key": items[base][0].key if base in items else None,
                             "ok": ok, "text": text if ok else None, "usage": usage, "err": err})
                usd += triage.cost(usage, model, cfg)
                n_ok += ok
                if len(rows) >= 500:
                    store.append_jsonl(TRIAGE, rows)
                    rows = []
            store.append_jsonl(TRIAGE, rows)
            b["collected"] = True
            b["usd"] = round(usd, 4)
            save()
            total = store.append_spend(SPEND_LOG, ISSUE, usd, f"S4 triage batch {b['id'][-6:]}")
            log.info("batch %s collected: %d ok, $%.4f; dev spend running total $%.2f",
                     b["id"][-6:], n_ok, usd, total)

    while True:                   # each item gets at most MAX_ATTEMPTS submissions
        collect()
        done, attempts = set(), Counter()
        for r in store.iter_jsonl(TRIAGE):
            rid = r["cid"] + (NOREF if r["variant"] == "noref" else "")
            attempts[(rid, r.get("batch"))] = 1
            if r["ok"]:
                done.add(rid)
        tries = Counter(rid for rid, _ in attempts)
        pending = [cid for cid in all_ids if cid not in done and tries[cid] < MAX_ATTEMPTS]
        if not pending:
            break
        for i in range(0, len(pending), BATCH_MAX):
            chunk = pending[i:i + BATCH_MAX]
            main = {cid: items[cid] for cid in chunk if not cid.endswith(NOREF)}
            noref = {cid: items[cid.removesuffix(NOREF)] for cid in chunk if cid.endswith(NOREF)}
            reqs = triage.build_requests(main, cfg) + triage.build_requests(noref, cfg, include_related=False)
            bid = triage.submit(client, reqs)
            del reqs
            state["batches"].append({"id": bid, "n": len(chunk), "collected": False})
            save()
            log.info("submitted batch %s: %d requests", bid[-6:], len(chunk))
        state["submissions"] += 1
        save()
    collect()

    # one row per (batch, item, variant): a collection interrupted mid-stream and re-run
    # appends the same rows again, which must not be counted (or charged) twice
    uniq = {}
    for r in store.iter_jsonl(TRIAGE):
        uniq[(r.get("batch"), r["cid"], r["variant"])] = r
    rows = list(uniq.values())
    ok_main = {r["key"] for r in rows if r["ok"] and r["variant"] == "main"}
    st = store.load(OUT / "ingest_stats.json", {})
    st["triage_items"] = len(items)
    st["triage_ok"] = len(ok_main)
    st["triage_compare_n"] = len(compare)
    st["triage_usd"] = round(sum(triage.cost(r["usage"], model, cfg) for r in rows), 4)
    st["triage_tokens"] = {"input": sum(r["usage"].get("input_tokens", 0) for r in rows),
                           "output": sum(r["usage"].get("output_tokens", 0) for r in rows)}
    st["triage_errors"] = dict(Counter(r["err"] for r in rows if not r["ok"]))
    store.dump(OUT / "ingest_stats.json", st)
    log.info("triage done: %d/%d ok, $%.4f", len(ok_main), len(items), st["triage_usd"])


# ---- scoring, review set -------------------------------------------------------------------------
def scored(cfg, variant: str = "main"):
    """Triage rows of one variant (last ok row per item wins) joined with their candidates."""
    cands = {c.key: c for c in (store.candidate_from_dict(d) for d in store.load(OUT / "candidates.json"))}
    latest = {}
    for r in store.iter_jsonl(TRIAGE):
        if r["ok"] and r["variant"] == variant:
            latest[r["key"]] = r          # by item key: last successful row wins
    rows = []
    for key, r in latest.items():
        if key not in cands:
            continue
        cid, c = r["cid"], cands[key]
        t = triage.TriageResult.from_json(r["text"], r["usage"])
        rows.append({"cid": cid, "c": c, "t": t, "lane": filters.lane(c, cfg),
                     "reject": prior.rejected(t, cfg), "prior": prior.prior_score(c, t, cfg),
                     "composite": round(prior.composite(t, cfg), 3)})
    return cands, rows


def rate_table(rows, group, min_n: int = 1) -> dict:
    """{group: {n, qualified, rate}} sorted by n, for groups with at least min_n triaged items."""
    n, qn = Counter(), Counter()
    for r in rows:
        g = group(r)
        if g is None:
            continue
        n[g] += 1
        qn[g] += not r["reject"]
    return {g: {"n": n[g], "qualified": qn[g], "rate": round(qn[g] / n[g], 3)}
            for g, _ in n.most_common() if n[g] >= min_n}


def compare_variants(main_rows, noref_rows, cfg) -> dict:
    """#33: how often do verdicts change when related papers are left out?"""
    m = {r["c"].key: r for r in main_rows}
    pairs = [(m[r["c"].key], r) for r in noref_rows if r["c"].key in m]
    out = Counter()
    diffs = []
    for a, b in pairs:
        ta, tb = a["t"], b["t"]
        pick_a, pick_b = not a["reject"], not b["reject"]
        out["pairs"] += 1
        out["pick_changed"] += pick_a != pick_b
        out["pick_only_with_refs"] += pick_a and not pick_b
        out["pick_only_without_refs"] += pick_b and not pick_a
        out["hype_changed"] += ta.hype != tb.hype
        out["junk_changed"] += ta.junk != tb.junk
        out["field_changed"] += ta.field != tb.field
        big = [s for s in triage.SCORES if abs(getattr(ta, s) - getattr(tb, s)) > 1]
        out["any_score_beyond_1"] += bool(big)
        for s in big:
            out["beyond_1_" + s] += 1
        for s in triage.SCORES:
            out["sum_delta_" + s] += getattr(ta, s) - getattr(tb, s)   # with refs minus without
        if pick_a != pick_b or ta.hype != tb.hype or big:
            diffs.append({"key": a["c"].key, "with": {s: getattr(ta, s) for s in triage.SCORES}
                          | {"reject": a["reject"], "hype": ta.hype},
                          "without": {s: getattr(tb, s) for s in triage.SCORES}
                          | {"reject": b["reject"], "hype": tb.hype}})
    res = dict(out)
    if out["pairs"]:
        for s in triage.SCORES:
            res["mean_delta_" + s] = round(res.pop("sum_delta_" + s) / out["pairs"], 3)
    store.dump(OUT / "compare_diffs_private.json", diffs)     # local only: for reading patterns
    return res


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
    # qualify rates (#34): journal lane per venue / OpenAlex field / subfield; arXiv per category
    # firehose items only: curated lookups (hand-picked papers) would inflate these rates.
    # A journal article that merged with its arXiv record counts on the arXiv side.
    journal = [r for r in rows if r["c"].in_firehose and not r["c"].categories]
    arx = [r for r in rows if r["c"].in_firehose and r["c"].categories]
    curated = [r for r in rows if r["lane"] == "curated"]
    rep["qualify_curated_by_source"] = rate_table(
        [dict(r, src=s) for r in curated for s in {x.source for x in r["c"].signals}], lambda r: r["src"])
    rep["qualify_journal_by_venue"] = rate_table(journal, lambda r: r["c"].venue)
    rep["qualify_journal_by_field"] = rate_table(journal, lambda r: r["c"].topics[0] if r["c"].topics else "unknown")
    rep["qualify_journal_by_subfield"] = rate_table(
        journal, lambda r: " / ".join(r["c"].topics[:2]) if r["c"].topics else "unknown")
    rep["qualify_arxiv_by_archive"] = rate_table(arx, lambda r: re.split(r"[.]", r["c"].categories[0])[0])
    rep["qualify_arxiv_by_category"] = rate_table(arx, lambda r: r["c"].categories[0])
    rep["qualify_by_lane"] = rate_table(rows, lambda r: r["lane"])
    rep["qualify_by_triage_field"] = rate_table(rows, lambda r: r["t"].field)
    # "Other" volume by OpenAlex field / subfield (journals) or arXiv category
    other = [r for r in rows if r["t"].field == "Other"]
    rep["other_triaged"] = len(other)
    rep["other_qualified"] = sum(not r["reject"] for r in other)
    rep["other_by_openalex"] = rate_table(
        [r for r in other if r["c"].topics], lambda r: " / ".join(r["c"].topics[:2]))
    rep["other_by_arxiv_category"] = rate_table(
        [r for r in other if r["c"].categories], lambda r: r["c"].categories[0])
    rep["other_subfields_named_by_triage"] = dict(Counter(r["t"].subfield.lower() for r in other).most_common(40))
    fetched = st.get("journal_fetched") or 0
    scale = (st.get("journal_total") or 0) / fetched if fetched else 1.0
    rep["journal_scale"] = round(scale, 3)
    rep["journal_sample_note"] = (f"journal counts are from a random sample of {fetched} of "
                                  f"{st.get('journal_total')} works; multiply by {scale:.2f} for weekly estimates")
    # daily qualified volumes per source, journal both as sampled and as estimated
    def day(r):
        return r["c"].published.isoformat() if r["c"].published else "undated"
    vol = {"arxiv": Counter(day(r) for r in arx if not r["reject"]),
           "journal_sample": Counter(day(r) for r in journal if not r["reject"]),
           "curated": Counter(day(r) for r in curated if not r["reject"])}
    vol["journal_estimated"] = Counter({d: round(n * scale) for d, n in vol["journal_sample"].items()})
    rep["qualified_daily_by_source"] = {k: dict(sorted(v.items())) for k, v in vol.items()}
    rep["qualified_week_estimated"] = (sum(vol["arxiv"].values()) + sum(vol["journal_estimated"].values())
                                       + sum(vol["curated"].values()))
    # #33 comparison
    _, noref = scored(cfg, "noref")
    rep["related_papers_comparison"] = compare_variants(rows, noref, cfg)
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
    cfg = legacy_config(cfgmod.load())
    {"ingest": cmd_ingest, "related": cmd_related, "triage": cmd_triage,
     "review": cmd_review, "report": cmd_report}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
