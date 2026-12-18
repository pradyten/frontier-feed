"""Curated sources that go silent, and journal News & Views from OpenAlex (first Dev run, 17 Dec).

The Dev run (curated-measure on GitHub's runners) found two sources silent and nothing said so:
Substack answered 403 (Doctor Penguin, since dropped) and nature.com answered with a bot-check page
(3 kB, no articles) for Nature Medicine and NMI News & Views. These tests pin the fixes: a source
that can't be read is counted as an error, per-source counts include zeros, N&V come from OpenAlex
(never nature.com pages), and a source silent for N nights alerts.

Fixtures are hand-written with made-up ids and dates. The OpenAlex JSON mirrors the shape measured
on 17 Dec 2026: `/works` list results with id, doi (https://doi.org/...), publication_date and
referenced_works_count; `cited_by:<W id>` lists the works a commentary cites.
"""

from collections import Counter
from datetime import date

import pytest

from frontier_feed import config, curated, night
from frontier_feed.http import HttpError
from frontier_feed.ingest import commentary, feeds
from frontier_feed.ingest.openalex import OpenAlex
from frontier_feed.storage import MemoryStorage

CFG = config.load()
SPECS = {s["name"]: s for s in CFG["sources"]}
NM = SPECS["nm_news_views"]


class FakeHttp:
    """Pages per URL (text), OpenAlex JSON per `filter` param; `errors` maps a URL or filter to an
    HTTP status it fails with. Every URL requested is recorded."""

    def __init__(self, pages=None, oa=None, errors=None):
        self.pages, self.oa, self.errors, self.urls = pages or {}, oa or {}, errors or {}, []
        self.cache_hits = Counter()

    def get(self, url, params=None, expect_json=False, **kw):
        self.urls.append(url)
        key = (params or {}).get("filter", url)
        if key in self.errors or url in self.errors:
            st = self.errors.get(key) or self.errors[url]
            raise HttpError(f"HTTP {st}", status=st, host=url.split("/")[2])
        if expect_json:
            if url.startswith("https://api.crossref.org/"):
                return self.pages.get(url, {"message": {}})
            return self.oa.get(key, {"results": [], "meta": {}})
        return self.pages.get(url, "<html><body></body></html>")


def _w(wid, doi, day, refs=0):
    return {"id": f"https://openalex.org/{wid}", "doi": f"https://doi.org/{doi}",
            "publication_date": day, "referenced_works_count": refs}


def _list_filter(spec, d0, d1, look=21):
    from datetime import timedelta
    return (f"primary_location.source.id:{spec['openalex_source']},type:other,"
            f"from_publication_date:{d0 - timedelta(days=look)},to_publication_date:{d1}")


NM_LIST = {"results": [
    _w("W3", "10.1038/s41591-026-90003-3", "2026-11-30", 9),
    _w("W2", "10.1038/s41591-026-90002-2", "2026-11-13", 10),
    _w("W1", "10.1038/s41591-026-90001-1", "2026-11-10", 0),       # no references in OpenAlex yet
    _w("W9", "10.1038/d41591-026-00001-1", "2026-11-12", 2),       # not the journal's N&V prefix
]}
CITED_W3 = {"results": [
    _w("W30", "10.1016/s0140-6736(03)00000-0", "2003-11-01"),
    _w("W31", "10.1038/s41591-026-80001-1", "2026-11-04"),          # the companion: 26 days older
    _w("W32", "10.1016/j.lanplh.2026.100001", "2026-10-01"),
    _w("W33", "10.48550/arxiv.2610.00001", "2026-10-20"),
    _w("W34", "10.1038/ncomms00001", "2017-06-06"),
]}
CITED_W2 = {"results": [_w("W20", "10.1056/nejmoa2600001", "2026-05-31"),   # 166 days: background
                        _w("W21", "10.1038/nature00001", "2017-11-01")]}
