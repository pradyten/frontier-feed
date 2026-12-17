"""Curated-lane sources added in #51 (AI in pharma and health): config shape and parsing.

Fixtures are hand-written: the markup mirrors each source's structure (Nature's archive listing,
Substack's RSS with full posts in content:encoded), with made-up titles, ids and dates.
"""

from datetime import date

from frontier_feed import config
from frontier_feed.ingest import feeds

HEALTH_SOURCES = {
    "nm_news_views": (1, "nature_archive", "https://www.nature.com/nm/articles?type=news-and-views"),
    "natmachintell_news_views": (1, "nature_archive",
                                 "https://www.nature.com/natmachintell/articles?type=news-and-views"),
    "doctor_penguin": (4, "rss", "https://doctorpenguin.substack.com/feed"),
}
# Held or rejected on #51 (owner decision 2026-12-16): must not be configured.
NOT_ADDED = ["nejm", "jamanetwork", "thelancet", "nbt/", "/nrd", "npjdigitalmed", "erictopol", "buttondown"]


def _sources():
    return config.load()["sources"]


def test_source_specs_shape():
    specs = _sources()
    names = [s["name"] for s in specs]
    assert len(names) == len(set(names)), "source names must be unique (signals are keyed on them)"
    for s in specs:
        assert s["kind"] in {"rss", "nature_archive"}
        assert s["tier"] in {1, 2, 4}
        assert ("url" in s) != ("urls" in s)


def test_health_sources_configured():
    by_name = {s["name"]: s for s in _sources()}
    for name, (tier, kind, url_prefix) in HEALTH_SOURCES.items():
        s = by_name[name]
        assert (s["tier"], s["kind"]) == (tier, kind)
        assert s["url"].startswith(url_prefix)
        if kind == "nature_archive":
            # Nature's own news pages (d41586) aren't papers; same rule as the Nature sources.
            assert s["exclude"] == ["d41586"] and s["max_refs"] == 3


def test_held_and_rejected_sources_absent():
    urls = " ".join(s.get("url", "") + " ".join(s.get("urls", [])) for s in _sources()).lower()
    for marker in NOT_ADDED:
        assert marker not in urls, marker


class PagedHttp:
    """Serves a page per URL; unknown URLs get an empty listing."""

    def __init__(self, pages: dict):
        self.pages, self.urls = pages, []

    def get(self, url, **kw):
        self.urls.append(url)
        return self.pages.get(url, "<html><body></body></html>")


def _archive_article(path: str, day: str) -> str:
    return (f'<article><h3><a href="/articles/{path}">Synthetic title</a></h3>'
            f'<time datetime="{day}">x</time></article>')


NV_PAGE = f"""<html><body><ul>
<li>{_archive_article("s41591-026-00001-1", "2026-11-20")}</li>
<li>{_archive_article("s41591-026-00002-2", "2026-11-12")}</li>
<li>{_archive_article("s41591-026-00003-3", "2026-10-30")}</li>
</ul></body></html>"""

NV_ARTICLE = """<html><body><p>Commentary text.
<a href="https://www.nature.com/articles/s41591-026-09999-9">companion Article</a>
<a href="https://doi.org/10.1038/d41586-026-00001-1">Nature news</a>
<a href="https://www.nature.com/articles/d41586-026-00002-2">Nature news</a>
<a href="https://doi.org/10.1056/AIoa2600001">background paper</a></p></body></html>"""


def test_nature_medicine_archive_window_and_companion_link():
    spec = {s["name"]: s for s in _sources()}["nm_news_views"]
    page1 = f"{spec['url']}&page=1"
    http = PagedHttp({page1: NV_PAGE,
                      "https://www.nature.com/articles/s41591-026-00001-1": NV_ARTICLE})
    items = feeds.collect(http, [spec], date(2026, 11, 15), date(2026, 11, 30))
    assert [i.url for i in items] == ["https://www.nature.com/articles/s41591-026-00001-1"]
    it = items[0]
    assert (it.source, it.tier, it.published) == ("nm_news_views", 1, date(2026, 11, 20))
    # companion paper first; Nature's own news (d41586) dropped
    assert it.refs == [("doi", "10.1038/s41591-026-09999-9"), ("doi", "10.1056/aioa2600001")]
    # the oldest item on page 1 is before the window, so page 2 is never requested
    assert not any("page=2" in u for u in http.urls)


SUBSTACK_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:content="http://purl.org/rss/1.0/modules/content/" version="2.0"><channel>
<title>Synthetic weekly</title><link>https://doctorpenguin.substack.com</link>
<item><title>Week 999</title><link>https://doctorpenguin.substack.com/p/week-999</link>
<pubDate>Wed, 18 Nov 2026 16:00:00 GMT</pubDate>
<description>Teaser only.</description>
<content:encoded><![CDATA[<p>Pick one
<a href="https://www.science.org/doi/10.1126/science.adz0001">paper</a></p>
<p>Pick two <a href="https://www.nature.com/articles/s41746-026-00001-x">paper</a></p>
<p>Pick three <a href="https://arxiv.org/abs/2611.00042">preprint</a></p>
<p><a href="https://doctorpenguin.substack.com/p/week-998">last week</a>
<a href="https://doctorpenguin.substack.com/subscribe?utm_source=x">Subscribe</a></p>]]></content:encoded>
</item>
<item><title>Week 998</title><link>https://doctorpenguin.substack.com/p/week-998</link>
<pubDate>Wed, 11 Nov 2026 16:00:00 GMT</pubDate>
<content:encoded><![CDATA[<p><a href="https://arxiv.org/abs/2611.00001">old</a></p>]]></content:encoded>
</item>
</channel></rss>"""


def test_doctor_penguin_substack_feed():
    spec = {s["name"]: s for s in _sources()}["doctor_penguin"]
    http = PagedHttp({spec["url"]: SUBSTACK_RSS})
    items = feeds.collect(http, [spec], date(2026, 11, 17), date(2026, 11, 18))
    assert len(items) == 1
    it = items[0]
    assert (it.source, it.tier, it.published) == ("doctor_penguin", 4, date(2026, 11, 18))
    assert it.url == "https://doctorpenguin.substack.com/p/week-999"
    assert it.refs == [("doi", "10.1126/science.adz0001"), ("doi", "10.1038/s41746-026-00001-x"),
                       ("arxiv", "2611.00042")]
    # links came from the full post in the feed: no article page was fetched
    assert http.urls == [spec["url"]]
