"""Semantic Scholar: related papers for triage, and abstracts that other sources lack.

Verified 2026-12-05 (OpenAPI specs at api.semanticscholar.org): key in the `x-api-key` header,
~1 request/s with an introductory key; POST /graph/v1/paper/batch takes <= 500 ids
(ARXIV:..., DOI:...), `fields` in the query string; recommendations
GET /recommendations/v1/papers/forpaper/{id}?from=recent|all-cs&limit&fields.
Measured: the `recent` pool returns maths papers for a maths paper (not CS-only).
Re-checked 2026-12-17 (semanticscholar.org/product/api; graph/v1/swagger.json): "introductory rate
limit for an API key is 1 RPS on all endpoints"; the key "must be set in the header x-api-key
(case-sensitive)"; /paper/batch takes 500 ids and returns at most 10 MB and 9999 citations per
call. Neither page documents Retry-After or a backoff; the Http client honours Retry-After when
sent and backs off exponentially otherwise (pacing and retries: config `watchlist.s2`, #55).
"""

from __future__ import annotations

import logging
import os

from ..http import Http, HttpError
from ..models import Candidate

log = logging.getLogger(__name__)
GRAPH = "https://api.semanticscholar.org/graph/v1"
RECS = "https://api.semanticscholar.org/recommendations/v1"


def s2_id(c: Candidate) -> str | None:
    if c.arxiv_id:
        return "ARXIV:" + c.arxiv_id
    if c.doi:
        return "DOI:" + c.doi
    return None


class SemanticScholar:
    def __init__(self, http: Http, api_key: str | None = None):
        self.http = http
        key = api_key or os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
        self.headers = {"x-api-key": key} if key else {}
        self.stats = {"recs": 0, "refs_fallback": 0, "none": 0}

    def batch(self, ids: list[str], fields: str = "title,abstract,references.title") -> dict[str, dict]:
        """{s2 id: record} for ids S2 knows; 500 per call."""
        out = {}
        for _, recs in self.batch_blocks(ids, fields):
            out.update(recs)
        return out

    def batch_blocks(self, ids: list[str], fields: str = "title,abstract,references.title",
                     give_up_at: float | None = None):
        """Yields (block ids, {s2 id: record}) one block of <= 500 at a time, so callers can write
        each block to disk and drop it. A failed block (after the Http client's retries) yields an
        empty dict (logged, counted in failed_blocks). give_up_at (time.monotonic()) bounds the
        retry sleeps; a block whose retries it cut short is counted in budget_blocks instead (the
        time ran out: not a sign the source is down)."""
        self.failed_blocks = self.budget_blocks = 0
        kw = {"give_up_at": give_up_at} if give_up_at is not None else {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            try:
                res = self.http.post(GRAPH + "/paper/batch", params={"fields": fields},
                                     json_body={"ids": chunk}, headers=self.headers, expect_json=True, **kw)
            except HttpError as e:
                if e.budget_spent:
                    log.info("s2 batch block stopped: the time budget is spent")
                    self.budget_blocks += 1
                else:
                    log.warning("s2 batch block failed: %s", e)
                    self.failed_blocks += 1
                yield chunk, {}
                continue
            yield chunk, {sid: rec for sid, rec in zip(chunk, res) if rec}

    def recommendations(self, sid: str, limit: int) -> list[dict]:
        try:
            d = self.http.get(f"{RECS}/papers/forpaper/{sid}",
                              params={"from": "recent", "limit": limit, "fields": "title,abstract"},
                              headers=self.headers, expect_json=True)
        except HttpError as e:
            log.info("s2 recommendations failed: %s", e)
            return []
        return d.get("recommendedPapers") or []

    def related(self, c: Candidate, limit: int, batch_rec: dict | None) -> tuple[list[dict], str]:
        """Related papers: recommendations first, else the paper's references (titles only)."""
        sid = s2_id(c)
        if sid:
            recs = self.recommendations(sid, limit)
            if recs:
                self.stats["recs"] += 1
                return recs[:limit], "recommendations"
        refs = [r for r in ((batch_rec or {}).get("references") or []) if r.get("title")]
        if refs:
            self.stats["refs_fallback"] += 1
            return refs[:limit], "references"
        self.stats["none"] += 1
        return [], "none"
