#!/usr/bin/env python3
"""Spike S5 (#35): when does a paper's importance become visible? One entry point, run from backend/:

    python -m spikes.s5 --phase preflight          hosts, keys, ICLR 2027 reviews public? (free)
    python -m spikes.s5 --phase estimate           the whole run's cost estimate from config (free)
    python -m spikes.s5 --phase fetch              cohorts, judge pool, commentary, ICLR (free; OpenAlex cents)
    python -m spikes.s5 --phase filter  [--dry-run]   junk filter (Haiku, Batch API)
    python -m spikes.s5 --phase signals            Semantic Scholar, OpenAlex, HF, Crossref (free; slow)
    python -m spikes.s5 --phase triage  [--dry-run]   day-0 triage baseline (Haiku, Batch API)
    python -m spikes.s5 --phase probe   [--dry-run]   memorisation probe (Haiku, Batch API)
    python -m spikes.s5 --phase judge   [--dry-run] [--setup J1,J2,J3,J4,venue] [--model M]
    python -m spikes.s5 --phase backtest           signal build-up + watch-list grid (no network)
    python -m spikes.s5 --phase report             data/s5/report.md
    python -m spikes.s5 --phase all [--dry-run]    every phase in order

Every phase is resumable: HTTP responses are cached in data/s5/cache, each step's output is a file
in data/s5/ that a re-run reuses, and batches re-attach instead of resubmitting. --max-usd lowers the
hard stop (never raises it past config). Keys come from the environment only: ANTHROPIC_API_KEY (or,
on GitHub Actions, the keyless workload identity variables; see s5_common.anthropic_auth),
OPENALEX_API_KEY, SEMANTIC_SCHOLAR_API_KEY, and OPENREVIEW_USERNAME / OPENREVIEW_PASSWORD for ICLR.
Outputs are gitignored (data/). Logs and the report carry counts and aggregates only.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta

from frontier_feed import store

from . import s5_backtest as bt
from . import s5_cohorts as co
from . import s5_common as cm
from . import s5_judge as jd
from . import s5_signals as sg
from . import s5_stats as st

log = logging.getLogger("s5")
PHASES = ["preflight", "fetch", "filter", "signals", "triage", "probe", "judge", "backtest", "report"]


def d(s: str) -> date:
    return date.fromisoformat(s)


def read_jsonl(name: str) -> list[dict]:
    return list(store.iter_jsonl(cm.OUT / name))


def write_jsonl(name: str, rows: list[dict]) -> None:
    p = cm.out(name)
    tmp = p.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    store.append_jsonl(tmp, rows)
    tmp.replace(p)


def have(name: str) -> bool:
    return (cm.OUT / name).exists()


# ---- preflight ------------------------------------------------------------------------------------
def phase_preflight(a, s5, cfg):
    """Each host reachable, each key present and accepted, ICLR 2027 reviews public. Free calls
    only; never prints a key. Writes data/s5/preflight.json (the judge reads iclr_reviews_public)."""
    h = cm.http(s5, cache_dir=None)
    h.max_retries = 1                                    # fail fast: this is a reachability check
    res = {"date": date.today().isoformat(), "keys": {}, "hosts": {}}
    for k in ("OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "OPENREVIEW_USERNAME", "OPENREVIEW_PASSWORD"):
        res["keys"][k] = cm.env_present(k)
    res["keys"]["anthropic_sign_in"] = cm.anthropic_auth()[0] or "none"

    def check(name, fn):
        try:
            res["hosts"][name] = fn() or "ok"
        except Exception as e:                                         # noqa: BLE001
            res["hosts"][name] = f"FAIL {type(e).__name__}: {str(e).split(':')[0][:80]}"
        print(f"  {name:<22} {res['hosts'][name]}", flush=True)

    print("Preflight (free calls only):", flush=True)
    check("arxiv api", lambda: f"ok ({co.parse_feed(h.get(co.API, params={'search_query': 'cat:quant-ph', 'max_results': 1}))[1]} quant-ph papers)")
    check("arxiv oai", lambda: "ok" if "Identify" in h.get("https://oaipmh.arxiv.org/oai", params={"verb": "Identify"}) else "unexpected")

    def oa():
        if not os.environ.get("OPENALEX_API_KEY"):
            return "FAIL no OPENALEX_API_KEY"
        r = h.get("https://api.openalex.org/rate-limit", params={"api_key": os.environ["OPENALEX_API_KEY"]}, expect_json=True)
        rl = r.get("rate_limit") or {}
        return f"ok (today used ${rl.get('daily_used_usd')}, remaining ${rl.get('daily_remaining_usd')})"
    check("openalex", oa)

    def s2():
        if not os.environ.get("SEMANTIC_SCHOLAR_API_KEY"):
            return "FAIL no SEMANTIC_SCHOLAR_API_KEY"
        r = sg.S2(h, s5).batch(["ARXIV:1706.03762"], "citationCount")
        return "ok" if r else "FAIL empty answer"
    check("semantic scholar", s2)
    check("crossref", lambda: "ok" if h.get(sg.CROSSREF, params={"rows": 1}, expect_json=True).get("status") == "ok" else "unexpected")
    check("hugging face", lambda: f"ok ({len(h.get(sg.HF + '/models', params={'filter': 'arxiv:1706.03762', 'expand[]': 'createdAt', 'limit': 1}, expect_json=True))} model)")
    check("hf daily papers", lambda: "ok" if isinstance(h.get(sg.HF + "/daily_papers", params={"date": "2026-11-17"}, expect_json=True), list) else "unexpected")
    from frontier_feed.ingest import feeds
    for spec in feeds.enabled(cfg["sources"]):
        if spec["name"] in s5["signals"]["commentary"]["not_rebuildable"]:
            continue
        if spec["kind"] == "openalex_commentary":           # no feed: rebuilt from OpenAlex (#83)
            check(f"openalex {spec['name']}", lambda spec=spec: openalex_source_check(h, spec))
            continue
        url = spec.get("url") or spec["urls"][0]
        url = url.replace("{year}", str(date.today().year))
        check(f"feed {spec['name']}", lambda url=url: "ok" if h.get(url) else "empty")

    def anth():
        mode, why = cm.anthropic_auth()
        if not mode:
            return f"FAIL {why}"
        import anthropic
        c = anthropic.Anthropic()                         # reads the key or the WIF variables itself
        c.models.retrieve(s5["judge"]["model"])          # free; proves sign-in works and the model id
        c.messages.batches.list(limit=1)                  # free; checks Batch API access
        return f"ok ({mode}; model {s5['judge']['model']}, batches allowed)"
    check("anthropic", anth)

    ic = s5["iclr"]

    def iclr():
        orv = jd.OpenReview(h, ic)
        if not orv.login():
            # the Dev runs workflow passes both from its secrets: missing means a setup fault, not
            # "no public reviews", so preflight fails rather than quietly dropping the ICLR target
            res["iclr_reviews_public"] = False
            return "FAIL no OPENREVIEW_USERNAME/OPENREVIEW_PASSWORD in the environment"
        notes = list(orv.notes(limit=25))
        subs = [x for x in (jd.parse_submission(n, ic) for n in notes) if x]
        rated = sum(1 for x in subs if x["ratings"])
        res["iclr_reviews_public"] = rated > 0
        return (f"ok ({len(notes)} submissions read, {rated} with readable review ratings)" if rated
                else f"reviews NOT public yet ({len(notes)} submissions read) -> curated picks only (plan fallback)")
    check("openreview iclr 2027", iclr)
    res.setdefault("iclr_reviews_public", False)
    store.dump(cm.out("preflight.json"), res)
    bad = [k for k, v in res["hosts"].items() if str(v).startswith("FAIL")]
    print(f"\n{'All required hosts OK' if not bad else 'FAILED: ' + ', '.join(bad)}. "
          f"ICLR reviews public: {res['iclr_reviews_public']}. Wrote data/s5/preflight.json", flush=True)
    return not bad


def openalex_source_check(h, spec: dict) -> str:
    """An `openalex_commentary` source has no feed: check its journal resolves in OpenAlex. A
    singleton lookup (GET /sources/{id}) is free (help.openalex.org, get-single-entities)."""
    from frontier_feed.ingest.openalex import OpenAlex
    sid = spec["openalex_source"]
    r = OpenAlex(h)._get(f"/sources/{sid}")
    if not str(r.get("id") or "").endswith("/" + sid):
        return f"FAIL source {sid} not found"
    return f"ok ({r.get('display_name')})"


# ---- estimate ------------------------------------------------------------------------------------
def phase_estimate(a, s5, cfg):
    """The plan's cost table from config counts (estimated; no data needed)."""
    b = s5["budget"]
    pr = cm.batch_price(s5["judge"]["model"], cfg)

    def per_call(in_chars, kind):
        return (in_chars / b["chars_per_token"] * pr["input"] + b["est_output_tokens"][kind] * pr["output"]) / 1e6
    n_cohort = sum(s5["sample_pre_filter"].values()) * 2
    judge_n = sum(s5["judge"]["set_size"].values())
    pool_pre = int(judge_n * 1.5)
    j = s5["judge"]
    venue_n = sum(s5["judge"]["set_size"][g] for g in j["venue_ablation"]["groups"])
    sys_j = len((cm.ROOT / j["prompt"]).read_text(encoding="utf-8"))
    rows = [
        ("Junk filter, C1 + C2 + judge pool", n_cohort + pool_pre, per_call(4200, "junk")),
        ("Triage baseline, C1 + C2", 2 * s5["backtest"]["triage_baseline_n"], per_call(6500, "triage")),
        ("Memorisation probe", 2 * j["probe"]["n_per_cohort"], per_call(1600, "probe")),
        ("J1", judge_n, per_call(sys_j + 1700, "score")),
        ("J2", judge_n, per_call(sys_j + 1500, "score")),
        (f"J3 (+{j['k_max'] - 1} runs)", judge_n * (j["k_max"] - 1), per_call(sys_j + 1500, "score")),
        ("J4 pairs", judge_n * j["pairs_per_paper"], per_call(sys_j + 3000, "pair")),
        ("Venue ablation", venue_n * j["venue_ablation"]["k"], per_call(sys_j + 1500, "score")),
    ]
    total = 0.0
    print("| Item | Calls | $ (estimated) |\n|---|---|---|")
    for name, n, c in rows:
        total += n * c
        print(f"| {name} | {n:,} | {n * c:.2f} |")
    print(f"| **Total** | | **{total:.2f}** |")
    print(f"\nHard stop ${min(a.max_usd or 1e9, b['max_usd']):.2f}; note at ${b['note_usd']:.2f}. "
          f"Spent so far (measured): ${cm.Spend(s5).measured:.2f}.")
    return True


