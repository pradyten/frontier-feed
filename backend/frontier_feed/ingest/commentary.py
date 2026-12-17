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
and `select`; the Crossref fallback dates its DOIs with `doi:a|b|...` (an OR filter, already used
by openalex.topics_for_arxiv). List calls cost $0.10 per 1,000; a night makes one per source plus
one per item (two for an item that falls back to Crossref).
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
                   max_refs: int = 1) -> list[tuple[str, str]]:
    """The commentary's companion paper: its newest reference published at most `max_age_days`
    before the commentary (or after it: a companion can be dated later). `max_refs` > 1 takes the
    next newest too (newest first); config keeps it at 1 (decision 2026-12-17)."""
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


def _crossref_companion(oa, http: Http, own: str, published: date | None, max_age: int,
                        max_refs: int) -> list[tuple[str, str]]:
    """The companion from Crossref's reference list, under the same age rule: Crossref gives DOIs
    without dates, so their publication dates come from one OpenAlex list call (`doi:a|b|...`).
    A reference OpenAlex doesn't know has no date and can't pass the age rule, so it's skipped."""
    from .crossref import reference_dois
    from .openalex import MAX_OR
    dois = list(dict.fromkeys(d for d in (norm_doi(x) for x in reference_dois(http, own)) if d != own))
    if not dois:
        return []
    dated = []
    for i in range(0, len(dois), MAX_OR):
        chunk = dois[i:i + MAX_OR]
        dated += oa._get("/works", filter="doi:" + "|".join(chunk), select="id,doi,publication_date",
                         per_page=MAX_OR).get("results", [])
        oa.list_calls += 1
    return companion_refs(dated, published, own, max_age, max_refs)


def items(oa, http: Http, spec: dict, day_from: date, day_to: date, defaults: dict, stats) -> list:
    """FeedItems for one `openalex_commentary` source. `oa` is an OpenAlex client."""
    from .feeds import FeedItem, SourceUnreadable
    look = int(spec.get("lookback_days", defaults.get("lookback_days", 21)))
    max_age = int(spec.get("companion_max_age_days", defaults.get("companion_max_age_days", 120)))
    # the companion is the newest reference (decision 2026-12-17), so one ref unless config says more
    max_refs = int(spec.get("max_refs", 1))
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
        # Crossref only when OpenAlex has no references for it (yet) or its call failed; references
        # that exist but are all too old mean no recent companion, and Crossref wouldn't change that
        need_crossref = not w.get("referenced_works_count")
        if not need_crossref:
            try:
                cited = oa._get("/works", filter=f"cited_by:{w['id'].rsplit('/', 1)[-1]}",
                                select="id,doi,publication_date", per_page=100).get("results", [])
                oa.list_calls += 1
                it.refs = companion_refs(cited, it.published, own, max_age, max_refs)
            except HttpError as e:
                stats[f"page_fetch_failed:{spec['name']}:{describe(e)}"] += 1
                need_crossref = True
        if need_crossref and spec.get("crossref_fallback", True):
            try:
                it.refs = _crossref_companion(oa, http, own, it.published, max_age, max_refs)
                if it.refs:
                    stats[f"crossref_fallback:{spec['name']}"] += 1
            except HttpError as e:
                stats[f"page_fetch_failed:{spec['name']}:{describe(e)}"] += 1
        out.append(it)
    return out
