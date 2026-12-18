"""OpenAlex: journal firehose (list + filter) and single-work lookups by DOI.

Verified against help.openalex.org (2026-12-05):
- key as `api_key` query param; a free key gives $1/day of usage.
- single entity by ID/DOI: free; list+filter: $0.10 per 1,000 calls (one call per page of <= 100).
- usage is reported in `meta.cost_usd` and X-RateLimit-* headers; we sum `meta.cost_usd` per call.
  Re-checked 2026-12-17 (help.openalex.org/api/authentication): every response carries
  X-RateLimit-Limit ("your total daily budget"), X-RateLimit-Remaining ("remaining for today"),
  X-RateLimit-Credits-Used ("cost of this request") and X-RateLimit-Reset (seconds to midnight UTC).
  Units: credits, not USD. help.openalex.org/api/errors shows `X-RateLimit-Limit: 10000` with
  `X-RateLimit-Credits-Used: 1` and says error responses cost "0 credits"; access/example-costs
  prices a list call at 1 credit = $0.0001 (so the free $1/day is 10,000 credits). `meta.cost_usd`
  is in USD. `usage_counts` puts the night's calls, cost and the last Limit/Remaining seen into the
  run log, the headers under *_credits keys (credits / 1e4 = USD, the scale of openalex_usd_x1e4).
- `is_retracted` is on every work. Measured 2026-12-07: a list call filtered by DOI returns a
  retracted work with is_retracted true (an earlier note here said lists drop them; not so).
- abstracts only as `abstract_inverted_index`.
"""

from __future__ import annotations

import logging
import math
import os
import re
from datetime import date, timedelta
from urllib.parse import urlsplit

from ..http import Http, HttpError
from ..models import Candidate, norm_arxiv

log = logging.getLogger(__name__)
BASE = "https://api.openalex.org"
SELECT = ("id,doi,title,display_name,abstract_inverted_index,publication_date,type,primary_topic,"
          "topics,primary_location,locations,is_retracted")
TOPICS_SELECT = "id,doi,primary_topic,topics"
MAX_OR = 100        # values in one OR filter (measured 2026-12-07: 100 arXiv DOIs in one call)
# Default journal scope; config/pipeline.yaml (scope.openalex_fields) overrides it.
DEFAULT_FIELDS = ["17", "31", "26", "22", "21", "25"]

HOST = urlsplit(BASE).netloc
# usage headers read into the run log (the last response's values: today's budget as of the run's
# end). OpenAlex reports them in credits (1 credit = $0.0001; see the module docstring).
USAGE_HEADERS = {"x-ratelimit-limit": "openalex_day_limit_credits",
                 "x-ratelimit-remaining": "openalex_day_remaining_credits"}


def usage_counts(oa, http) -> dict:
    """OpenAlex usage for the run log's counts: network calls (retries included), list calls,
    cost from meta.cost_usd (x1e4, an int like the collect stage's other money counts) and the
    daily budget headers in credits, as OpenAlex reports them. Numbers only: never a URL, a key or
    a header other than the two named above. Tolerates test fakes without counters."""
    out = {"openalex_calls": int((getattr(http, "calls", None) or {}).get(HOST, 0)),
           "openalex_list_calls": int(getattr(oa, "list_calls", 0) or 0),
           "openalex_usd_x1e4": round(float(getattr(oa, "cost_usd", 0.0) or 0.0) * 1e4)}
    seen = (getattr(http, "headers_seen", None) or {}).get(HOST) or {}
    for header, key in USAGE_HEADERS.items():
        try:
            v = round(float(seen[header]), 4)
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(v):                         # "inf"/"nan" would not survive JSON
            out[key] = int(v) if v.is_integer() else v
    return out