# ---- fetch ---------------------------------------------------------------------------------------
def phase_fetch(a, s5, cfg):
    h = cm.http(s5)
    oa = cm.metered_openalex(h, s5)
    cats = co.active_categories(cfg)
    page = s5["arxiv_page_size"]
    meta = store.load(cm.OUT / "cohorts" / "meta.json", {})
    for name, c in s5["cohorts"].items():
        if have(f"cohorts/{name}.sample.jsonl") and not a.refresh:
            continue
        print(f"[fetch] cohort {name}: arXiv by day, then OpenAlex lanes", flush=True)
        recs = co.harvest_arxiv(h, cats, co.days_between(d(c["from"]), d(c["to"])), page)
        recs += co.harvest_openalex(oa, cfg, d(c["from"]), d(c["to"]))
        co.add_topics(oa, recs)
        recs = co.dedupe(co.assign_groups(recs, cfg))
        sample, pop = co.sample_by_group(recs, s5["sample_pre_filter"], s5["seed"])
        for r in sample:
            r["cohort"], r["week"] = name, co.week_of(r["c"]["published"], c["weeks"])
        meta[name] = {"population": pop, "sampled": co.counts(sample)}
        write_jsonl(f"cohorts/{name}.sample.jsonl", sample)
        store.dump(cm.out("cohorts", "meta.json"), meta)
        print(f"  {name}: population {pop}; sampled {co.counts(sample)}", flush=True)

    jp = s5["judge_pool"]
    if not have("cohorts/pool.sample.jsonl") or a.refresh:
        print("[fetch] judge pool (negatives): arXiv every few days, then OpenAlex lanes", flush=True)
        always = (d(jp["always"][0]), d(jp["always"][1]))
        days = co.days_between(d(jp["from"]), d(jp["to"]), jp["day_stride"], always)
        recs = co.harvest_arxiv(h, cats, days, page)
        recs += co.harvest_openalex(oa, cfg, d(jp["from"]), d(jp["to"]))
        co.add_topics(oa, recs)
        recs = co.dedupe(co.assign_groups(recs, cfg))
        sizes = {g: int(n * 1.5) for g, n in s5["judge"]["set_size"].items()}
        sample, pop = co.sample_by_group(recs, sizes, s5["seed"] + 1)
        for r in sample:
            r["cohort"] = "pool"
        meta["pool"] = {"population": pop, "sampled": co.counts(sample), "days": len(days)}
        write_jsonl("cohorts/pool.sample.jsonl", sample)
        store.dump(cm.out("cohorts", "meta.json"), meta)
        print(f"  pool: sampled {co.counts(sample)} from {len(days)} arXiv days", flush=True)

    if not have("commentary.json") or a.refresh:
        print("[fetch] commentary and community signals (feeds paged back; slow)", flush=True)
        store.dump(cm.out("commentary.json"), fetch_commentary(h, s5, cfg, oa))
    if not have("cohorts/positives.jsonl") or a.refresh:
        pos = curated_positives(h, oa, s5, cfg, store.load(cm.OUT / "commentary.json"))
        write_jsonl("cohorts/positives.jsonl", pos)
        print(f"  curated positives in the pool window: {co.counts(pos)}", flush=True)
    pf = store.load(cm.OUT / "preflight.json", {})
    if pf.get("iclr_reviews_public") and (not have("iclr.jsonl") or a.refresh):
        print("[fetch] ICLR 2027 submissions with reviews (OpenReview)", flush=True)
        orv = jd.OpenReview(h, s5["iclr"])
        orv.login()
        subs = [x for x in (jd.parse_submission(n, s5["iclr"]) for n in orv.notes()) if x]
        write_jsonl("iclr.jsonl", subs)
        print(f"  ICLR submissions: {len(subs)} ({Counter(s['group'] for s in subs)})", flush=True)
    elif not pf.get("iclr_reviews_public"):
        print("[fetch] ICLR skipped: preflight found no public reviews (plan fallback: curated picks only)")
    print(f"[fetch] OpenAlex list calls this run: {oa.list_calls}, ${oa.cost_usd:.4f} (measured)")
    return True


