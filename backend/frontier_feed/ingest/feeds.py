"""Curated-lane feeds: expert commentary, editor picks and expert blogs (tiers 1, 2 and 4).

Sources are listed in config/pipeline.yaml (`sources`). Each feed item becomes a Signal on the
paper(s) it links to. Links come from the item's content, or from the article page when the
feed carries only a teaser (S4: links only, no LLM fallback; unlinked items are counted).

Feed facts checked 2026-12-05: Quanta and WordPress blogs page with `paged=N`; Blogger uses
`max-results`; APS Editors' Suggestions items are the papers themselves (DOI in the link).
Journal News & Views come from OpenAlex (`kind: openalex_commentary`, see commentary.py): nature.com
serves GitHub's runners a bot-check page, and the job never loads nature.com pages (2026-12-17).
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import unquote, urljoin, urlsplit

import feedparser
from bs4 import BeautifulSoup

from ..http import Http, HttpError, describe
from ..models import Signal, norm_arxiv, norm_doi

log = logging.getLogger(__name__)

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>?#]+)", re.I)
ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/((?:\d{4}\.\d{4,5})|(?:[a-z\-]+(?:\.[A-Z]{2})?/\d{7}))",
                      re.I)
NATURE_ARTICLE_RE = re.compile(r"nature\.com/articles/(s\d{5}-\d{3}-\d{5}-\w)", re.I)


class SourceUnreadable(RuntimeError):
    """A source answered but gave nothing usable: its first request failed, or the answer wasn't
    a feed (a bot-check or error page). `reason` is safe to log (an error class or a fixed tag,
    never page content)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class FeedItem:
    source: str
    tier: int
    url: str
    published: date | None
    refs: list[tuple[str, str]] = field(default_factory=list)   # ("doi"|"arxiv", id)


def extract_refs(html: str, exclude: list[str], base_url: str = "") -> list[tuple[str, str]]:
    """Paper references in a page or feed item: DOIs (doi.org links and publisher URLs that embed
    a DOI), arXiv ids, and nature.com/articles/sXXXXX ids (DOI 10.1038/...). Links whose text
    matches an `exclude` pattern (the outlet's own DOIs) are dropped, and so is the page's own id
    (`base_url`): a commentary is never a pick of itself. Order kept, duplicates removed."""
    soup = BeautifulSoup(html or "", "lxml")
    hrefs = [urljoin(base_url, a.get("href", "")) for a in soup.find_all("a")]
    own = set(_href_refs(base_url)) if base_url else set()
    out: list[tuple[str, str]] = []
    for h in hrefs:
        if any(re.search(p, h, re.I) for p in exclude):
            continue
        out.extend(r for r in _href_refs(h) if r not in own)
    seen, uniq = set(), []
    for r in out:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq


def _href_refs(h: str) -> list[tuple[str, str]]:
    """The paper id one link points to, if any (empty list if none)."""
    m = ARXIV_RE.search(h)
    if m:
        return [("arxiv", norm_arxiv(m.group(1)))]
    m = NATURE_ARTICLE_RE.search(h)
    if m:
        return [("doi", "10.1038/" + m.group(1).lower())]
    m = DOI_RE.search(h)
    if m and ("doi" in h.lower() or "/abstract/" in h.lower() or "/full/" in h.lower()):
        return [("doi", norm_doi(m.group(1).rstrip(".,;)")))]
    return []


def _entry_date(e) -> date | None:
    for k in ("published_parsed", "updated_parsed"):
        t = e.get(k)
        if t:
            return date(t.tm_year, t.tm_mon, t.tm_mday)
    return None


def _entry_html(e) -> str:
    parts = [c.get("value", "") for c in e.get("content", [])]
    parts.append(e.get("summary", ""))
    return "\n".join(parts)


def rss_items(http: Http, spec: dict, day_from: date, day_to: date, refuse=None) -> list[FeedItem]:
    """Items of one RSS/Atom source dated inside the window, paging back as configured.
    `refuse(url)`: URLs the job never loads (a feed on a refused host is a source error)."""
    items: list[FeedItem] = []
    urls = spec["urls"] if "urls" in spec else [spec["url"]]
    failed: list[str] = []
    for base in urls:
        for page in range(1, spec.get("max_pages", 1) + 1):
            url = base if page == 1 else _page_url(base, page, spec.get("paging", "paged"))
            if refuse and refuse(url):
                log.warning("feed %s: a host the job never loads", spec["name"])
                if page == 1:
                    failed.append("no_fetch_host")
                break
            try:
                feed = feedparser.parse(http.get(url, **({"refuse": refuse} if refuse else {})))
            except HttpError as e:
                log.warning("feed %s failed: %s", spec["name"], describe(e))
                if page == 1:
                    failed.append(describe(e))
                break
            if not feed.entries:
                if page == 1 and not feed.get("version"):
                    # a 200 that isn't a feed (a bot-check or error page), not an empty feed
                    log.warning("feed %s: not a feed", spec["name"])
                    failed.append("not_a_feed")
                break
            oldest = None
            for e in feed.entries:
                d = _entry_date(e)
                oldest = d if oldest is None or (d and d < oldest) else oldest
                if d is None or not (day_from <= d <= day_to):
                    continue
                link = e.get("link", "")
                if spec.get("item_is_paper"):
                    refs = extract_refs(f'<a href="{link}"></a>', [])
                else:
                    refs = extract_refs(_entry_html(e), spec.get("exclude", []), link)
                items.append(FeedItem(spec["name"], spec["tier"], link, d, refs))
            if oldest and oldest < day_from:
                break
    if failed and len(failed) == len(urls):          # every URL refused: an error, not a quiet week
        raise SourceUnreadable(failed[0])
    # one item per URL (topic feeds overlap)
    return list({i.url: i for i in items}.values())