CROSSREF_W1 = "https://api.crossref.org/v1/works/10.1038/s41591-026-90001-1"


CROSSREF_W2 = "https://api.crossref.org/v1/works/10.1038/s41591-026-90002-2"
CROSSREF_W3 = "https://api.crossref.org/v1/works/10.1038/s41591-026-90003-3"
# Crossref's list for W1 (W1 itself is cited too) and the OpenAlex call that dates it
W1_DATED = {"results": [_w("W40", "10.1038/s41591-026-80002-2", "2026-10-28")]}


def _nm_http(oa=None, **kw):
    d0, d1 = date(2026, 11, 1), date(2026, 11, 30)
    return FakeHttp(pages={CROSSREF_W1: {"message": {"reference": [
                        {"DOI": "10.1038/S41591-026-80002-2"}, {"DOI": "10.1038/s41591-026-90001-1"}]}}},
                    oa={_list_filter(NM, d0, d1): NM_LIST, "cited_by:W3": CITED_W3, "cited_by:W2": CITED_W2,
                        "doi:10.1038/s41591-026-80002-2": W1_DATED, **(oa or {})},
                    **kw)


def test_news_and_views_from_openalex_with_companion_papers():
    http, stats = _nm_http(), Counter()
    items = feeds.collect(http, [NM], date(2026, 11, 1), date(2026, 11, 30), stats, defaults=CFG["curated"])
    by = {i.url: i for i in items}
    assert set(by) == {"https://doi.org/10.1038/s41591-026-90003-3", "https://doi.org/10.1038/s41591-026-90002-2",
                       "https://doi.org/10.1038/s41591-026-90001-1"}          # d41591 dropped by prefix
    # the companion is the newest reference within companion_max_age_days: one ref (decision 2026-12-17)
    assert NM["max_refs"] == 1
    assert by["https://doi.org/10.1038/s41591-026-90003-3"].refs == [("doi", "10.1038/s41591-026-80001-1")]
    # references exist but all are too old: no companion, and no Crossref fallback
    assert by["https://doi.org/10.1038/s41591-026-90002-2"].refs == []
    assert CROSSREF_W2 not in http.urls and CROSSREF_W3 not in http.urls
    # no OpenAlex references: Crossref's list, dated via OpenAlex, its own DOI dropped
    assert by["https://doi.org/10.1038/s41591-026-90001-1"].refs == [("doi", "10.1038/s41591-026-80002-2")]
    assert by["https://doi.org/10.1038/s41591-026-90003-3"].published == date(2026, 11, 30)
    assert stats["feed_items:nm_news_views"] == 3 and stats["feed_linked:nm_news_views"] == 2
    assert stats["crossref_fallback:nm_news_views"] == 1
    # never a nature.com page; only OpenAlex and Crossref
    assert all(u.startswith(("https://api.openalex.org/", "https://api.crossref.org/")) for u in http.urls)


def test_openalex_filter_uses_the_configured_values():
    d0, d1 = date(2026, 11, 1), date(2026, 11, 30)
    http = FakeHttp()
    feeds.collect(http, [NM], d0, d1, Counter(), defaults=dict(CFG["curated"], lookback_days=5))
    assert http.urls == ["https://api.openalex.org/works"]
    http2 = FakeHttp(oa={_list_filter(NM, d0, d1, look=5): {"results": [_w("W1", "10.1038/s41591-1", "2026-11-02")]}})
    assert len(feeds.collect(http2, [NM], d0, d1, Counter(), defaults=dict(CFG["curated"], lookback_days=5))) == 1


def test_companion_refs_rule():
    cited = [_w("A", "10.1/old", "2020-01-01"), _w("B", "10.1/near", "2026-11-01"),
             _w("C", "10.1/later", "2026-11-20"), _w("D", "10.1/own", "2026-11-10"), {"doi": None}]
    assert commentary.companion_refs(cited, date(2026, 11, 10), "10.1/own", 120) == [("doi", "10.1/later")]
    refs = commentary.companion_refs(cited, date(2026, 11, 10), "10.1/own", 120, 3)
    assert refs == [("doi", "10.1/later"), ("doi", "10.1/near")]