def fetch_commentary(h, s5, cfg, oa=None) -> list[dict]:
    """Tier 1-4 items from the rebuildable sources, paged back to commentary.from, plus HF Daily
    Papers (tier 5, info only). [{kind, id, source, url, date, tier}]

    Feed sources are paged back through feeds.collect. `openalex_commentary` sources (#83) have no
    feed: they are rebuilt from OpenAlex with the night's own code (ingest/commentary.py, so the
    same companion rule: newest reference within curated.companion_max_age_days, max_refs 1), one
    window of commentary.openalex_window_days at a time, because one call reads at most 100 works.
    The config's `curated` block goes in as defaults, so the no-fetch rule (nature.com) holds."""
    from frontier_feed.ingest import community, feeds
    cs = s5["signals"]["commentary"]
    d0, d1 = d(cs["from"]), date.today()
    cur = cfg.get("curated") or {}
    rss, oac = [], []
    for spec in feeds.enabled(cfg["sources"]):
        if spec["name"] in cs["not_rebuildable"]:
            continue
        if spec["kind"] == "openalex_commentary":
            oac.append({**spec, "lookback_days": 0})     # windows tile the period: no look-back
        else:
            rss.append({**spec, "max_pages": max(spec.get("max_pages", 1), cs["max_pages"])})
    stats = Counter()
    items = feeds.collect(h, rss, d0, d1, stats=stats, defaults=cur)
    if oac:
        oa = oa if oa is not None else cm.metered_openalex(h, s5)
        items += openalex_commentary(oa, h, oac, d0, d1, cur, stats, cs["openalex_window_days"])
    errors = {k: v for k, v in stats.items() if k.startswith("source_error:") and v}
    if errors:
        print(f"  commentary source errors (counts): {errors}", flush=True)
    out, seen = [], set()
    for it in items:
        for (k, i) in it.refs:
            if (it.source, it.url, k, i) in seen:
                continue
            seen.add((it.source, it.url, k, i))
            out.append({"kind": k, "id": i, "source": it.source, "url": it.url,
                        "date": it.published.isoformat() if it.published else None, "tier": it.tier})
    for (k, i), sig in community.hf_daily(h, d0, d1):
        out.append({"kind": k, "id": i, "source": sig.source, "url": sig.url,
                    "date": sig.seen.isoformat() if sig.seen else None, "tier": 5})
    print(f"  commentary refs: {Counter(x['source'] for x in out)}", flush=True)
    return out


class WindowFull(RuntimeError):
    pass


class _GuardedOA:
    """Wraps the OpenAlex client for the commentary rebuild. feeds.collect turns any error into a
    per-source count so one broken source never fails a night; here that would hide an OpenAlex
    daily stop (and write an incomplete commentary.json that later runs reuse) or a window cut
    short at 100 works. So both are recorded and re-raised once collect returns."""

    def __init__(self, oa):
        object.__setattr__(self, "_oa", oa)
        object.__setattr__(self, "stop", None)
        object.__setattr__(self, "full", None)

    def __getattr__(self, k):
        return getattr(self._oa, k)

    def __setattr__(self, k, v):                          # list_calls += 1 lands on the real client
        setattr(self._oa, k, v)

    def _get(self, path, **kw):
        try:
            data = self._oa._get(path, **kw)
        except cm.OpenAlexDailyStop as e:
            object.__setattr__(self, "stop", e)
            raise
        filt = str(kw.get("filter") or "")
        if filt.startswith("primary_location.source.id:") and len(data.get("results") or []) >= int(kw.get("per_page") or 25):
            object.__setattr__(self, "full", filt.split(",", 1)[0])
        return data


