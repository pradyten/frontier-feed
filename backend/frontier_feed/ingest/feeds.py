"""Curated-lane feeds: expert commentary, editor picks and expert blogs (tiers 1, 2 and 4).

Sources are listed in config/pipeline.yaml (`sources`). Each feed item becomes a Signal on the
paper(s) it links to. Links come from the item's content, or from the article page when the
feed carries only a teaser (S4: links only, no LLM fallback; unlinked items are counted).

Feed facts checked 2026-12-05: Quanta and WordPress blogs page with `paged=N`; Blogger uses
`max-results`; APS Editors' Suggestions items are the papers themselves (DOI in the link); Nature
has no type-specific RSS, so News & Views and Research Highlights come from the HTML archive.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urljoin

import feedparser
from bs4 import BeautifulSoup

from ..http import Http, HttpError
from ..models import Signal, norm_arxiv, norm_doi

log = logging.getLogger(__name__)

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>?#]+)", re.I)
ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/((?:\d{4}\.\d{4,5})|(?:[a-z\-]+(?:\.[A-Z]{2})?/\d{7}))",
                      re.I)
NATURE_ARTICLE_RE = re.compile(r"nature\.com/articles/(s\d{5}-\d{3}-\d{5}-\w)", re.I)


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


def rss_items(http: Http, spec: dict, day_from: date, day_to: date) -> list[FeedItem]:
    """Items of one RSS/Atom source dated inside the window, paging back as configured."""
    items: list[FeedItem] = []
    urls = spec["urls"] if "urls" in spec else [spec["url"]]
    for base in urls:
        for page in range(1, spec.get("max_pages", 1) + 1):
            url = base if page == 1 else _page_url(base, page, spec.get("paging", "paged"))
            try:
                feed = feedparser.parse(http.get(url))
            except HttpError as e:
                log.warning("feed %s failed: %s", spec["name"], e)
                break
            if not feed.entries:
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
    # one item per URL (topic feeds overlap)
    return list({i.url: i for i in items}.values())


def _page_url(base: str, page: int, mode: str) -> str:
    sep = "&" if "?" in base else "?"
    if mode == "max-results":
        return f"{base}{sep}max-results={25 * page}"
    return f"{base}{sep}paged={page}"


def archive_years(day_from: date, day_to: date) -> list[int]:
    """Calendar years the window touches, newest first (two when it crosses New Year)."""
    return list(range(day_to.year, day_from.year - 1, -1))


def nature_archive_items(http: Http, spec: dict, day_from: date, day_to: date) -> list[FeedItem]:
    """Nature News & Views / Research Highlights from the HTML archive listing. The listing is
    filtered by year, so the URL carries a `{year}` placeholder filled from the window (#74)."""
    if "{year}" not in spec["url"]:
        return _nature_archive_listing(http, spec, spec["url"], day_from, day_to)
    items: list[FeedItem] = []
    for year in archive_years(day_from, day_to):
        listing = spec["url"].replace("{year}", str(year))
        items += _nature_archive_listing(http, spec, listing, day_from, day_to)
    return list({i.url: i for i in items}.values())


def _nature_archive_listing(http: Http, spec: dict, listing: str, day_from: date,
                            day_to: date) -> list[FeedItem]:
    items = []
    for page in range(1, spec.get("max_pages", 3) + 1):
        url = f"{listing}&page={page}"
        try:
            soup = BeautifulSoup(http.get(url), "lxml")
        except HttpError as e:
            log.warning("archive %s failed: %s", spec["name"], e)
            break
        arts = soup.find_all("article")
        if not arts:
            break
        oldest = None
        for a in arts:
            t, link = a.find("time"), a.find("a", href=True)
            if not t or not link or not t.get("datetime"):
                continue
            d = datetime.fromisoformat(t["datetime"][:10]).date()
            oldest = d if oldest is None or d < oldest else oldest
            if day_from <= d <= day_to:
                items.append(FeedItem(spec["name"], spec["tier"], urljoin(url, link["href"]), d))
        if oldest and oldest < day_from:
            break
    return items


def resolve_links(http: Http, items: list[FeedItem], spec: dict) -> None:
    """Fetch the article page for items whose feed entry had no paper links."""
    if spec.get("item_is_paper"):
        return
    for it in items:
        if it.refs:
            continue
        if spec.get("links_via") == "crossref_refs":
            from .crossref import reference_dois
            m = DOI_RE.search(it.url)
            if m:
                own = norm_doi(m.group(1))
                it.refs = [("doi", d) for d in reference_dois(http, m.group(1))
                           if d != own][: spec.get("max_refs", 5)]
            continue
        try:
            html = http.get(it.url)
        except HttpError as e:
            log.info("page fetch failed (%s): %s", spec["name"], e)
            continue
        it.refs = extract_refs(html, spec.get("exclude", []), it.url)[: spec.get("max_refs", 5)]


def collect(http: Http, specs: list[dict], day_from: date, day_to: date) -> list[FeedItem]:
    out = []
    for spec in specs:
        try:
            if spec["kind"] == "nature_archive":
                items = nature_archive_items(http, spec, day_from, day_to)
            else:
                items = rss_items(http, spec, day_from, day_to)
            resolve_links(http, items, spec)
            for it in items:
                it.refs = it.refs[: spec.get("max_refs", 5)]
            log.info("source %s: %d items in window", spec["name"], len(items))
            out.extend(items)
        except Exception as e:   # one broken source never fails the run
            log.warning("source %s skipped: %s", spec["name"], type(e).__name__)
    return out


def to_signal(it: FeedItem) -> Signal:
    return Signal(tier=it.tier, source=it.source, url=it.url, seen=it.published)