def test_crossref_fallback_when_the_cited_by_call_fails():
    """W3 has references, but the cited_by call fails: Crossref's list, under the same age rule."""
    http = _nm_http(errors={"cited_by:W3": 503})
    http.pages[CROSSREF_W3] = {"message": {"reference": [
        {"DOI": "10.1016/s0140-6736(03)00000-0"}, {"DOI": "10.1038/s41591-026-80001-1"},
        {"DOI": "10.1038/malformed-not-in-openalex"}]}}
    http.oa["doi:10.1016/s0140-6736(03)00000-0|10.1038/s41591-026-80001-1|10.1038/malformed-not-in-openalex"] = {
        "results": [_w("W30", "10.1016/s0140-6736(03)00000-0", "2003-11-01"),
                    _w("W31", "10.1038/s41591-026-80001-1", "2026-11-04")]}
    stats = Counter()
    items = feeds.collect(http, [NM], date(2026, 11, 1), date(2026, 11, 30), stats, defaults=CFG["curated"])
    by = {i.url: i for i in items}
    assert by["https://doi.org/10.1038/s41591-026-90003-3"].refs == [("doi", "10.1038/s41591-026-80001-1")]
    assert stats["page_fetch_failed:nm_news_views:HttpError:503@api.openalex.org"] == 1
    assert stats["crossref_fallback:nm_news_views"] == 2          # W3 and W1


def test_crossref_fallback_applies_the_age_window():
    """Crossref references that are all older than companion_max_age_days give no companion."""
    http = _nm_http(oa={"doi:10.1038/s41591-026-80002-2": {
        "results": [_w("W40", "10.1038/s41591-026-80002-2", "2025-01-01")]}})
    stats = Counter()
    items = feeds.collect(http, [NM], date(2026, 11, 1), date(2026, 11, 30), stats, defaults=CFG["curated"])
    assert {i.url: i for i in items}["https://doi.org/10.1038/s41591-026-90001-1"].refs == []
    assert stats["crossref_fallback:nm_news_views"] == 0


def test_openalex_failure_is_a_source_error():
    d0, d1 = date(2026, 11, 1), date(2026, 11, 30)
    stats = Counter()
    feeds.collect(FakeHttp(errors={_list_filter(NM, d0, d1): 503}), [NM], d0, d1, stats, defaults=CFG["curated"])
    assert stats["source_error:nm_news_views:HttpError:503@api.openalex.org"] == 1


def test_job_never_loads_nature_pages():
    """An RSS item whose own page is on nature.com is never fetched (owner decision 2026-12-17)."""
    spec = {"name": "x", "tier": 1, "kind": "rss", "url": "https://feed.example/rss"}
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>t</title><item><title>a</title>'
           '<link>https://www.nature.com/articles/d41586-026-00001-1</link>'
           '<pubDate>Wed, 18 Nov 2026 16:00:00 GMT</pubDate></item></channel></rss>')
    http, stats = FakeHttp(pages={spec["url"]: rss}), Counter()
    items = feeds.collect(http, [spec], date(2026, 11, 17), date(2026, 11, 18), stats, defaults=CFG["curated"])
    assert len(items) == 1 and http.urls == [spec["url"]]
    assert stats["page_fetch_skipped:x"] == 1
    assert "nature.com" in CFG["curated"]["no_fetch_hosts"]


NATURE_FEED = {"name": "nf", "tier": 1, "kind": "rss", "url": "https://www.nature.com/nm.rss"}


def test_a_feed_on_a_refused_host_is_never_loaded():
    http, stats = FakeHttp(), Counter()
    feeds.collect(http, [NATURE_FEED], date(2026, 11, 1), date(2026, 11, 30), stats, defaults=CFG["curated"])
    assert http.urls == [] and stats["source_error:nf:no_fetch_host"] == 1