class OpenAlex:
    def __init__(self, http: Http, api_key: str | None = None):
        self.http = http
        self.api_key = api_key or os.environ.get("OPENALEX_API_KEY")
        self.cost_usd = 0.0          # usage from meta.cost_usd, this run (cache hits cost nothing)
        self.list_calls = 0

    def _params(self, **kw) -> dict:
        p = {k: v for k, v in kw.items() if v is not None}
        if self.api_key:
            p["api_key"] = self.api_key
        return p

    def _get(self, path: str, **kw) -> dict:
        hits_before = sum(self.http.cache_hits.values())
        data = self.http.get(BASE + path, params=self._params(**kw), expect_json=True)
        if sum(self.http.cache_hits.values()) == hits_before:     # a real network call
            self.cost_usd += float((data.get("meta") or {}).get("cost_usd") or 0.0)
        return data

    def journal_filter(self, day_from: date, day_to: date, fields: list[str] | None = None) -> str:
        f = "|".join(fields or DEFAULT_FIELDS)
        return (f"primary_topic.field.id:{f},from_publication_date:{day_from},"
                f"to_publication_date:{day_to},type:article,primary_location.source.type:journal")

    def count_by_day(self, day_from: date, day_to: date, fields: list[str] | None = None) -> dict:
        """Works per publication date: one per_page=1 call per day (OpenAlex can't group by
        date fields; measured 2026-12-05: "Cannot group by date, number, or search fields")."""
        out = {}
        d = day_from
        while d <= day_to:
            data = self._get("/works", filter=self.journal_filter(d, d, fields), per_page=1)
            out[d.isoformat()] = (data.get("meta") or {}).get("count", 0)
            d += timedelta(days=1)
        return out

    def count_by_field(self, day_from: date, day_to: date, fields: list[str] | None = None) -> dict:
        """One group_by call: works per OpenAlex field."""
        data = self._get("/works", filter=self.journal_filter(day_from, day_to, fields),
                         group_by="primary_topic.field.id")
        return {g.get("key_display_name") or g["key"]: g["count"] for g in data.get("group_by", [])}

    def works(self, filt: str, max_items: int | None = None):
        """Cursor-page any /works filter (the group lanes build theirs in groups.py)."""
        cursor, n = "*", 0
        while cursor:
            data = self._get("/works", filter=filt, select=SELECT, per_page=100, cursor=cursor)
            self.list_calls += 1
            results = data.get("results", [])
            for w in results:
                yield work_to_candidate(w, firehose=True)
                n += 1
                if max_items and n >= max_items:
                    return
            if not results:
                return
            cursor = (data.get("meta") or {}).get("next_cursor")

    def topics_for_arxiv(self, arxiv_ids: list[str]) -> dict[str, tuple[list[str], list[str]]]:
        """OpenAlex topics for arXiv papers, by their DataCite DOI (10.48550/arxiv.<id>), 100 per
        list call. Returns {arxiv_id: (topic_ids, subfield_ids)}; new papers OpenAlex hasn't
        indexed yet are missing (the run log counts them)."""
        out = {}
        for i in range(0, len(arxiv_ids), MAX_OR):
            chunk = arxiv_ids[i:i + MAX_OR]
            dois = "|".join(f"10.48550/arxiv.{a}" for a in chunk)
            data = self._get("/works", filter=f"doi:{dois}", select=TOPICS_SELECT, per_page=MAX_OR)
            self.list_calls += 1
            for w in data.get("results", []):
                doi = (w.get("doi") or "").lower()
                m = re.search(r"10\.48550/arxiv\.(.+)$", doi)
                if m:
                    out[norm_arxiv(m.group(1))] = _topics(w)
        return out

    def journal_works(self, day_from: date, day_to: date, fields: list[str] | None = None,
                      max_items: int | None = None, sample_seed: int | None = None):
        """Cursor-page the journal firehose. With sample_seed, OpenAlex's `sample` returns a
        random sample of max_items (same seed = same sample)."""
        params = dict(filter=self.journal_filter(day_from, day_to, fields), select=SELECT,
                      per_page=100)
        if sample_seed is not None and max_items:
            params.update(sample=max_items, seed=sample_seed)
        cursor, n = "*", 0
        while cursor:
            if sample_seed is not None:
                data = self._get("/works", page=(n // 100) + 1, **params)
            else:
                data = self._get("/works", cursor=cursor, **params)
            self.list_calls += 1
            results = data.get("results", [])
            for w in results:
                yield work_to_candidate(w, firehose=True)
                n += 1
                if max_items and n >= max_items:
                    return
            if not results:
                return
            cursor = (data.get("meta") or {}).get("next_cursor") if sample_seed is None else "page"

    def by_doi(self, doi: str) -> Candidate | None:
        """Free single-entity lookup (used for papers that commentary links to)."""
        try:
            w = self._get(f"/works/https://doi.org/{doi}", select=SELECT)
        except HttpError as e:
            log.info("openalex doi lookup failed: %s", str(e).split(":", 1)[0])   # no paper id in logs
            return None
        return work_to_candidate(w, firehose=False)


DETAILS_SELECT = ("id,doi,title,display_name,abstract_inverted_index,publication_date,authorships,ids,"
                  "best_oa_location,primary_location")
_PMCID = re.compile(r"(PMC\d+)", re.I)


def details(oa: "OpenAlex", *, doi: str | None = None, arxiv_id: str | None = None,
            openalex_id: str | None = None) -> dict | None:
    """What the card stage needs about one paper (#57), by a free single-entity lookup: authors,
    abstract, journal, PubMed Central id (for its JATS full text) and the open-access PDF.
    Field names checked against help.openalex.org/data/works/attributes (2026-12-17): `ids.pmcid`,
    `best_oa_location` (a Location: `pdf_url`), `authorships[].author.display_name`.
    None when the work isn't found. arXiv papers are looked up by their arXiv DOI."""
    if openalex_id:
        path = f"/works/{openalex_id.rsplit('/', 1)[-1]}"
    elif doi:
        path = f"/works/https://doi.org/{doi}"
    elif arxiv_id:
        path = f"/works/https://doi.org/10.48550/arXiv.{norm_arxiv(arxiv_id)}"
    else:
        return None
    try:
        w = oa._get(path, select=DETAILS_SELECT)
    except HttpError as e:
        if e.status == 404:
            return None
        raise
    pmcid = _PMCID.search(str((w.get("ids") or {}).get("pmcid") or ""))
    best = w.get("best_oa_location") or {}
    src = (w.get("primary_location") or {}).get("source") or {}
    return {"authors": [((a.get("author") or {}).get("display_name") or "").strip()
                        for a in w.get("authorships") or [] if (a.get("author") or {}).get("display_name")],
            "abstract": abstract_from_index(w.get("abstract_inverted_index")),
            "title": w.get("title") or w.get("display_name") or "",
            "journal": src.get("display_name") if src.get("type") == "journal" else "",
            "pmcid": pmcid.group(1).upper() if pmcid else None,
            "oa_pdf_url": best.get("pdf_url") or None,
            "openalex_id": (w.get("id") or "").rsplit("/", 1)[-1] or None}


def abstract_from_index(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = {}
    for word, idxs in inv.items():
        for i in idxs:
            pos[i] = word
    return " ".join(pos[i] for i in sorted(pos))


_ARXIV_IN_URL = re.compile(r"arxiv\.org/(?:abs|pdf)/([^\s?#]+)", re.I)


def _topics(w: dict) -> tuple[list[str], list[str]]:
    """(topic ids, subfield ids), primary topic first."""
    ts = [w.get("primary_topic")] + list(w.get("topics") or [])
    ids, subs = [], []
    for t in ts:
        if not t or not t.get("id"):
            continue
        tid = t["id"].rsplit("/", 1)[-1]
        if tid in ids:
            continue
        ids.append(tid)
        subs.append(((t.get("subfield") or {}).get("id") or "").rsplit("/", 1)[-1])
    return ids, subs


def work_to_candidate(w: dict, firehose: bool) -> Candidate:
    pt = w.get("primary_topic") or {}
    loc = w.get("primary_location") or {}
    src = loc.get("source") or {}
    arxiv = None
    for l in w.get("locations") or []:
        m = _ARXIV_IN_URL.search(l.get("landing_page_url") or "")
        if m:
            arxiv = norm_arxiv(m.group(1))
            break
    pub = w.get("publication_date")
    return Candidate(
        title=w.get("title") or w.get("display_name") or "",
        source="openalex",
        doi=(w.get("doi") or "").replace("https://doi.org/", "") or None,
        openalex_id=(w.get("id") or "").rsplit("/", 1)[-1] or None,
        arxiv_id=arxiv,
        abstract=abstract_from_index(w.get("abstract_inverted_index")),
        published=date.fromisoformat(pub) if pub else None,
        venue=src.get("display_name") or "",
        publisher=src.get("host_organization_name") or "",
        topics=[x for x in [(pt.get("field") or {}).get("display_name"),
                            (pt.get("subfield") or {}).get("display_name")] if x],
        topic_ids=_topics(w)[0],
        topic_subfields=_topics(w)[1],
        venue_type=src.get("type") or "",
        work_type=w.get("type") or "",
        in_firehose=firehose,
        is_retracted=bool(w.get("is_retracted")),
    )