def openalex_commentary(oa, h, specs, d0, d1, defaults, stats, window_days: int) -> list:
    """FeedItems of `openalex_commentary` sources over [d0, d1], window by window."""
    from frontier_feed.ingest import feeds
    g = _GuardedOA(oa)
    out = []
    w0 = d0
    while w0 <= d1:
        w1 = min(w0 + timedelta(days=window_days - 1), d1)
        out += feeds.collect(h, specs, w0, w1, stats=stats, defaults=defaults, oa=g)
        if g.stop is not None:
            raise g.stop
        if g.full is not None:
            raise WindowFull(f"an OpenAlex commentary window returned a full page ({g.full}); "
                             "lower signals.commentary.openalex_window_days")
        # a window that failed would leave a hole that every later run reuses: stop instead
        # (re-running is cheap: answered calls are cached)
        bad = {k: v for k, v in stats.items() if v and k.startswith("source_error:")
               and k.split(":")[1] in {s["name"] for s in specs}}
        if bad:
            raise RuntimeError(f"OpenAlex commentary window {w0}..{w1} failed: {bad}; re-run the fetch phase")
        w0 = w1 + timedelta(days=1)
    return out


def curated_positives(h, oa, s5, cfg, comm: list[dict]) -> list[dict]:
    """Papers linked by tier 1-4 items dated in the pool window, published in the window and at most
    signals.link_max_age_days old when the item appeared (pipeline rule)."""
    jp = s5["judge_pool"]
    d0, d1 = d(jp["from"]), d(jp["to"])
    maxt = s5["judge"]["curated_max_tier"]
    refs = [x for x in comm if x["tier"] <= maxt and x["date"] and d0 <= d(x["date"]) <= d1 + timedelta(days=30)]
    arx = sorted({x["id"] for x in refs if x["kind"] == "arxiv"})
    recs = co.lookup_arxiv(h, arx)
    for doi in sorted({x["id"] for x in refs if x["kind"] == "doi"}):
        c = oa.by_doi(doi)
        if c:
            c.doi = c.doi or doi
            recs.append({"c": co._cdict(c), "authors": []})
    co.add_topics(oa, recs)
    recs = co.assign_groups(recs, cfg)
    by_key = {}
    for r in recs:
        for k in co.cand(r).keys():
            by_key[k] = r
    out, seen = [], set()
    max_age = cfg["signals"]["link_max_age_days"]
    for x in refs:
        r = by_key.get(f"{x['kind']}:{x['id'].lower() if x['kind'] == 'doi' else x['id']}")
        if not r or not r["c"].get("published"):
            continue
        pub = d(r["c"]["published"])
        if not (d0 <= pub <= d1) or not (-7 <= (d(x["date"]) - pub).days <= max_age):
            continue
        k = co.cand(r).key
        if k in seen:
            continue
        seen.add(k)
        r = dict(r, cohort="positives", curated_tier=x["tier"], curated_source=x["source"])
        out.append(r)
    return out


# ---- filter ----------------------------------------------------------------------------------------
def phase_filter(a, s5, cfg):
    recs = (read_jsonl("cohorts/C1.sample.jsonl") + read_jsonl("cohorts/C2.sample.jsonl")
            + read_jsonl("cohorts/pool.sample.jsonl") + read_jsonl("cohorts/positives.jsonl"))
    if not recs:
        print("[filter] nothing fetched yet: run --phase fetch first")
        return a.dry_run
    reqs = {r["custom_id"]: r for r in jd.junk_requests(recs, cfg)}
    cm.run_batches("junk", list(reqs.values()), "junk", s5, cfg, dry_run=a.dry_run)
    return True


def survivors(recs: list[dict], cfg: dict) -> tuple[list[dict], Counter]:
    """Records the junk filter kept (and the drops by reason). Unanswered records are left out
    and counted as "no_verdict"."""
    from frontier_feed import junk
    res = cm._parsed({r["id"]: r for r in store.iter_jsonl(cm.OUT / "batches" / "junk.jsonl")})
    keep, why = [], Counter()
    for r in recs:
        c = co.cand(r)
        if junk.free_drop_reason(c, cfg):
            why["no_abstract"] += 1
            continue
        v = res.get(jd.rid("F", c.key))
        if v is None:
            why["no_verdict"] += 1
            continue
        try:
            verdict = junk.Verdict.from_json(json.dumps(v))
        except (KeyError, ValueError):
            why["bad_verdict"] += 1
            continue
        if verdict.keep:
            keep.append(r)
        else:
            why[verdict.drop_reason] += 1
    return keep, why