def test_nature_doi_links_are_never_loaded():
    refuse = feeds.no_fetch(CFG["curated"])
    assert refuse("https://doi.org/10.1038/d41586-026-00001-1")
    assert refuse("https://dx.doi.org/10.1038/s41591-026-1")
    assert refuse("https://www.doi.org/10.1038/s41591-026-1")
    assert refuse("https://DOI.org/10.1038/S41591-026-1")
    assert refuse("https://doi.org/10.1038%2Fs41591-026-1")
    assert refuse("https://feeds.nature.com/nm/rss/current")
    assert not refuse("https://doi.org/10.1103/physrevlett.1")
    assert not refuse("https://api.openalex.org/works")
    spec = {"name": "x", "tier": 1, "kind": "rss", "url": "https://feed.example/rss"}
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>t</title><item><title>a</title>'
           '<link>https://doi.org/10.1038/d41586-026-00001-1</link>'
           '<pubDate>Wed, 18 Nov 2026 16:00:00 GMT</pubDate></item></channel></rss>')
    http, stats = FakeHttp(pages={spec["url"]: rss}), Counter()
    feeds.collect(http, [spec], date(2026, 11, 17), date(2026, 11, 18), stats, defaults=CFG["curated"])
    assert http.urls == [spec["url"]] and stats["page_fetch_skipped:x"] == 1


def test_a_redirect_to_a_refused_host_is_never_followed():
    """A blog link that redirects to nature.com: the redirect is refused before it's requested."""
    import httpx

    from frontier_feed.http import Http
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if req.url.host == "feed.example":
            return httpx.Response(200, text=(
                '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title><item><title>a</title>'
                '<link>https://blog.example/p/1</link><pubDate>Wed, 18 Nov 2026 16:00:00 GMT</pubDate>'
                '</item></channel></rss>'))
        if req.url.host == "blog.example":
            return httpx.Response(301, headers={"location": "https://www.nature.com/articles/s41591-026-1"})
        return httpx.Response(200, text="<html></html>")
    http = Http(transport=httpx.MockTransport(handler), sleep=lambda s: None)
    spec = {"name": "x", "tier": 1, "kind": "rss", "url": "https://feed.example/rss"}
    stats = Counter()
    items = feeds.collect(http, [spec], date(2026, 11, 17), date(2026, 11, 18), stats, defaults=CFG["curated"])
    assert len(items) == 1 and not items[0].refs
    assert not any("nature.com" in u for u in seen)
    assert stats["page_fetch_skipped:x"] == 1 and not any(k.startswith("page_fetch_failed") for k in stats)
    # a redirect to an allowed host is still followed
    seen.clear()
    assert http.get("https://blog.example/p/2", refuse=lambda u: "never.example" in u) == "<html></html>"
    assert seen == ["https://blog.example/p/2", "https://www.nature.com/articles/s41591-026-1"]


def test_manual_redirects_allow_max_hops_and_handle_relative_and_303():
    """Exactly MAX_REDIRECTS hops succeed, one more fails; relative Location resolves, 303 becomes GET."""
    import httpx

    from frontier_feed.http import Http
    seen = []

    def handler(req):
        seen.append((req.method, str(req.url)))
        n = int(req.url.path.rsplit("/", 1)[-1])
        if req.url.path.startswith("/post/"):
            return httpx.Response(303, headers={"location": f"/r/{n}"})
        if n > 0:
            return httpx.Response(302, headers={"location": f"/r/{n - 1}"})   # relative
        return httpx.Response(200, text="ok")
    http = Http(transport=httpx.MockTransport(handler), sleep=lambda s: None, max_retries=0)
    never = lambda u: "never.example" in u  # noqa: E731
    assert http.get(f"https://a.example/r/{Http.MAX_REDIRECTS}", refuse=never, cache=False) == "ok"
    assert seen[-1] == ("GET", "https://a.example/r/0")
    seen.clear()
    assert http.post("https://a.example/post/2", json_body={"q": 1}, refuse=never, cache=False) == "ok"
    assert [m for m, _ in seen] == ["POST", "GET", "GET", "GET"]
    with pytest.raises(HttpError):
        http.get(f"https://a.example/r/{Http.MAX_REDIRECTS + 1}", refuse=never, cache=False)


