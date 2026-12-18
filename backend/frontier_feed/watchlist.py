"""The watch list (requirements §8 step 7; plan §1 step 7; #55).

Every junk-filter survivor is kept for its group's window. Each night its signals are refreshed
from free metadata, and it becomes a proven pick as soon as they clear its group's bar. Bars come
from S5 (#35): until they're in config (`watchlist.bar` / `watchlist.groups.<g>.bar`) the list only
collects. Expert (curated) picks are made here too, as fresh picks, the night their signal arrives.

Storage (job bucket): `watchlist/<entry night>.json` = {paper key: row}, one shard per night, so a
night rewrites only the shards whose content changed and an expired shard is one free delete.

Signals per row (all free metadata):
- citations from other papers: OpenAlex cited_by_count, kept as a series [[night, count], ...]
  (OpenAlex only counts by year, so the series is what shows "cited by 12 papers in 6 weeks");
- influential citations: Semantic Scholar influentialCitationCount;
- expert commentary: Signals from the curated lane, deduplicated by (source, url);
- code reuse: Hugging Face models, datasets and Spaces that link the paper (arXiv papers);
- journal acceptance: an OpenAlex location whose source is a journal or conference;
- criticism (Crossref): retraction, withdrawal or removal -> removed (retracted); expression of
  concern or partial retraction -> disputed; a published comment or reply on it (relations
  has-comment, has-reply) -> contested; correction -> caveat. OpenAlex's is_retracted also removes.
  Classifying commentary *text* needs an LLM and is left to the card-stage claims check (#38).

Logs and stage counts hold counts only.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import Counter
from datetime import date

from . import filters
from .ingest.crossref import API as CROSSREF_API
from .models import TIER_NAMES, Signal

log = logging.getLogger(__name__)
PREFIX = "watchlist/"
RETRACTED_KEY = "watchlist/retracted.json"
CRITICISM_RANK = {None: 0, "caveat": 1, "contested": 2, "disputed": 3}


# ---- rows -----------------------------------------------------------------------------------
def new_row(d: dict, night: str) -> dict:
    """A row from a survivor (night.py's candidate dict plus the junk filter's verdict)."""
    return {
        "key": d["key"], "group": d["group"], "entered": night, "title": d["title"],
        "ids": {"arxiv": d.get("arxiv_id"), "doi": d.get("doi"), "openalex": d.get("openalex_id")},
        "published": d.get("published"), "venue": d.get("venue") or "", "venue_type": d.get("venue_type") or "",
        "categories": d.get("categories") or [], "topic_ids": d.get("topic_ids") or [],
        "item_type": d.get("item_type", "frontier"), "hype": bool(d.get("hype")),
        "signals": [], "cites": [], "influential": None, "accepted": None, "reuse": None,
        "criticism": None, "checked": {}, "picked": None,
    }


def add_signals(row: dict, sigs: list[dict]) -> int:
    have = {(s["source"], s["url"]) for s in row["signals"]}
    n = 0
    for s in sigs:
        if (s["source"], s["url"]) not in have:
            row["signals"].append({k: s.get(k) for k in ("tier", "source", "url", "seen", "weight")})
            have.add((s["source"], s["url"]))
            n += 1
    return n


def _signals(row: dict) -> list[Signal]:
    return [Signal(s["tier"], s["source"], s.get("url") or "", None, s.get("weight") or 1.0)
            for s in row["signals"]]


def window_days(group: str, cfg: dict) -> int:
    w = cfg["watchlist"]
    return int(((w.get("groups") or {}).get(group) or {}).get("window_days") or w["default_window_days"])


def bar(group: str, cfg: dict) -> dict | None:
    w = cfg["watchlist"]
    return ((w.get("groups") or {}).get(group) or {}).get("bar") or w.get("bar")


def cited_gain(row: dict) -> int:
    """Citations gained since the row entered the list (the first count is the baseline)."""
    return row["cites"][-1][1] - row["cites"][0][1] if row["cites"] else 0


def proven(row: dict, b: dict | None) -> str | None:
    """The reason the row clears its bar, or None. A bar is {signal: threshold}; any one met
    clears it (a placeholder shape: S5 sets the real bars, and may change the rule)."""
    if not b:
        return None
    checks = [
        ("cited_gain", cited_gain(row), lambda n: f"cited by {n} papers since it appeared"),
        ("influential", row["influential"] or 0, lambda n: f"{n} influential citations"),
        ("commentary", sum(1 for s in row["signals"] if s["tier"] < 5), lambda n: f"{n} expert commentaries"),
        ("reuse", sum((row["reuse"] or {}).get(k, 0) for k in ("models", "datasets", "spaces")),
         lambda n: f"reused by {n} models, datasets or demos"),
    ]
    for name, value, reason in checks:
        if b.get(name) is not None and value >= b[name]:
            return reason(value)
    return None


def expert_reason(row: dict) -> str:
    best = min(row["signals"], key=lambda s: s["tier"])
    return f"{TIER_NAMES.get(best['tier'], 'signal')}: {best['source']}"


def _due(row: dict, source: str, nd: date, cfg: dict) -> bool:
    w = cfg["watchlist"]
    last = row["checked"].get(source)
    if source in ("openalex", "s2"):
        young = (nd - date.fromisoformat(row["entered"])).days < w["young_days"]
        every = w["refresh_every_days"]["young" if young else "old"]
    else:
        every = w[f"{source}_every_days"]
    if last is None:
        return True
    if (nd - date.fromisoformat(last)).days >= every:
        return True
    return False


def _spread(key: str, every: int, nd: date) -> bool:
    """Spread rows with the same cadence over the days of the cycle (no burst on one night)."""
    return int(hashlib.sha1(key.encode()).hexdigest()[:8], 16) % every == nd.toordinal() % every


def apply_criticism(row: dict, updates: list[str], relations: list[str]) -> str | None:
    """Criticism from Crossref; returns "retracted" when the row must go."""
    u = {x.lower() for x in updates}
    if u & {"retraction", "withdrawal", "removal"}:
        return "retracted"
    level = None
    if u & {"expression_of_concern", "partial_retraction"}:
        level = "disputed"
    elif {"has-comment", "has-reply"} & set(relations):
        level = "contested"
    elif u & {"correction", "erratum", "corrigendum"}:
        level = "caveat"
    if CRITICISM_RANK[level] > CRITICISM_RANK[row["criticism"]]:
        row["criticism"] = level
    return None


# ---- network --------------------------------------------------------------------------------
def _doi(row: dict) -> str | None:
    if row["ids"].get("doi"):
        return row["ids"]["doi"].lower()
    if row["ids"].get("arxiv"):
        return f"10.48550/arxiv.{row['ids']['arxiv']}".lower()
    return None


class Refresher:
    """Bulk lookups for due rows. Each returns {row key: data or None} for every row its source
    answered (None: asked, not found), so the stage can date the check either way. A failed
    request is counted in `failed` and its rows are left out (retried next night). After BREAK
    failures in a row a source is skipped for the rest of the night, so one source being down
    costs minutes, not the night. A request only counts as failed after the Http client's retries
    (exponential backoff, Retry-After honoured; S2's policy is config `watchlist.s2.retry`).
    S2 has a time budget (`s2_budget`, a RunBudget shared by every night the run advances): no
    retry sleeps past it and no block starts after it. Rows it leaves are counted in `skipped`
    (not failures: they don't feed the breaker) and asked again next night. Never raises."""
    BREAK = 3

    def __init__(self, http, oa, s2, s2_budget: "RunBudget | None" = None):
        self.http, self.oa, self.s2 = http, oa, s2
        self.s2_budget = s2_budget
        self.failed: Counter = Counter()
        self.skipped: Counter = Counter()
        self._streak: Counter = Counter()

    def usage(self) -> dict:
        """OpenAlex calls, cost and daily budget headers for the stage counts (numbers only)."""
        from .ingest.openalex import usage_counts
        return usage_counts(self.oa, self.http) if self.oa is not None else {}

    def _down(self, src: str) -> bool:
        return self._streak[src] >= self.BREAK

    def _fail(self, src: str, e: Exception | str) -> None:
        self.failed[f"{src}:{e if isinstance(e, str) else type(e).__name__}"] += 1
        self._streak[src] += 1
        if self._streak[src] == self.BREAK:
            self.failed[f"{src}:skipped_after_failures"] += 1

    def openalex(self, rows: list[dict]) -> dict:
        # by OpenAlex id once known (survives a work being re-keyed to its published DOI), else DOI
        by_id = {r["ids"]["openalex"]: r["key"] for r in rows if r["ids"].get("openalex")}
        by_doi = {_doi(r): r["key"] for r in rows if not r["ids"].get("openalex") and _doi(r)}
        out = {}
        sel = "id,doi,cited_by_count,is_retracted,locations"
        for filt, table in (("openalex", by_id), ("doi", by_doi)):
            keys = sorted(table)
            for i in range(0, len(keys), 100):
                if self._down("openalex"):
                    return out
                chunk = keys[i:i + 100]
                try:
                    data = self.oa._get("/works", filter=f"{filt}:" + "|".join(chunk), select=sel, per_page=100)
                    self.oa.list_calls += 1
                except Exception as e:                       # noqa: BLE001
                    self._fail("openalex", e)
                    continue
                self._streak["openalex"] = 0
                out.update({table[c]: None for c in chunk})
                for w in data.get("results", []):
                    k = (table.get((w.get("id") or "").rsplit("/", 1)[-1]) if filt == "openalex"
                         else table.get((w.get("doi") or "").replace("https://doi.org/", "").lower()))
                    if not k:
                        continue
                    types = {((loc.get("source") or {}).get("type") or "") for loc in w.get("locations") or []}
                    out[k] = {"openalex": (w.get("id") or "").rsplit("/", 1)[-1], "cited_by": w.get("cited_by_count") or 0,
                              "retracted": bool(w.get("is_retracted")),
                              "accepted": next((t for t in ("journal", "conference") if t in types), None)}
        return out

    def s2_counts(self, rows: list[dict]) -> dict:
        ids = {}
        for r in rows:
            sid = f"ARXIV:{r['ids']['arxiv']}" if r["ids"].get("arxiv") else (f"DOI:{r['ids']['doi']}" if r["ids"].get("doi") else None)
            if sid:
                ids[sid] = r["key"]
        out, failed_so_far = {}, 0
        if not ids:
            return out
        kw = {}
        if self.s2_budget is not None:
            kw["give_up_at"] = self.s2_budget.give_up_at()   # starts the run's budget if not yet started
            if self.s2_budget.spent():                       # an earlier night this run used it up
                self.skipped["s2:time_budget"] += 1
                return out
        for chunk, recs in self.s2.batch_blocks(sorted(ids), fields="citationCount,influentialCitationCount", **kw):
            fb = getattr(self.s2, "failed_blocks", 0)      # the generator counts a block before yielding it
            if getattr(self.s2, "budget_blocks", 0):       # retries cut short by the budget: not a failure
                self.skipped["s2:time_budget"] += 1
                break
            if fb > failed_so_far:
                failed_so_far = fb
                self._fail("s2", "HttpError")
                if self._down("s2"):
                    break
            else:
                self._streak["s2"] = 0
                for sid in chunk:
                    rec = recs.get(sid)
                    out[ids[sid]] = {"influential": rec.get("influentialCitationCount") or 0} if rec else None
            if self.s2_budget is not None and self.s2_budget.spent():   # rows left: next night
                self.skipped["s2:time_budget"] += 1
                break
        return out

    def crossref(self, rows: list[dict]) -> dict:
        import os
        table = {r["ids"]["doi"].lower(): r["key"] for r in rows
                 if r["ids"].get("doi") and not r["ids"]["doi"].lower().startswith("10.48550/")}
        keys, out = sorted(table), {}
        mailto = os.environ.get("CROSSREF_MAILTO")
        for i in range(0, len(keys), 50):
            if self._down("crossref"):
                break
            chunk = keys[i:i + 50]
            params = {"filter": ",".join(f"doi:{d}" for d in chunk), "select": "DOI,updated-by,relation",
                      "rows": len(chunk)}
            if mailto:
                params["mailto"] = mailto
            try:
                res = self.http.get(CROSSREF_API, params=params, expect_json=True)
            except Exception as e:                           # noqa: BLE001
                self._fail("crossref", e)
                continue
            self._streak["crossref"] = 0
            out.update({table[c]: None for c in chunk})
            for w in (res.get("message") or {}).get("items", []):
                k = table.get((w.get("DOI") or "").lower())
                if k:
                    out[k] = {"updates": [(u.get("type") or "") for u in w.get("updated-by") or []],
                              "relations": sorted((w.get("relation") or {}).keys())}
        return out

    def hf(self, rows: list[dict]) -> dict:
        out = {}
        for r in rows:
            if self._down("hf"):
                break
            try:
                d = self.http.get(f"https://huggingface.co/api/papers/{r['ids']['arxiv']}", expect_json=True)
            except Exception as e:                           # noqa: BLE001
                if str(e).startswith("HTTP 404"):            # HF doesn't list the paper: no reuse
                    self._streak["hf"] = 0
                    out[r["key"]] = {"models": 0, "datasets": 0, "spaces": 0}
                else:
                    self._fail("hf", e)
                continue
            self._streak["hf"] = 0
            out[r["key"]] = {"models": d.get("numTotalModels") or 0, "datasets": d.get("numTotalDatasets") or 0,
                             "spaces": d.get("numTotalSpaces") or 0}
        return out


S2_HOST = "api.semanticscholar.org"
# Fallbacks when config has no `watchlist.s2` (config/pipeline.yaml holds the reasons).
S2_DEFAULTS = {"min_interval_s": 1.1, "time_budget_s": 240,
               "retry": {"max_retries": 6, "backoff_s": 5, "backoff_max_s": 60, "retry_after_max_s": 120}}


class RunBudget:
    """A time budget for one process, i.e. one collect run: it starts at the first give_up_at()
    and every later caller (another night advanced in the same run) shares what is left."""

    def __init__(self, seconds: float, clock=time.monotonic):
        self.seconds, self.clock, self._at = float(seconds), clock, None

    def give_up_at(self) -> float:
        if self._at is None:
            self._at = self.clock() + self.seconds
        return self._at

    def spent(self) -> bool:
        return self._at is not None and self.clock() >= self._at


_RUN_BUDGETS: dict[str, RunBudget] = {}       # per process: one S2 budget however many nights run


def run_budget(name: str, seconds: float) -> RunBudget:
    """This process's budget called `name` (created with `seconds` on first use)."""
    if name not in _RUN_BUDGETS:
        _RUN_BUDGETS[name] = RunBudget(seconds)
    return _RUN_BUDGETS[name]


def default_refresher(cfg: dict | None = None):
    from .http import Http, RetryPolicy
    from .ingest.openalex import OpenAlex
    from .ingest.semantic_scholar import SemanticScholar
    s2 = {**S2_DEFAULTS, **(((cfg or {}).get("watchlist") or {}).get("s2") or {})}
    # S2 (1 request/s with a key, on all endpoints): paced and retried per config `watchlist.s2`;
    # other hosts get the default retries. The breaker bounds a down source to Refresher.BREAK
    # failed requests, and S2's time budget (one per run) bounds its retries, so one source can't
    # eat the run.
    http = Http(min_interval={"api.openalex.org": 0.2, S2_HOST: float(s2["min_interval_s"]),
                              "api.crossref.org": 1.0, "huggingface.co": 0.5},
                policies={S2_HOST: RetryPolicy.from_cfg(s2["retry"])})
    budget = s2.get("time_budget_s")
    return Refresher(http, OpenAlex(http), SemanticScholar(http),
                     s2_budget=run_budget("s2", budget) if budget is not None else None)


# ---- the stage ------------------------------------------------------------------------------
class Watchlist:
    """Add tonight's survivors, attach signals, expire, refresh, criticise, pick."""
    name, final = "watchlist", False

    def __init__(self, storage, cfg: dict, refresher_factory=None):
        self.s, self.cfg = storage, cfg
        # default_refresher is looked up when called, so tests can patch it (with a cfg argument)
        self.refresher_factory = refresher_factory or (lambda: default_refresher(cfg))

    def start(self, night, stage, now):
        n = night["night"]
        nd = date.fromisoformat(n)
        pre = f"nights/{n}/"
        survivors, _ = self.s.get_json("job", pre + "survivors.json")
        updates, _ = self.s.get_json("job", pre + "signals.json")
        counts: Counter = Counter()

        shards: dict[str, dict] = {}
        for key, _size in self.s.list("job", PREFIX):
            name = key.removeprefix(PREFIX).removesuffix(".json")
            if len(name) == 10 and name[4] == "-":
                shards[name] = self.s.get_json("job", key)[0] or {}
        changed: set[str] = set()

        # 1. tonight's survivors (a re-run of this stage rebuilds tonight's shard the same way)
        gone_before = set(self.s.get_json("job", RETRACTED_KEY)[0] or [])
        before = {sn: _fp(sh) for sn, sh in shards.items()}
        tonight = shards.setdefault(n, {})
        rows_by_key = {k: (sn, r) for sn, sh in shards.items() for k, r in sh.items()}
        for d in (survivors or {}).values():
            if d["key"] in gone_before:
                counts["retracted_skipped"] += 1
                continue
            if d["key"] in rows_by_key and rows_by_key[d["key"]][0] != n:
                counts["already_listed"] += 1
                add_signals(rows_by_key[d["key"]][1], d.get("signals") or [])
                changed.add(rows_by_key[d["key"]][0])
                continue
            row = tonight.get(d["key"]) or new_row(d, n)
            add_signals(row, d.get("signals") or [])
            tonight[d["key"]] = row
            rows_by_key[d["key"]] = (n, row)
            counts[f"added:{row['group']}"] += 1

        # 2. signals for papers judged on earlier nights
        for key, sigs in (updates or {}).items():
            if key in rows_by_key:
                sn, row = rows_by_key[key]
                if add_signals(row, sigs):
                    counts["signals_attached"] += 1
                    changed.add(sn)
            else:
                counts["signals_for_unlisted"] += 1      # dropped by the junk filter, or expired

        # 3. expiry
        for sn, sh in shards.items():
            for k in [k for k, r in sh.items() if (nd - date.fromisoformat(r["entered"])).days > window_days(r["group"], self.cfg)]:
                counts[f"expired:{sh[k]['group']}"] += 1
                del sh[k]
                changed.add(sn)

        # 4. refresh what's due
        rows = [r for sh in shards.values() for r in sh.values()]
        ref = self.refresher_factory()
        w = self.cfg["watchlist"]
        due_oa = [r for r in rows if _due(r, "openalex", nd, self.cfg)]
        due_s2 = [r for r in rows if _due(r, "s2", nd, self.cfg)]
        due_cr = [r for r in rows if r["ids"].get("doi") and not r["ids"]["doi"].lower().startswith("10.48550/")
                  and _due(r, "crossref", nd, self.cfg) and (r["checked"].get("crossref") or _spread(r["key"], w["crossref_every_days"], nd))]
        # HF has a nightly cap: never-checked rows first (newest first), then the longest unchecked
        due_hf = sorted((r for r in rows if r["ids"].get("arxiv") and r["group"] in w["hf_groups"]
                         and _due(r, "hf", nd, self.cfg)), key=lambda r: r["entered"], reverse=True)
        due_hf = sorted(due_hf, key=lambda r: r["checked"].get("hf") or "")[: w["hf_max_per_night"]]
        retracted: list[str] = []
        for r, d in _pairs(due_oa, ref.openalex(due_oa)):
            r["checked"]["openalex"] = n
            if d is None:
                counts["missing:openalex"] += 1
                continue
            r["ids"]["openalex"] = r["ids"].get("openalex") or d["openalex"]
            if not r["cites"] or r["cites"][-1][1] != d["cited_by"]:
                r["cites"].append([n, d["cited_by"]])
            if d["accepted"] and not r["accepted"] and r["venue_type"] not in ("journal", "conference"):
                r["accepted"] = {"type": d["accepted"], "night": n}
                counts["accepted_now"] += 1
            if d["retracted"]:
                retracted.append(r["key"])
            counts["refreshed:openalex"] += 1
        for r, d in _pairs(due_s2, ref.s2_counts(due_s2)):
            r["checked"]["s2"] = n
            if d is None:
                counts["missing:s2"] += 1
                continue
            r["influential"] = d["influential"]
            counts["refreshed:s2"] += 1
        for r, d in _pairs(due_cr, ref.crossref(due_cr)):
            r["checked"]["crossref"] = n
            if d is None:
                counts["missing:crossref"] += 1
                continue
            if apply_criticism(r, d["updates"], d["relations"]) == "retracted":
                retracted.append(r["key"])
            counts["refreshed:crossref"] += 1
        for r, d in _pairs(due_hf, ref.hf(due_hf)):
            r["checked"]["hf"] = n
            r["reuse"] = d
            counts["refreshed:hf"] += 1
        counts.update({f"refresh_failed:{k}": v for k, v in ref.failed.items() if v})
        counts.update({f"refresh_skipped:{k}": v for k, v in (getattr(ref, "skipped", None) or {}).items() if v})
        usage = getattr(ref, "usage", None)
        if callable(usage):
            counts.update(usage())                        # OpenAlex calls, cost, daily budget

        # 5. retracted rows leave the list (requirements §3: excluded, including items shown)
        if retracted:
            gone = set(retracted)
            for sh in shards.values():
                for k in [k for k in sh if k in gone]:
                    counts[f"retracted:{sh[k]['group']}"] += 1
                    del sh[k]
            old, _ = self.s.get_json("job", RETRACTED_KEY)
            self.s.put_json("job", RETRACTED_KEY, sorted(set(old or []) | gone))

        # 6. picks: expert (fresh) now; proven once S5's bars are in config
        picks, picks_etag = self.s.get_json("job", pre + "picks.json")
        picks = picks or {}
        for sn, sh in shards.items():
            for k, r in sh.items():
                if r["picked"] or k in picks:                 # made once; another stage's pick stands
                    continue
                kind, reason = None, None
                if r["signals"] and filters.nominated(_FakeCand(_signals(r)), self.cfg):
                    kind, reason = "expert", expert_reason(r)
                else:
                    reason = proven(r, bar(r["group"], self.cfg))
                    kind = "proven" if reason else None
                if kind:
                    r["picked"] = {"night": n, "kind": kind}
                    picks[k] = {"key": k, "group": r["group"], "lane": "fresh" if kind == "expert" else "proven",
                                "why_picked": {"kind": kind, "reason": reason}, "criticism": r["criticism"],
                                "shard": sn}
                    counts[f"picks:{kind}"] += 1
                    changed.add(sn)
        self.s.put_json("job", pre + "picks.json", picks)

        # 7. write
        changed |= {sn for sn, sh in shards.items() if before.get(sn) != _fp(sh)}
        for sn in sorted(changed):
            if shards.get(sn):
                self.s.put_json("job", f"{PREFIX}{sn}.json", shards[sn])
            elif sn in before:                              # emptied (expiry, retraction)
                self.s.delete("job", f"{PREFIX}{sn}.json")
        rows = [r for sh in shards.values() for r in sh.values()]
        counts["rows"] = len(rows)
        counts.update(f"rows:{r['group']}" for r in rows)
        counts["with_commentary"] = sum(1 for r in rows if any(s["tier"] < 5 for s in r["signals"]))
        counts["with_citations"] = sum(1 for r in rows if cited_gain(r) > 0)
        counts["with_influential"] = sum(1 for r in rows if (r["influential"] or 0) > 0)
        counts["with_reuse"] = sum(1 for r in rows if sum((r["reuse"] or {}).values()))
        counts["accepted"] = sum(1 for r in rows if r["accepted"])
        counts.update(f"criticism:{r['criticism']}" for r in rows if r["criticism"])
        stage["counts"] = dict(sorted(counts.items()))
        stage["note"] = (f"{counts['rows']} rows, +{sum(v for k, v in counts.items() if k.startswith('added:'))}"
                         f" added, -{sum(v for k, v in counts.items() if k.startswith('expired:'))} expired, "
                         f"{sum(v for k, v in counts.items() if k.startswith('picks:'))} picks")
        return None

    def check(self, night, stage, now):
        return True


class _FakeCand:
    """filters.nominated reads only .signals."""

    def __init__(self, signals):
        self.signals = signals


def _fp(shard: dict) -> str:
    return hashlib.sha1(json.dumps(shard, sort_keys=True).encode()).hexdigest()


def _pairs(rows: list[dict], data: dict):
    for r in rows:
        if r["key"] in data:
            yield r, data[r["key"]]
