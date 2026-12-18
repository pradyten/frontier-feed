"""Spike S5 (#35): cohorts and the judge pool.

arXiv papers come from the arXiv API (export.arxiv.org/api/query) with
`search_query=(cat:A OR cat:B ...) AND submittedDate:[YYYYMMDD0000 TO YYYYMMDD2359]`, one query per
day, paged with start/max_results (verified 2026-12-16 at info.arxiv.org/help/api/user-manual:
submittedDate ranges in GMT, max_results <= 2000 per call, 30,000 per query, 3 s between calls;
<published> is the v1 date). OAI-PMH, which the nightly job uses, can't select by submission date:
its datestamp is a record's *last* change, so a past window either misses every paper revised
later (biasing against accepted, revised papers) or means harvesting every change since then.

Journal and preprint-server papers come from OpenAlex with the pipeline's own filters
(groups.journal_filters), so the cohorts match what the nightly job would have seen; OpenAlex
topics for arXiv papers come from the same lookup the job uses. Groups come from metadata
(groups.assign), never from a model.

Records (data/s5/cohorts/<name>.jsonl) keep the paper's metadata plus authors (for the judge's
J1 setup and the memorisation probe). Logs carry counts only.
"""

from __future__ import annotations

import logging
import random
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import date, datetime, timedelta

from frontier_feed import groups
from frontier_feed.ingest.openalex import OpenAlex
from frontier_feed.models import Candidate, norm_arxiv

log = logging.getLogger("s5.cohorts")
API = "https://export.arxiv.org/api/query"
NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom",
      "opensearch": "http://a9.com/-/spec/opensearch/1.1/"}


# ---- arXiv API -----------------------------------------------------------------------------------
def active_categories(cfg: dict) -> list[str]:
    cats = set()
    for g in groups.active(cfg).values():
        cats |= set(g.get("arxiv") or [])
    return sorted(cats)


def day_query(cats: list[str], d: date) -> str:
    s = d.strftime("%Y%m%d")
    return "(" + " OR ".join(f"cat:{c}" for c in cats) + f") AND submittedDate:[{s}0000 TO {s}2359]"


def parse_feed(xml: str) -> tuple[list[dict], int]:
    """(records, opensearch:totalResults). Each record: {"c": Candidate fields, "authors": [...]}."""
    root = ET.fromstring(xml)
    tot = root.find("opensearch:totalResults", NS)
    total = int(tot.text) if tot is not None and tot.text else 0
    out = []
    for e in root.iterfind("atom:entry", NS):
        m = re.search(r"arxiv\.org/abs/(.+)$", _t(e, "atom:id"))
        if not m:
            continue
        pub = _t(e, "atom:published")
        prim = e.find("arxiv:primary_category", NS)
        cats = [prim.get("term")] if prim is not None else []
        cats += [c.get("term") for c in e.iterfind("atom:category", NS) if c.get("term") not in cats]
        authors = []
        for a in e.iterfind("atom:author", NS):
            name = _t(a, "atom:name")
            aff = [x.text.strip() for x in a.iterfind("arxiv:affiliation", NS) if x.text]
            authors.append({"name": name, "affiliations": aff})
        c = Candidate(title=_t(e, "atom:title"), source="arxiv", arxiv_id=norm_arxiv(m.group(1)),
                      doi=_t(e, "arxiv:doi") or None, abstract=_t(e, "atom:summary"),
                      published=datetime.fromisoformat(pub.replace("Z", "+00:00")).date() if pub else None,
                      categories=cats, work_type="preprint", in_firehose=True)
        out.append({"c": _cdict(c), "authors": authors, "journal_ref": _t(e, "arxiv:journal_ref")})
    return out, total


def _t(el, path: str) -> str:
    x = el.find(path, NS)
    return re.sub(r"\s+", " ", x.text).strip() if x is not None and x.text else ""


def _cdict(c: Candidate) -> dict:
    d = asdict(c)
    d["published"] = c.published.isoformat() if c.published else None
    return d