def test_article_page_failures_are_counted():
    spec = {"name": "x", "tier": 1, "kind": "rss", "url": "https://feed.example/rss"}
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><title>t</title><item><title>a</title>'
           '<link>https://blog.example/p/1</link><pubDate>Wed, 18 Nov 2026 16:00:00 GMT</pubDate></item>'
           '</channel></rss>')
    http, stats = FakeHttp(pages={spec["url"]: rss}, errors={"https://blog.example/p/1": 403}), Counter()
    items = feeds.collect(http, [spec], date(2026, 11, 17), date(2026, 11, 18), stats)
    assert len(items) == 1 and not items[0].refs
    assert stats["page_fetch_failed:x:HttpError:403@blog.example"] == 1 and stats["feed_linked:x"] == 0


SUBSTACK = {"name": "substack_x", "tier": 4, "kind": "rss", "url": "https://x.substack.com/feed"}


def test_feed_403_is_an_error():
    stats = Counter()
    feeds.collect(FakeHttp(errors={SUBSTACK["url"]: 403}), [SUBSTACK], date(2026, 11, 1),
                  date(2026, 11, 30), stats)
    assert stats["source_error:substack_x:HttpError:403@x.substack.com"] == 1


def test_multi_url_feed_errors_only_when_every_url_fails():
    spec = {"name": "multi", "tier": 1, "kind": "rss", "urls": ["https://h/a", "https://h/b"]}
    stats = Counter()
    empty = '<?xml version="1.0"?><rss version="2.0"><channel><title>t</title></channel></rss>'
    feeds.collect(FakeHttp({"https://h/b": empty}, errors={"https://h/a": 403}), [spec], date(2026, 11, 1),
                  date(2026, 11, 30), stats)
    assert not any(k.startswith("source_error:") for k in stats)      # b answered (an empty feed)
    feeds.collect(FakeHttp(errors={"https://h/a": 403, "https://h/b": 403}), [spec], date(2026, 11, 1),
                  date(2026, 11, 30), stats)
    assert stats["source_error:multi:HttpError:403@h"] == 1


def test_a_page_that_is_not_a_feed_is_an_error():
    stats = Counter()
    feeds.collect(FakeHttp({SUBSTACK["url"]: "<html><body>Just a moment</body></html>"}), [SUBSTACK],
                  date(2026, 11, 1), date(2026, 11, 30), stats)
    assert stats["source_error:substack_x:not_a_feed"] == 1


def test_disabled_source_is_never_fetched():
    assert SPECS["nature_news_views"]["enabled"] is False
    http, stats = FakeHttp(), Counter()
    feeds.collect(http, [SPECS["nature_news_views"]], date(2026, 11, 1), date(2026, 11, 30), stats)
    assert http.urls == [] and not stats


def test_every_enabled_source_gets_a_count_even_zero():
    http, stats = FakeHttp(), Counter()
    feeds.collect(http, CFG["sources"], date(2026, 11, 1), date(2026, 11, 2), stats, defaults=CFG["curated"],
                  oa=OpenAlex(http, api_key=""))
    for s in feeds.enabled(CFG["sources"]):
        assert f"feed_items:{s['name']}" in stats, s["name"]
    assert "feed_items:nature_news_views" not in stats


# ---- the silent-source alert ----------------------------------------------------------------
class Alerts:
    def __init__(self):
        self.opened, self.closed = [], []

    def open(self, title, body, labels=()):
        self.opened.append((title, body))

    def close(self, prefix, comment):
        self.closed.append(prefix)


