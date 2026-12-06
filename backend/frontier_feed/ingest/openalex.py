"""OpenAlex: journal firehose (list + filter) and single-work lookups by DOI.

Verified against help.openalex.org (2026-12-05):
- key as `api_key` query param; a free key gives $1/day of usage.
- single entity by ID/DOI: free; list+filter: $0.10 per 1,000 calls (one call per page of <= 100).
- usage is reported in `meta.cost_usd` and X-RateLimit-* headers; we sum `meta.cost_usd` per call.
- retracted works are "pulled" from lists by default; single lookups carry `is_retracted`.
- abstracts only as `abstract_inverted_index`.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import date, timedelta

from ..http import Http, HttpError
from ..models import Candidate, norm_arxiv

log = logging.getLogger(__name__)
BASE = "https://api.openalex.org"
SELECT = ("id,doi,title,display_name,abstract_inverted_index,publication_date,type,primary_topic,"
          "primary_location,locations,is_retracted")
# OpenAlex field ids (from /fields, 2026-12-05): Computer Science 17, Physics and Astronomy 31,
# Mathematics 26, Engineering 22, Energy 21, Materials Science 25.
DEFAULT_FIELDS = ["17", "31", "26", "22", "21", "25"]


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
            log.info("openalex doi lookup failed: %s", e)
            return None
        return work_to_candidate(w, firehose=False)


def abstract_from_index(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = {}
    for word, idxs in inv.items():
        for i in idxs:
            pos[i] = word
    return " ".join(pos[i] for i in sorted(pos))


_ARXIV_IN_URL = re.compile(r"arxiv\.org/(?:abs|pdf)/([^\s?#]+)", re.I)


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
        work_type=w.get("type") or "",
        in_firehose=firehose,
        is_retracted=bool(w.get("is_retracted")),
    )