# ---- signals --------------------------------------------------------------------------------------
def phase_signals(a, s5, cfg):
    h = cm.http(s5)
    oa = cm.metered_openalex(h, s5)
    s2 = sg.S2(h, s5)
    for name in s5["cohorts"]:
        surv, why = survivors(read_jsonl(f"cohorts/{name}.sample.jsonl"), cfg)
        if not surv:
            print(f"[signals] {name}: no survivors yet (run fetch and filter)")
            continue
        path = f"signals/{name}.json"
        sigs = store.load(cm.OUT / path, {})
        print(f"[signals] {name}: {len(surv)} survivors; drops {dict(why)}", flush=True)
        ident = {co.cand(r).key: sg.s2_ident(r["c"]) for r in surv}

        if "s2" not in sigs.get("_done", []):
            summ = s2.batch(sorted({i for i in ident.values() if i}), sg.S2_BATCH_FIELDS)
            dates = s2.citation_dates(summ)
            infl = {sid: s2.citations(sid) for sid, x in summ.items() if x["influentialCitationCount"] > 0}
            for key, sid in ident.items():
                x = summ.get(sid)
                if not x:
                    continue
                cd = dates.get(sid, [])
                sigs.setdefault(key, {})["s2"] = {
                    "citationCount": x["citationCount"], "influential": x["influentialCitationCount"],
                    "venues": x["venues"], "cite_dates": [y for y in cd if y],
                    "undated": sum(1 for y in cd if not y),
                    "influential_dates": [dt for dt, inf in infl.get(sid, []) if inf and dt]}
            sigs["_done"] = sigs.get("_done", []) + ["s2"]
            store.dump(cm.out(path), sigs)
            print(f"  s2: {len(summ)}/{len(ident)} found, {len(infl)} with influential citations, "
                  f"{s2.failed} failed calls", flush=True)

        if "openalex" not in sigs.get("_done", []):
            keys = {}
            for r in surv:
                c = r["c"]
                keys[co.cand(r).key] = ("arxiv", c["arxiv_id"]) if c.get("arxiv_id") else ("doi", c.get("doi"))
            works = sg.openalex_works(oa, [v for v in keys.values() if v[1]])
            for key, v in keys.items():
                if v in works:
                    sigs.setdefault(key, {})["openalex"] = works[v]
            sigs["_done"] = sigs.get("_done", []) + ["openalex"]
            store.dump(cm.out(path), sigs)
            print(f"  openalex: {len(works)}/{len(keys)} found", flush=True)

        if "crossref" not in sigs.get("_done", []):
            jdoi = {}
            for r in surv:
                key, c = co.cand(r).key, r["c"]
                o = (sigs.get(key) or {}).get("openalex") or {}
                doi = (c.get("doi") if c.get("doi") and not c["doi"].lower().startswith("10.48550/") else None) \
                    or (o.get("journal_dois") or [None])[0]
                if doi:
                    jdoi[key] = doi.lower()
            cr = sg.crossref_batch(h, sorted(set(jdoi.values())))
            for key, doi in jdoi.items():
                if doi in cr:
                    sigs.setdefault(key, {})["crossref"] = cr[doi]
            sigs["_done"] = sigs.get("_done", []) + ["crossref"]
            store.dump(cm.out(path), sigs)
            print(f"  crossref: {sum(1 for x in set(jdoi.values()) if x in cr)}/{len(set(jdoi.values()))} journal DOIs found", flush=True)

        if "hf" not in sigs.get("_done", []):
            todo = [r for r in surv if r["c"].get("arxiv_id") and r["c"]["group"] in s5["signals"]["hf_groups"]]
            n = 0
            for r in todo:
                key = co.cand(r).key
                if "hf" in sigs.get(key, {}):
                    continue
                try:
                    sigs.setdefault(key, {})["hf"] = sg.hf_reuse(h, r["c"]["arxiv_id"])
                except Exception as e:                                        # noqa: BLE001
                    log.info("hf failed: %s", type(e).__name__)
                    continue
                n += 1
                if n % 200 == 0:
                    store.dump(cm.out(path), sigs)                          # resumable mid-way
                    print(f"  hf: {n}/{len(todo)}", flush=True)
            sigs["_done"] = sigs.get("_done", []) + ["hf"]
            store.dump(cm.out(path), sigs)
            print(f"  hf: {sum(1 for r in todo if (sigs.get(co.cand(r).key) or {}).get('hf'))}/{len(todo)} checked", flush=True)

    # S2 vs OpenAlex citation dates on a sample of C1 (plan: a 300-paper check)
    if not have("signals/date_check.json"):
        c1 = store.load(cm.OUT / "signals" / "C1.json", {})
        keys = sorted(k for k, v in c1.items() if k != "_done" and (v.get("openalex") or {}).get("id")
                      and (v.get("s2") or {}).get("cite_dates"))
        random.Random(s5["seed"]).shuffle(keys)
        rows = []
        for k in keys[: s5["signals"]["openalex_date_check_n"]]:
            oad = [x for x in sg.openalex_citing_dates(oa, c1[k]["openalex"]["id"]) if x]
            rows.append({"s2_n": len(c1[k]["s2"]["cite_dates"]), "oa_n": len(oad),
                         "s2_median": _median_date(c1[k]["s2"]["cite_dates"]), "oa_median": _median_date(oad)})
        store.dump(cm.out("signals", "date_check.json"), rows)
        print(f"[signals] date cross-check on {len(rows)} papers done", flush=True)
    return True