def _cfg(sources, default=3):
    return dict(CFG, sources=sources, curated=dict(CFG["curated"], zero_alert_nights=default))


def _night(i):
    return f"2026-12-{i:02d}"


def _run(st, cfg, n, stats, al):
    return curated.source_health(st, cfg, n, Counter(stats), alert=al.open, clear=al.close)


def test_silent_source_alerts_after_n_nights_and_clears_when_items_return():
    cfg, st, al = _cfg([{"name": "a", "tier": 1, "kind": "rss", "url": "u"}]), MemoryStorage(), Alerts()
    for i in (1, 2):
        assert _run(st, cfg, _night(i), {"feed_items:a": 0}, al) == []
    assert _run(st, cfg, _night(3), {"feed_items:a": 0, "source_error:a:no_listing_cards": 1}, al) == \
        ["Curated source silent: a"]
    _, body = al.opened[0]
    assert "3 nights in a row" in body and "no_listing_cards" in body
    # the same night counted again (a second ingestion) doesn't add a night
    _run(st, cfg, _night(3), {"feed_items:a": 0}, al)
    state, _ = st.get_json("job", curated.HEALTH_KEY)
    assert state["a"]["zero_nights"] == 3
    # items again: the streak resets and the alert is closed
    assert _run(st, cfg, _night(4), {"feed_items:a": 2, "feed_linked:a": 1}, al) == []
    assert "Curated source silent: a" in al.closed
    state, _ = st.get_json("job", curated.HEALTH_KEY)
    assert state["a"] == {"zero_nights": 0, "last_night": _night(4), "last_items_night": _night(4)}


def test_items_with_no_links_count_as_silent_only_when_fetches_failed():
    cfg = _cfg([{"name": "a", "tier": 1, "kind": "rss", "url": "u"}], default=1)
    st, al = MemoryStorage(), Alerts()
    # items that link no paper, no errors (Quanta, Spectrum often): not silent
    assert _run(st, cfg, _night(1), {"feed_items:a": 3, "feed_linked:a": 0}, al) == []
    # items but every article page refused: silent
    assert _run(st, cfg, _night(2), {"feed_items:a": 3, "feed_linked:a": 0,
                                     "page_fetch_failed:a:HttpError:403@h": 3}, al) == ["Curated source silent: a"]


def test_per_source_limit_and_disabled_sources():
    cfg = _cfg([{"name": "a", "tier": 1, "kind": "rss", "url": "u", "zero_alert_nights": 2},
                {"name": "b", "tier": 1, "kind": "rss", "url": "u"},
                {"name": "off", "tier": 4, "kind": "rss", "url": "u", "enabled": False}], default=5)
    st, al = MemoryStorage(), Alerts()
    zero = {"feed_items:a": 0, "feed_items:b": 0}
    _run(st, cfg, _night(1), zero, al)
    assert _run(st, cfg, _night(2), zero, al) == ["Curated source silent: a"]
    state, _ = st.get_json("job", curated.HEALTH_KEY)
    assert set(state) == {"a", "b"} and state["b"]["zero_nights"] == 2


def test_state_is_dropped_when_a_source_is_removed_or_disabled():
    a = {"name": "a", "tier": 1, "kind": "rss", "url": "u"}
    b = {"name": "b", "tier": 1, "kind": "rss", "url": "u"}
    st, al = MemoryStorage(), Alerts()
    _run(st, _cfg([a, b]), _night(1), {"feed_items:a": 0, "feed_items:b": 0}, al)
    _run(st, _cfg([a, dict(b, enabled=False)]), _night(2), {"feed_items:a": 0}, al)
    state, _ = st.get_json("job", curated.HEALTH_KEY)
    assert set(state) == {"a"}
    _run(st, _cfg([]), _night(3), {}, al)
    state, _ = st.get_json("job", curated.HEALTH_KEY)
    assert state == {}


