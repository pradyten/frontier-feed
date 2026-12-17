"""Journal commentary (News & Views) from OpenAlex, with the companion paper from its references.

nature.com serves GitHub's runners a bot-check page (Dev run, 17 Dec 2026), so the job never loads
nature.com pages (owner decision 2026-12-17). The same pieces are in OpenAlex: the journal is the
work's `primary_location.source.id`, and the commentary's references are its `referenced_works`.

Facts this adapter relies on (measured with the OpenAlex API, 17 Dec 2026):
- Nature Machine Intelligence: `type:other` in 2026 = 21 works, the same 21 News & Views the
  journal's own listing shows, with the same dates.
- Nature Medicine: `type:other` in 2026 = 70 works against 49 News & Views on the listing, so about
  7 in 10 are N&V; the rest are other short pieces. DOIs of research papers and N&V both start
  s41591; the journal's news (d41591) isn't `type:other`.
- Nature: news, N&V and Research Highlights are all `type:other` with d41586 DOIs, and neither
  OpenAlex nor Crossref has a field that tells them apart.
- OpenAlex's `publication_date` can be the issue date (three Nature Medicine N&V that appeared on
  3, 4 and 10 Dec carry 2026-12-01), and new works take a day or more to be indexed. So each
  night looks back `lookback_days`; the watch list deduplicates signals by (source, url).
- The companion paper is the commentary's most recent reference: on the 4 November items it was
  published the same day or within 4 weeks, while background references were years older. One of
  the 4 cites its companion with a malformed DOI in the publisher's deposit, so neither OpenAlex
  nor Crossref resolves it.

Filters used (help.openalex.org, via Context7, 17 Dec 2026): `primary_location.source.id`,
`type`, `from_publication_date`, `to_publication_date`, `cited_by` (works a given work cites),
and `select`. List calls cost $0.10 per 1,000; a night makes one per source plus one per item.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from ..http import Http, HttpError, describe
from ..models import norm_arxiv, norm_doi

log = logging.getLogger(__name__)
ARXIV_DOI = "10.48550/arxiv."


def _doi(w: dict) -> str | None:
    d = (w.get("doi") or "").replace("https://doi.org/", "")
    return norm_doi(d) if d else None


def _ref(doi: str) -> tuple[str, str]:
    if doi.startswith(ARXIV_DOI):
        return ("arxiv", norm_arxiv(doi[len(ARXIV_DOI):]))
    return ("doi", doi)


def companion_refs(cited: list[dict], item_date: date | None, own: str | None, max_age_days: int,
                   max_refs: int) -> list[tuple[str, str]]:
    """The commentary's companion paper(s): references published at most `max_age_days` before
    the commentary (or after it: a companion can be dated later), newest first."""
    picks = []
    for w in cited:
        doi, pub = _doi(w), w.get("publication_date")
        if not doi or doi == own or not pub:
            continue
        d = date.fromisoformat(pub)
        if item_date and (item_date - d).days > max_age_days:
            continue
        picks.append((d, doi))
    picks.sort(key=lambda p: p[0], reverse=True)
    out = []
    for _, doi in picks:
        r = _ref(doi)
        if r not in out:
            out.append(r)
    return out[:max_refs]


def items(oa, http: Http, spec: dict, day_from: date, day_to: date, defaults: dict, stats) -> list:
    """FeedItems for one `openalex_commentary` source. `oa` is an OpenAlex client."""
    from .feeds import FeedItem, SourceUnreadable
    look = int(spec.get("lookback_days", defaults.get("lookback_days", 21)))
    max_age = int(spec.get("companion_max_age_days", defaults.get("companion_max_age_days", 120)))
    max_refs = int(spec.get("max_refs", 3))
    filt = (f"primary_location.source.id:{spec['openalex_source']},type:{spec.get('work_type', 'other')},"
            f"from_publication_date:{day_from - timedelta(days=look)},to_publication_date:{day_to}")
    try:
        data = oa._get("/works", filter=filt, select="id,doi,publication_date,referenced_works_count",
                       per_page=100, sort="publication_date:desc")
    except HttpError as e:
        log.warning("commentary %s failed: %s", spec["name"], describe(e))
        raise SourceUnreadable(describe(e)) from None
    oa.list_calls += 1
    prefix = spec.get("doi_prefix")
    out = []
    for w in data.get("results", []):
        own = _doi(w)
        if not own or (prefix and not own.startswith(prefix.lower())):
            continue
        pub = w.get("publication_date")
        it = FeedItem(spec["name"], spec["tier"], f"https://doi.org/{own}",
                      date.fromisoformat(pub) if pub else None)
        if w.get("referenced_works_count"):
            try:
                cited = oa._get("/works", filter=f"cited_by:{w['id'].rsplit('/', 1)[-1]}",
                                select="id,doi,publication_date", per_page=100).get("results", [])
                oa.list_calls += 1
                it.refs = companion_refs(cited, it.published, own, max_age, max_refs)
            except HttpError as e:
                stats[f"page_fetch_failed:{spec['name']}:{describe(e)}"] += 1
        if not it.refs and spec.get("crossref_fallback", True):
            # OpenAlex has no references for it (yet): Crossref's list, in citation order
            from .crossref import reference_dois
            try:
                it.refs = [_ref(norm_doi(d)) for d in reference_dois(http, own) if norm_doi(d) != own][:max_refs]
                if it.refs:
                    stats[f"crossref_fallback:{spec['name']}"] += 1
            except HttpError as e:
                stats[f"page_fetch_failed:{spec['name']}:{describe(e)}"] += 1
        out.append(it)
    return out