def _median_date(ds: list[str]) -> str | None:
    s = sorted(ds)
    return s[len(s) // 2] if s else None


# ---- triage and probe ------------------------------------------------------------------------------
def phase_triage(a, s5, cfg):
    reqs = []
    for name in s5["cohorts"]:
        surv, _ = survivors(read_jsonl(f"cohorts/{name}.sample.jsonl"), cfg)
        random.Random(f"{s5['seed']}:triage:{name}").shuffle(surv)
        reqs += jd.triage_requests(surv[: s5["backtest"]["triage_baseline_n"]], cfg, hide_title=(name == "C1"))
    if not reqs:
        print("[triage] no survivors yet")
        return a.dry_run
    cm.run_batches("triage", reqs, "triage", s5, cfg, dry_run=a.dry_run)
    return True


def phase_probe(a, s5, cfg):
    sys_p = (cm.ROOT / s5["judge"]["probe_prompt"]).read_text(encoding="utf-8")
    reqs = []
    for name in s5["cohorts"]:
        recs = [r for r in read_jsonl(f"cohorts/{name}.sample.jsonl") if r["c"].get("arxiv_id") and r.get("authors")]
        random.Random(f"{s5['seed']}:probe:{name}").shuffle(recs)
        reqs += jd.probe_requests(recs[: s5["judge"]["probe"]["n_per_cohort"]], s5, sys_p)
    if not reqs:
        print("[probe] nothing fetched yet")
        return a.dry_run
    cm.run_batches("probe", reqs, "probe", s5, cfg, dry_run=a.dry_run)
    return True


# ---- judge ---------------------------------------------------------------------------------------
def judge_set(s5, cfg) -> list[dict]:
    """Per field: curated positives (junk-filter survivors), ICLR items when reviews are public,
    and random pool survivors as negatives up to set_size. Fixed once built (judge_set.jsonl)."""
    if have("judge_set.jsonl"):
        return read_jsonl("judge_set.jsonl")
    if not have("batches/junk.jsonl"):
        return []                                        # no junk-filter verdicts yet: build nothing
    pos, _ = survivors(read_jsonl("cohorts/positives.jsonl"), cfg)
    pool, _ = survivors(read_jsonl("cohorts/pool.sample.jsonl"), cfg)
    pf = store.load(cm.OUT / "preflight.json", {})
    iclr = jd.iclr_targets(read_jsonl("iclr.jsonl"), s5["iclr"], s5["seed"]) if pf.get("iclr_reviews_public") else []
    pos_keys = {co.cand(r).key for r in pos}

    def item(r, positive):
        c = r["c"]
        kind = "arxiv" if c.get("arxiv_id") and c.get("source", "").startswith("arxiv") else \
            ("journal" if c.get("venue_type") == "journal" else ("arxiv" if c.get("arxiv_id") else "preprint"))
        return {"jid": jd.rid("J", co.cand(r).key), "key": co.cand(r).key, "group": c["group"], "target": "curated",
                "positive": positive, "title": c["title"], "abstract": c.get("abstract") or "",
                "authors": r.get("authors") or [], "source_kind": kind, "categories": c.get("categories") or [],
                "venue": c.get("venue") or ""}
    out = [item(r, True) for r in pos]
    for g, size in s5["judge"]["set_size"].items():
        n_have = sum(1 for x in out if x["group"] == g) + sum(1 for x in iclr if x["group"] == g)
        negs = [item(r, False) for r in pool if r["c"]["group"] == g and co.cand(r).key not in pos_keys]
        out += select_negatives(negs, [x for x in out if x["group"] == g and x["positive"]],
                                max(0, size - n_have), f"{s5['seed']}:neg:{g}", s5["judge"]["match_source_mix"])
    out += iclr
    write_jsonl("judge_set.jsonl", out)
    return out


def select_negatives(negs: list[dict], positives: list[dict], n: int, seed: str, match: bool) -> list[dict]:
    """n random negatives. With match, in the positives' mix of source types (arXiv / journal /
    preprint), so the source line can't stand in for the label; a type the pool runs short of is
    filled from the others (the report's per-type AUC shows what's left)."""
    negs = sorted(negs, key=lambda x: x["jid"])
    random.Random(seed).shuffle(negs)
    if not match or not positives or n <= 0:
        return negs[:n]
    mix = Counter(p["source_kind"] for p in positives)
    picked, used = [], set()
    for kind, k in sorted(mix.items()):
        quota = round(n * k / len(positives))
        for x in negs:
            if quota <= 0 or len(picked) >= n:
                break
            if x["source_kind"] == kind and x["jid"] not in used:
                picked.append(x)
                used.add(x["jid"])
                quota -= 1
    for x in negs:                                       # fill a shortfall from any type
        if len(picked) >= n:
            break
        if x["jid"] not in used:
            picked.append(x)
            used.add(x["jid"])
    return picked


def sonnet_allowed(tables: dict | None) -> bool:
    """The plan's gate: a Sonnet re-run only if every Haiku setup's AUC CI includes 0.5."""
    rows = [r for k, r in ((tables or {}).get("judge") or {}).get("setups", {}).items()
            if not k.endswith("J3_curve") and "@" not in k and ":" not in k.split("|")[1]
            and r.get("measurable") and r.get("auc_lo") is not None]
    return bool(rows) and all(r["auc_lo"] <= 0.5 <= r["auc_hi"] for r in rows)


def phase_judge(a, s5, cfg):
    items = judge_set(s5, cfg) if have("cohorts/pool.sample.jsonl") else []
    if not items:
        print("[judge] no judge set yet (run fetch and filter)")
        return a.dry_run
    j = s5["judge"]
    model = a.model or j["model"]
    if model != j["model"]:
        if not a.setup:
            print(f"[judge] {model} needs an explicit --setup (the plan's Sonnet re-run is --setup J2)", flush=True)
            return False
        if not sonnet_allowed(store.load(cm.OUT / "tables.json")) and not getattr(a, "force_sonnet", False):
            print(f"[judge] {model} refused: the plan allows it only when every Haiku setup's AUC CI includes "
                  "0.5 (run --phase backtest first). Override with --force-sonnet only on the product "
                  "channel's say-so.", flush=True)
            return False
        print(f"[judge] model override {model}: at most ${j['sonnet_max_usd']} (plan)", flush=True)
        s5 = dict(s5, budget=dict(s5["budget"], max_usd=min(s5["budget"]["max_usd"],
                                                             cm.Spend(s5).measured + j["sonnet_max_usd"])))
    sys_p = (cm.ROOT / j["prompt"]).read_text(encoding="utf-8")
    setups = (a.setup or "J1,J2,J3,J4,venue").split(",")
    index = store.load(cm.OUT / "judge_index.json", {})
    for setup in setups:
        if setup == "J4":
            reqs, idx = jd.pair_requests(items, s5, sys_p, s5["seed"], model)
        else:
            reqs, idx = jd.score_requests(items, setup, s5, sys_p, model)
        index.update(idx)
        store.dump(cm.out("judge_index.json"), index)
        suffix = "" if model == j["model"] else "_" + model.replace("-", "_")
        cm.run_batches(f"judge_{setup}{suffix}", reqs, "pair" if setup == "J4" else "score", s5, cfg, dry_run=a.dry_run)
    return True


# ---- backtest -------------------------------------------------------------------------------------
def paper_table(name: str, s5, cfg) -> list[dict]:
    surv, _ = survivors(read_jsonl(f"cohorts/{name}.sample.jsonl"), cfg)
    sigs = store.load(cm.OUT / "signals" / f"{name}.json", {})
    comm = defaultdict(list)
    for x in store.load(cm.OUT / "commentary.json", []):
        comm[f"{x['kind']}:{x['id'].lower() if x['kind'] == 'doi' else x['id']}"].append(x)
    tri = cm._parsed({r["id"]: r for r in store.iter_jsonl(cm.OUT / "batches" / "triage.jsonl")})
    rows = []
    for r in surv:
        c = co.cand(r)
        s = dict(sigs.get(c.key) or {})
        if "s2" not in s:
            continue                                     # unknown to S2: no citation outcome
        keys = set(c.keys()) | {f"doi:{x}" for x in (s.get("openalex") or {}).get("journal_dois") or []}
        seen, cs = set(), []
        for k in keys:
            for x in comm.get(k, []):
                if (x["source"], x["url"]) not in seen:
                    seen.add((x["source"], x["url"]))
                    cs.append(x)
        s["commentary"] = cs
        ev = sg.event_ages(s, c.published, set())
        t = tri.get(jd.rid("T", c.key))
        rows.append({"key": c.key, "group": c.group, "week": r.get("week"), "ev": ev,
                     "total_cites": s["s2"]["citationCount"], "undated": s["s2"].get("undated", 0),
                     "oa_top10": bool((s.get("openalex") or {}).get("pct_top10")),
                     "o2": any(x["tier"] < 5 for x in cs), "o3": sg.at_top_venue(s, c.group, s5["top_venues"]),
                     "triage": jd.triage_composite(t, cfg) if t else None})
    return rows


def phase_backtest(a, s5, cfg):
    meta = store.load(cm.OUT / "cohorts" / "meta.json", {})
    tables = {"buildup": {}, "growth": {}, "grid": {}, "chosen": {}, "meta": meta}
    seed = s5["seed"]
    for name in s5["cohorts"]:
        surv, why = survivors(read_jsonl(f"cohorts/{name}.sample.jsonl"), cfg)
        tables.setdefault("survival", {})[name] = {"survived": co.counts(surv), "drops": dict(why)}
        ps = paper_table(name, s5, cfg)
        if not ps:
            print(f"[backtest] {name}: no paper table yet")
            continue
        print(f"[backtest] {name}: {len(ps)} papers; build-up (bootstrap {s5['analysis']['bootstrap']})", flush=True)
        tables["growth"][name] = bt.growth(ps, s5["signals"]["ages"])
        tables["undated_share"] = tables.get("undated_share", {})
        tot = sum(p["total_cites"] for p in ps)
        tables["undated_share"][name] = (sum(p["undated"] for p in ps) / tot) if tot else None
        if name != "C1":
            continue                                     # C2 outcomes are immature: rates only
        tables["buildup"][name] = bt.buildup(ps, s5, seed)
        tables["o1_vs_openalex"] = {}
        for g, gps in bt.by_group(ps).items():
            o = bt.outcomes(gps, s5["signals"]["outcome_top_share"])
            oa10 = {p["key"] for p in gps if p["oa_top10"]}
            tables["o1_vs_openalex"][g] = {"n": len(gps), "o1": len(o["O1"]), "oa_top10": len(oa10),
                                           "kappa": st.kappa(o["O1"], oa10, {p["key"] for p in gps})}
            scale = meta[name]["population"][g] / max(1, meta[name]["sampled"].get(g, 1))
            choose = [p for p in gps if p["week"] == s5["backtest"]["choose_on_week"]]
            report = [p for p in gps if p["week"] == s5["backtest"]["report_on_week"]]
            res = {}
            for oname in ("O1", "any", "any_no_o2"):
                for with_comm in (True, False):
                    oc = bt.outcomes(choose, s5["signals"]["outcome_top_share"])[oname]
                    orp = bt.outcomes(report, s5["signals"]["outcome_top_share"])[oname]
                    cells = bt.grid(choose, s5, scale, 7, oc, with_comm, seed)
                    pick = st.choose_cell(cells, bt.min_per_day(g, cfg, s5))
                    label = f"{oname}|{'with' if with_comm else 'without'}_commentary"
                    entry = {"min_per_day": bt.min_per_day(g, cfg, s5), "chosen_on_week1": pick}
                    if pick:
                        ev = bt.evaluate_cell(report, pick, s5, scale, 7, orp, seed)
                        keys = sorted(p["key"] for p in report)
                        entry["week2"] = ev
                        entry["random_ci"] = bt.random_baseline(keys, orp, ev["picks"], seed=seed)
                        entry["triage_lift"] = bt.triage_baseline(report, orp, ev["picks"], seed)
                    if oname == "O1" and with_comm:
                        tables["grid"][g] = sorted(cells, key=lambda c: -(c["lift"] or 0))[:15]
                    res[label] = entry
            tables["chosen"][g] = res
    tables["judge"] = judge_tables(s5, cfg)
    tables["probe"] = probe_table(s5)
    name = "tables.dryrun.json" if a.dry_run else "tables.json"      # a dry run never replaces real tables
    store.dump(cm.out(name), tables)
    print(f"[backtest] wrote data/s5/{name}", flush=True)
    return True


def judge_tables(s5, cfg) -> dict:
    if not have("judge_set.jsonl"):
        return {}
    items = read_jsonl("judge_set.jsonl")
    index = {k: tuple(v) for k, v in store.load(cm.OUT / "judge_index.json", {}).items()}
    j = s5["judge"]
    out = {"setups": {}, "cost_per_call": {}, "counts": {}, "source_mix": {}}
    results = {}
    for path in sorted((cm.OUT / "batches").glob("judge_*.jsonl")):
        setup = path.stem[len("judge_"):]                 # J1 ... venue, or e.g. J3_claude_sonnet_5_5
        model = j["model"] if "_" not in setup else setup.split("_", 1)[1].replace("_", "-")
        rows = {r["id"]: r for r in store.iter_jsonl(path)}
        if rows:
            usd = sum(cm.usage_cost(r["usage"], model, cfg) for r in rows.values() if r.get("usage"))
            out["cost_per_call"][setup] = usd / len(rows)
        results.update(cm._parsed(rows))
    scores = jd.collect_scores(results, index)
    comps, a_share = jd.collect_pairs(results, index)
    out["position_bias_A"] = a_share
    bt_scores = st.bradley_terry(comps) if comps else {}
    for g in sorted({it["group"] for it in items}) + ["pooled"]:
        for target in ("curated", "iclr", "iclr_cut2"):
            base_t = "iclr" if target.startswith("iclr") else "curated"
            its = [it for it in items if it["target"] == base_t and (g == "pooled" or it["group"] == g)]
            if not its:
                continue
            posset = {it["jid"] for it in its if (it.get("positive_cut2") if target == "iclr_cut2" else it["positive"])}
            ids = {it["jid"] for it in its}
            out["counts"][f"{g}|{target}"] = {"n": len(its), "positives": len(posset)}
            out["source_mix"][f"{g}|{target}"] = {
                "positives": dict(Counter(it["source_kind"] for it in its if it["jid"] in posset)),
                "negatives": dict(Counter(it["source_kind"] for it in its if it["jid"] not in posset))}
            night = sum(j["nightly_survivors"].values()) if g == "pooled" else j["nightly_survivors"].get(g, 100)
            cand = {
                "J1": {k: v[0] for k, v in scores.get("J1", {}).items() if 0 in v},
                "J2": {k: v[0] for k, v in scores.get("J2", {}).items() if 0 in v},
                "J3": {k: sum(v.values()) / len(v) for k, v in scores.get("J2", {}).items() if len(v) >= j["k_max"]},
                "J4": bt_scores,
                "venue": {k: sum(v.values()) / len(v) for k, v in scores.get("venue", {}).items()},
            }
            for label, runs in scores.items():           # a Sonnet re-run, if any: mean of its runs
                if "@" in label:
                    cand[label] = {k: sum(v.values()) / len(v) for k, v in runs.items()}
            kind_of = {it["jid"]: it["source_kind"] for it in its}
            strata = [(target, ids)]
            if target == "curated":                       # AUC within each source type: no source leak
                strata += [(f"{target}:{k}", {i for i in ids if kind_of[i] == k}) for k in sorted(set(kind_of.values()))]
            for tname, sids in strata:
                for setup, sc in cand.items():
                    sc = {k: v for k, v in sc.items() if k in sids}
                    if not sc or not (posset & set(sc)) or not (set(sc) - posset):
                        continue
                    lo, hi = st.auc_ci(sc, posset, n=s5["analysis"]["bootstrap"], ci=s5["analysis"]["ci"], seed=s5["seed"])
                    npos = len(posset & set(sc))
                    out["setups"][f"{g}|{tname}|{setup}"] = {
                        "measurable": npos >= j["min_positives"], "n": len(sc), "positives": npos,
                        "auc": st.auc(sc, posset), "auc_lo": lo, "auc_hi": hi,
                        "median_pct_rank": st.median_percentile_rank(sc, posset),
                        "recall": {s: st.shortlist_recall(sc, posset, s, night) for s in j["shortlist_sizes"]}}
            if "J2" in scores:
                runs = {k: v for k, v in scores["J2"].items() if k in ids}
                out["setups"][f"{g}|{target}|J3_curve"] = jd.k_curve(runs, posset, j["k_max"], j["k_subsamples"], s5["seed"])
    return out


def probe_table(s5) -> dict:
    res = cm._parsed({r["id"]: r for r in store.iter_jsonl(cm.OUT / "batches" / "probe.jsonl")})
    if not res:
        return {}
    out = {}
    for name in s5["cohorts"]:
        n = hit = 0
        for r in read_jsonl(f"cohorts/{name}.sample.jsonl"):
            x = res.get(jd.rid("P", r["c"]["arxiv_id"] or r["c"].get("doi")))
            if x is None:
                continue
            n += 1
            first = (r.get("authors") or [{}])[0].get("name", "")
            hit += jd.recalled(x, r["c"]["title"], first, s5["judge"]["probe"]["title_match_jaccard"])
        out[name] = {"n": n, "recalled": hit, "rate": hit / n if n else None,
                     "contaminated": bool(n) and hit / n > s5["judge"]["probe"]["contaminated_above"]}
    return out


def phase_report(a, s5, cfg):
    from . import s5_report
    tables = store.load(cm.OUT / ("tables.dryrun.json" if a.dry_run else "tables.json"))
    if not tables:
        print("[report] run --phase backtest first")
        return a.dry_run
    md = s5_report.render(tables, s5, cfg, cm.Spend(s5))
    p = cm.out("report.dryrun.md" if a.dry_run else "report.md")
    p.write_text(md, encoding="utf-8")
    print(f"[report] wrote {p} ({len(md.splitlines())} lines)")
    return True


# ---- main -----------------------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--phase", required=True, choices=PHASES + ["estimate", "all"])
    ap.add_argument("--dry-run", action="store_true", help="LLM phases: print counts and estimated cost, call nothing")
    ap.add_argument("--max-usd", type=float, default=None, help="lower the hard stop below config (never above)")
    ap.add_argument("--setup", default=None, help="judge setups, comma-separated (J1,J2,J3,J4,venue)")
    ap.add_argument("--model", default=None, help="judge model override (Sonnet fallback only)")
    ap.add_argument("--force-sonnet", action="store_true", help="run --model even if the plan's gate isn't met")
    ap.add_argument("--refresh", action="store_true", help="re-run fetch steps whose output exists")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stderr)])
    for noisy in ("httpx", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    s5, cfg = cm.load_s5(), cm.load_pipeline()
    if a.max_usd is not None:
        s5["budget"]["max_usd"] = min(a.max_usd, s5["budget"]["max_usd"])
    fns = {p: globals()[f"phase_{p}"] for p in PHASES + ["estimate"]}
    order = PHASES if a.phase == "all" else [a.phase]
    try:
        for p in order:
            if a.dry_run and p in ("preflight", "fetch", "signals"):
                print(f"[{p}] skipped in dry run (network fetches; free but slow)")
                continue
            ok = fns[p](a, s5, cfg)
            if not ok and a.phase == "all":
                print(f"Stopped after phase {p}.")
                return 1
    except cm.BudgetExceeded as e:
        print(f"HARD STOP: {e}")
        return 2
    except cm.OpenAlexDailyStop as e:
        print(f"PAUSED: {e}")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