def test_a_night_without_measurements_is_not_counted():
    cfg = _cfg([{"name": "a", "tier": 1, "kind": "rss", "url": "u"}], default=2)
    st, al = MemoryStorage(), Alerts()
    _run(st, cfg, _night(1), {"feed_items:a": 0}, al)
    # the curated lane failed: its counts are absent or partial; neither silent nor healthy
    assert _run(st, cfg, _night(2), {"curated_failed:RuntimeError": 1}, al) == []
    assert _run(st, cfg, _night(3), {"curated_failed:RuntimeError": 1, "feed_items:a": 0}, al) == []
    # no feed_items:a count at all
    assert _run(st, cfg, _night(4), {"feed_items:other": 0}, al) == []
    state, _ = st.get_json("job", curated.HEALTH_KEY)
    assert state["a"]["zero_nights"] == 1 and state["a"]["last_night"] == _night(1)
    assert al.opened == [] and al.closed == []
    # measured again: the streak goes on from where it was
    assert _run(st, cfg, _night(5), {"feed_items:a": 0}, al) == ["Curated source silent: a"]


def test_a_silent_night_turns_healthy_if_a_later_run_gets_items():
    cfg = _cfg([{"name": "a", "tier": 1, "kind": "rss", "url": "u"}], default=2)
    st, al = MemoryStorage(), Alerts()
    _run(st, cfg, _night(1), {"feed_items:a": 0}, al)
    assert _run(st, cfg, _night(2), {"feed_items:a": 0}, al) == ["Curated source silent: a"]
    # a second run the same night gets items: the night is healthy and the alert closes
    assert _run(st, cfg, _night(2), {"feed_items:a": 1, "feed_linked:a": 1}, al) == []
    state, _ = st.get_json("job", curated.HEALTH_KEY)
    assert state["a"] == {"zero_nights": 0, "last_night": _night(2), "last_items_night": _night(2)}
    assert al.closed == ["Curated source silent: a"]
    # a later silent run that night doesn't undo a healthy night
    _run(st, cfg, _night(2), {"feed_items:a": 0}, al)
    state, _ = st.get_json("job", curated.HEALTH_KEY)
    assert state["a"]["zero_nights"] == 0


def test_alert_is_closed_only_when_the_streak_had_reached_the_limit():
    cfg = _cfg([{"name": "a", "tier": 1, "kind": "rss", "url": "u"}], default=3)
    st, al = MemoryStorage(), Alerts()
    _run(st, cfg, _night(1), {"feed_items:a": 1, "feed_linked:a": 1}, al)      # healthy, no streak
    _run(st, cfg, _night(2), {"feed_items:a": 0}, al)
    _run(st, cfg, _night(3), {"feed_items:a": 2, "feed_linked:a": 1}, al)      # streak 1 < 3
    assert al.closed == []


def test_config_limits():
    assert CFG["curated"]["zero_alert_nights"] >= 7
    for s in feeds.enabled(CFG["sources"]):
        assert int(s.get("zero_alert_nights", CFG["curated"]["zero_alert_nights"])) >= 7, s["name"]
    for s in CFG["sources"]:
        if s["kind"] == "openalex_commentary":
            assert s.get("max_refs", 1) == 1, s["name"]          # the companion: the newest reference
    assert SPECS["nm_news_views"]["zero_alert_nights"] == 10
    assert SPECS["natmachintell_news_views"]["zero_alert_nights"] == 14


def test_triage_stage_records_source_health():
    t = night.Triage(MemoryStorage(), CFG, client_factory=lambda: None,
                     ingest_fn=lambda cfg, d, **kw: ([], Counter({"feed_items:quanta": 0})))
    stage = {}
    assert t.start({"night": "2026-12-07"}, stage, None) is None
    state, _ = t.s.get_json("job", curated.HEALTH_KEY)
    assert state["quanta"]["zero_nights"] == 1 and state["quanta"]["last_night"] == "2026-12-07"