def harvest_arxiv(http, cats: list[str], days: list[date], page: int) -> list[dict]:
    out, seen = [], set()
    for d in days:
        start, total = 0, None
        while total is None or start < total:
            xml = http.get(API, params={"search_query": day_query(cats, d), "start": start,
                                        "max_results": page, "sortBy": "submittedDate",
                                        "sortOrder": "ascending"})
            recs, total = parse_feed(xml)
            if not recs and start < total:
                # an empty page inside the result set is usually transient: fetch it once more,
                # uncached (a cached empty page would truncate every re-run)
                xml = http.get(API, cache=False, params={"search_query": day_query(cats, d), "start": start,
                                                         "max_results": page, "sortBy": "submittedDate",
                                                         "sortOrder": "ascending"})
                recs, total = parse_feed(xml)
                if not recs:
                    log.warning("arxiv %s: empty page at %d of %d; day truncated", d, start, total)
            if not recs:
                break
            for r in recs:
                if r["c"]["arxiv_id"] not in seen:
                    seen.add(r["c"]["arxiv_id"])
                    out.append(r)
            start += page
        log.info("arxiv %s: %s papers", d, total)
    return out


def lookup_arxiv(http, ids: list[str]) -> list[dict]:
    """Records for arXiv ids (curated positives), 100 per call."""
    out = []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        xml = http.get(API, params={"id_list": ",".join(chunk), "max_results": len(chunk)})
        out.extend(parse_feed(xml)[0])
    return out


# ---- OpenAlex: journals, preprint servers, topics -------------------------------------------------
def harvest_openalex(oa: OpenAlex, cfg: dict, d0: date, d1: date) -> list[dict]:
    out = []
    for lane, filt in groups.journal_filters(cfg, d0, d1, by="publication").items():
        n = 0
        for c in oa.works(filt):
            out.append({"c": _cdict(c), "authors": [], "lane": lane})
            n += 1
        log.info("openalex %s %s..%s: %d works", lane.split(":")[0], d0, d1, n)
    return out


def add_topics(oa: OpenAlex, recs: list[dict]) -> int:
    ids = [r["c"]["arxiv_id"] for r in recs if r["c"].get("arxiv_id") and not r["c"].get("topic_ids")]
    topics = oa.topics_for_arxiv(ids) if ids else {}
    for r in recs:
        t = topics.get(r["c"].get("arxiv_id"))
        if t:
            r["c"]["topic_ids"], r["c"]["topic_subfields"] = list(t[0]), list(t[1])
    return len(topics)


def cand(r: dict) -> Candidate:
    from frontier_feed import store
    return store.candidate_from_dict(r["c"])


def assign_groups(recs: list[dict], cfg: dict) -> list[dict]:
    """Keep records that match an active group, with the group set (metadata only)."""
    out = []
    for r in recs:
        g = groups.assign(cand(r), cfg)
        if g:
            r["c"]["group"] = g
            out.append(r)
    return out


def dedupe(recs: list[dict]) -> list[dict]:
    """One record per paper: an arXiv record wins over an OpenAlex one with the same DOI."""
    seen, out = set(), []
    for r in sorted(recs, key=lambda r: 0 if r["c"].get("source") == "arxiv" else 1):
        keys = cand(r).keys()
        if any(k in seen for k in keys):
            continue
        seen |= set(keys)
        out.append(r)
    return out


def sample_by_group(recs: list[dict], sizes: dict[str, int], seed: int) -> tuple[list[dict], dict]:
    """Seeded random sample per group; a group with fewer papers takes all. Returns
    (sample, {group: population count}) — the population count scales picks/day to a real night."""
    by = defaultdict(list)
    for r in recs:
        by[r["c"]["group"]].append(r)
    out, pop = [], {}
    for g, rs in sorted(by.items()):
        pop[g] = len(rs)
        rs = sorted(rs, key=lambda r: cand(r).key)
        random.Random(f"{seed}:{g}").shuffle(rs)
        out.extend(rs[: sizes.get(g, 0)])
    return out, pop


def days_between(d0: date, d1: date, stride: int = 1, always: tuple[date, date] | None = None) -> list[date]:
    days, d, i = [], d0, 0
    while d <= d1:
        if i % stride == 0 or (always and always[0] <= d <= always[1]):
            days.append(d)
        d += timedelta(days=1)
        i += 1
    return days


def week_of(published: str | None, weeks: list[list[str]]) -> int | None:
    if not published:
        return None
    for i, (a, b) in enumerate(weeks):
        if a <= published <= b:
            return i
    return None


def counts(recs: list[dict]) -> dict:
    return dict(Counter(r["c"]["group"] for r in recs))