def _page_url(base: str, page: int, mode: str) -> str:
    sep = "&" if "?" in base else "?"
    if mode == "max-results":
        return f"{base}{sep}max-results={25 * page}"
    return f"{base}{sep}paged={page}"


def _own_doi(url: str) -> str | None:
    """The DOI an item's URL names: one written in the URL, or a nature.com/articles id."""
    m = DOI_RE.search(url)
    if m:
        return m.group(1)
    refs = _href_refs(url)
    return refs[0][1] if refs and refs[0][0] == "doi" else None


DOI_HOSTS = ("doi.org", "dx.doi.org", "www.doi.org")


def no_fetch(defaults: dict | None):
    """`refuse(url) -> bool` from config `curated`: a host in `no_fetch_hosts` (or a subdomain), or
    a doi.org link whose DOI starts with a `no_fetch_doi_prefixes` entry (10.1038/ resolves to
    nature.com). None when nothing is refused."""
    hosts = [h.lower() for h in (defaults or {}).get("no_fetch_hosts", [])]
    prefixes = [p.lower() for p in (defaults or {}).get("no_fetch_doi_prefixes", [])]
    if not hosts and not prefixes:
        return None

    def refuse(url: str) -> bool:
        u = urlsplit(url)
        host = (u.hostname or "").lower()
        if any(host == h or host.endswith("." + h) for h in hosts):
            return True
        path = unquote(u.path).lstrip("/").lower()
        return host in DOI_HOSTS and any(path.startswith(p) for p in prefixes)
    return refuse


def resolve_links(http: Http, items: list[FeedItem], spec: dict, stats: Counter | None = None,
                  no_fetch_hosts: list[str] | None = None, refuse=None) -> None:
    """Fetch the article page (or the Crossref reference list, `links_via: crossref_refs`) for
    items whose feed entry had no paper links. Failures are counted per source and error class.
    `refuse(url)` (see `no_fetch`) names pages never loaded, including after a redirect;
    `no_fetch_hosts` is the older host-only form."""
    stats = stats if stats is not None else Counter()
    if refuse is None and no_fetch_hosts:
        refuse = no_fetch({"no_fetch_hosts": no_fetch_hosts})
    if spec.get("item_is_paper"):
        return
    for it in items:
        if it.refs:
            continue
        if spec.get("links_via") == "crossref_refs":
            from .crossref import reference_dois
            own = _own_doi(it.url)
            if own:
                it.refs = [("doi", d) for d in reference_dois(http, own)
                           if d != norm_doi(own)][: spec.get("max_refs", 5)]
            continue
        if refuse and refuse(it.url):
            stats[f"page_fetch_skipped:{spec['name']}"] += 1     # a host the job never loads
            continue
        try:
            html = http.get(it.url, **({"refuse": refuse} if refuse else {}))
        except HttpError as e:
            if e.kind == "refused":                              # redirected to a refused host
                stats[f"page_fetch_skipped:{spec['name']}"] += 1
                continue
            stats[f"page_fetch_failed:{spec['name']}:{describe(e)}"] += 1
            log.warning("page fetch failed (%s): %s", spec["name"], describe(e))
            continue
        it.refs = extract_refs(html, spec.get("exclude", []), it.url)[: spec.get("max_refs", 5)]


def enabled(specs: list[dict]) -> list[dict]:
    """Sources not switched off in config (`enabled: false`, with the reason in a comment)."""
    return [s for s in specs if s.get("enabled", True)]


KINDS = {"rss", "openalex_commentary"}


def collect(http: Http, specs: list[dict], day_from: date, day_to: date,
            stats: Counter | None = None, defaults: dict | None = None, oa=None) -> list[FeedItem]:
    """Items of every enabled source in the window. `stats` gets, per source, `feed_items` and
    `feed_linked` (zero included, so a silent source is visible) and `source_error:<name>:<why>`.
    `defaults` is config `curated` (commentary look-back and companion age); `oa` an OpenAlex
    client (made here if a commentary source needs one)."""
    from . import commentary
    stats = stats if stats is not None else Counter()
    out = []
    for spec in enabled(specs):
        name = spec["name"]
        stats[f"feed_items:{name}"] += 0
        stats[f"feed_linked:{name}"] += 0
        try:
            if spec["kind"] == "openalex_commentary":
                if oa is None:
                    from .openalex import OpenAlex
                    oa = OpenAlex(http)
                items = commentary.items(oa, http, spec, day_from, day_to, defaults or {}, stats)
            elif spec["kind"] == "rss":
                refuse = no_fetch(defaults)
                items = rss_items(http, spec, day_from, day_to, refuse)
                resolve_links(http, items, spec, stats, refuse=refuse)
            else:
                raise SourceUnreadable(f"unknown_kind_{spec['kind']}")
            for it in items:
                it.refs = it.refs[: spec.get("max_refs", 5)]
            log.info("source %s: %d items in window", name, len(items))
            stats[f"feed_items:{name}"] += len(items)
            stats[f"feed_linked:{name}"] += sum(1 for i in items if i.refs)
            out.extend(items)
        except SourceUnreadable as e:
            stats[f"source_error:{name}:{e.reason}"] += 1
        except Exception as e:   # one broken source never fails the run
            log.warning("source %s skipped: %s", name, describe(e))
            stats[f"source_error:{name}:{describe(e)}"] += 1
    return out


def to_signal(it: FeedItem) -> Signal:
    return Signal(tier=it.tier, source=it.source, url=it.url, seen=it.published)
