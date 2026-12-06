"""Crossref retraction check.

Verified 2026-12-05 (crossref.org docs): a retracted work carries `updated-by` entries whose
`type` is "retraction" (source "publisher" or "retraction-watch"). Several `doi:` filters in one
request act as OR. Public pool: 1 filter request/s. `mailto` (polite pool) is optional and read
from CROSSREF_MAILTO; it is never logged or cached.
"""

from __future__ import annotations

import logging
import os

from ..http import Http, HttpError

log = logging.getLogger(__name__)
API = "https://api.crossref.org/v1/works"
CHUNK = 50   # DOIs per request; no documented maximum, kept small


def retracted(http: Http, dois: list[str]) -> set[str]:
    """The subset of `dois` (lower-case) that Crossref marks as retracted (or withdrawn)."""
    out: set[str] = set()
    mailto = os.environ.get("CROSSREF_MAILTO")
    for i in range(0, len(dois), CHUNK):
        chunk = dois[i:i + CHUNK]
        params = {"filter": ",".join(f"doi:{d}" for d in chunk), "select": "DOI,updated-by",
                  "rows": len(chunk)}
        if mailto:
            params["mailto"] = mailto
        try:
            res = http.get(API, params=params, expect_json=True)
        except HttpError as e:
            log.warning("crossref check failed for %d dois: %s", len(chunk), e)
            continue
        out |= retracted_in(res)
    return out


def reference_dois(http: Http, doi: str) -> list[str]:
    """DOIs a work cites, in order (used for APS Physics, whose pages refuse scripts: a Synopsis
    cites the paper it covers; Viewpoints cite it among background references)."""
    try:
        res = http.get(f"{API}/{doi}", expect_json=True)
    except HttpError as e:
        log.info("crossref references failed: %s", e)
        return []
    return [r["DOI"].lower() for r in (res.get("message") or {}).get("reference") or [] if r.get("DOI")]


def retracted_in(res: dict) -> set[str]:
    out = set()
    for w in (res.get("message") or {}).get("items", []):
        for u in w.get("updated-by") or []:
            if (u.get("type") or "").lower() in ("retraction", "withdrawal"):
                out.add(w["DOI"].lower())
    return out
