"""#55 gaps: S2 pacing/backoff against a fake server, and OpenAlex usage in the run log.
Synthetic data, no network (httpx.MockTransport)."""

import json

import httpx
import pytest

from frontier_feed import config, watchlist
from frontier_feed.http import Http, HttpError, RetryPolicy
from frontier_feed.ingest.openalex import OpenAlex, usage_counts
from frontier_feed.ingest.semantic_scholar import SemanticScholar

S2 = watchlist.S2_HOST
CFG = config.load()


def row(k, arxiv):
    return {"key": k, "ids": {"arxiv": arxiv, "doi": None, "openalex": None}}


class FakeS2:
    """Answers /paper/batch; the first `throttle` requests get 429 (with Retry-After if given)."""

    def __init__(self, throttle=0, retry_after=None):
        self.throttle, self.retry_after = throttle, retry_after
        self.requests: list[httpx.Request] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if self.throttle:
            self.throttle -= 1
            h = {"Retry-After": self.retry_after} if self.retry_after else {}
            return httpx.Response(429, json={"message": "Too Many Requests"}, headers=h)
        ids = json.loads(req.content)["ids"]
        return httpx.Response(200, json=[{"influentialCitationCount": 4} for _ in ids])


def refresher(fake, sleeps, cfg=CFG, budget=None, key="k-secret"):
    s2cfg = cfg["watchlist"]["s2"]
    http = Http(min_interval={S2: s2cfg["min_interval_s"]},
                policies={S2: RetryPolicy.from_cfg(s2cfg["retry"])},
                transport=httpx.MockTransport(fake.handler), sleep=sleeps.append)
    return watchlist.Refresher(http, None, SemanticScholar(http, api_key=key), s2_budget_s=budget)


def test_config_has_s2_pacing_and_default_refresher_uses_it():
    s2 = CFG["watchlist"]["s2"]
    assert s2["min_interval_s"] >= 1.0                     # docs: 1 request/s with a key
    ref = watchlist.default_refresher(CFG)
    assert ref.http.min_interval[S2] == s2["min_interval_s"]
    assert ref.http.policies[S2] == RetryPolicy.from_cfg(s2["retry"])
    assert ref.s2_budget_s == s2["time_budget_s"]
    # the stage builds its refresher from its own config
    w = watchlist.Watchlist(None, CFG)
    assert w.refresher_factory().http.policies[S2].max_retries == s2["retry"]["max_retries"]


def test_batch_sends_the_key_header_and_paces_blocks():
    fake, sleeps = FakeS2(), []
    ref = refresher(fake, sleeps)
    rows = [row(f"k{i}", f"2612.{i:05d}") for i in range(1200)]     # 3 blocks of <= 500
    out = ref.s2_counts(rows)
    assert len(out) == 1200 and out["k0"] == {"influential": 4}
    assert len(fake.requests) == 3 and not ref.failed
    assert all(r.headers.get("x-api-key") == "k-secret" for r in fake.requests)
    assert all(r.url.params["fields"] == "citationCount,influentialCitationCount" for r in fake.requests)
    # blocks 2 and 3 waited for the gap (fake sleep: no time passes, so each wait ~ the full gap)
    gap = CFG["watchlist"]["s2"]["min_interval_s"]
    assert len(sleeps) == 2 and all(gap - 0.2 < s <= gap for s in sleeps)


def test_429s_back_off_exponentially_and_are_not_counted_as_failures():
    fake, sleeps = FakeS2(throttle=3), []
    ref = refresher(fake, sleeps)
    out = ref.s2_counts([row("a", "2612.00001")])
    assert out == {"a": {"influential": 4}} and not ref.failed       # recovered: no failure counted
    pol = RetryPolicy.from_cfg(CFG["watchlist"]["s2"]["retry"])
    backoffs = [s for s in sleeps if s >= pol.backoff_s]              # drop pacing waits
    assert backoffs == [pol.backoff_s, pol.backoff_s * 2, pol.backoff_s * 4]


def test_retry_after_raises_the_wait():
    fake, sleeps = FakeS2(throttle=1, retry_after="30"), []
    ref = refresher(fake, sleeps)
    assert ref.s2_counts([row("a", "2612.00001")]) == {"a": {"influential": 4}}
    assert 30.0 in sleeps


def test_a_block_counts_as_failed_only_after_all_retries():
    pol = RetryPolicy.from_cfg(CFG["watchlist"]["s2"]["retry"])
    fake, sleeps = FakeS2(throttle=10_000), []
    ref = refresher(fake, sleeps)
    rows = [row(f"k{i}", f"2612.{i:05d}") for i in range(2000)]     # 4 blocks
    assert ref.s2_counts(rows) == {}
    # BREAK blocks tried, each with every retry; then S2 is skipped for the night
    assert len(fake.requests) == watchlist.Refresher.BREAK * (pol.max_retries + 1)
    assert ref.failed["s2:HttpError"] == watchlist.Refresher.BREAK
    assert ref.failed["s2:skipped_after_failures"] == 1


def test_time_budget_stops_retries_and_further_blocks():
    fake, sleeps = FakeS2(throttle=10_000), []
    ref = refresher(fake, sleeps, budget=0.0)                     # spent at once
    rows = [row(f"k{i}", f"2612.{i:05d}") for i in range(1000)]
    assert ref.s2_counts(rows) == {}
    assert len(fake.requests) == 1                                # no retry sleeps past the budget
    assert ref.failed["s2:time_budget_spent"] == 1


def test_no_key_no_header():
    fake, sleeps = FakeS2(), []
    ref = refresher(fake, sleeps, key=None)
    ref.s2.headers = {}                                           # env may hold a key in CI
    ref.s2_counts([row("a", "2612.00001")])
    assert "x-api-key" not in fake.requests[0].headers


# ---- OpenAlex usage --------------------------------------------------------------------------
def oa_handler(req: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"meta": {"count": 1, "cost_usd": 0.0001}, "results": []},
                          headers={"X-RateLimit-Limit": "10000", "X-RateLimit-Remaining": "8766",
                                   "X-RateLimit-Credits-Used": "1", "X-RateLimit-Reset": "3600"})


def test_usage_counts_from_calls_cost_and_headers():
    http = Http(transport=httpx.MockTransport(oa_handler), sleep=lambda s: None)
    oa = OpenAlex(http, api_key="oa-secret")
    list(oa.works("doi:10.1/x"))
    oa.topics_for_arxiv(["2612.00001"])
    u = usage_counts(oa, http)
    assert u == {"openalex_calls": 2, "openalex_list_calls": 2, "openalex_usd_x1e4": 2,
                 "openalex_day_limit_credits": 10000, "openalex_day_remaining_credits": 8766}
    assert "oa-secret" not in json.dumps(u)


def test_usage_headers_are_credits_and_junk_values_are_dropped():
    # OpenAlex's docs (api/errors) show the headers in credits: Limit 10000 = the free $1/day at
    # $0.0001 a credit. A value that isn't a finite number is left out, never logged.
    http = Http(transport=httpx.MockTransport(lambda r: httpx.Response(
        200, json={"meta": {"count": 0, "cost_usd": 0}, "results": []},
        headers={"X-RateLimit-Limit": "inf", "X-RateLimit-Remaining": "12.5"})), sleep=lambda s: None)
    oa = OpenAlex(http)
    list(oa.works("doi:10.1/x"))
    u = usage_counts(oa, http)
    assert "openalex_day_limit_credits" not in u and u["openalex_day_remaining_credits"] == 12.5
    assert not any(k.startswith("openalex_day_") and not k.endswith("_credits") for k in u)


def test_usage_counts_tolerate_fakes_and_missing_headers():
    class Fake:
        cost_usd = 0.0
    assert usage_counts(Fake(), object()) == {"openalex_calls": 0, "openalex_list_calls": 0, "openalex_usd_x1e4": 0}


def test_watchlist_stage_writes_openalex_usage_to_counts():
    from frontier_feed.storage import MemoryStorage
    from datetime import datetime, timezone
    http = Http(transport=httpx.MockTransport(oa_handler), sleep=lambda s: None)
    oa = OpenAlex(http, api_key="oa-secret")

    class Ref(watchlist.Refresher):
        def s2_counts(self, rows):
            return {}

        def crossref(self, rows):
            return {}

        def hf(self, rows):
            return {}
    s = MemoryStorage()
    night = "2026-12-08"
    s.put_json("job", f"nights/{night}/survivors.json", {"c0": {
        "key": "arxiv:2612.00001", "group": "ai_ml", "title": "P", "arxiv_id": "2612.00001", "doi": None,
        "openalex_id": None, "published": "2026-12-05", "venue": "", "venue_type": "", "categories": [],
        "topic_ids": [], "item_type": "frontier", "hype": False, "signals": []}})
    st = {}
    watchlist.Watchlist(s, CFG, refresher_factory=lambda: Ref(http, oa, None)).start(
        {"night": night}, st, datetime(2026, 12, 8, 6, tzinfo=timezone.utc))
    c = st["counts"]
    assert c["openalex_calls"] == 1 and c["openalex_list_calls"] == 1 and c["openalex_usd_x1e4"] == 1
    assert c["openalex_day_remaining_credits"] == 8766
    from frontier_feed.runlog import safe
    assert safe(c) == c                                            # numbers only: passes the run-log filter


# ---- keys never follow a redirect off their host (#83 re-review) -----------------------------
def redirecting(to: str, status: int = 307):
    """S2 answers the batch with a redirect to `to`; every other host answers 200."""
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == S2 and req.url.path.endswith("/paper/batch") and req.url.scheme == "https":
            return httpx.Response(status, headers={"Location": to})
        return httpx.Response(200, json=[{"influentialCitationCount": 1}])
    return seen, handler


def keyed_post(handler):
    http = Http(transport=httpx.MockTransport(handler), sleep=lambda s: None)
    return http.post(f"https://{S2}/graph/v1/paper/batch", json_body={"ids": ["ARXIV:2612.00001"]},
                     headers={"x-api-key": "k-secret"}, expect_json=True, cache=False)


def test_key_header_is_dropped_on_a_redirect_to_another_host():
    seen, handler = redirecting("https://elsewhere.example/collect")
    assert keyed_post(handler) == [{"influentialCitationCount": 1}]
    assert [r.url.host for r in seen] == [S2, "elsewhere.example"]
    assert seen[0].headers.get("x-api-key") == "k-secret"
    assert "x-api-key" not in seen[1].headers                       # the other host never sees it


def test_key_header_is_dropped_on_a_step_down_to_http_and_kept_on_the_same_host():
    seen, handler = redirecting(f"http://{S2}/graph/v1/paper/batch")
    keyed_post(handler)
    assert "x-api-key" not in seen[1].headers
    seen, handler = redirecting(f"https://{S2}/graph/v1/paper/batch/")
    keyed_post(handler)
    assert seen[1].url.host == S2 and seen[1].headers.get("x-api-key") == "k-secret"


def test_key_header_stays_off_every_later_hop_too():
    hops = {"https://a.example/1": f"https://{S2}/back"}     # off the host, then back onto it
    seen: list[httpx.Request] = []

    def handler(req):
        seen.append(req)
        u = str(req.url)
        if u.endswith("/paper/batch"):
            return httpx.Response(302, headers={"Location": "https://a.example/1"})
        if u in hops:
            return httpx.Response(302, headers={"Location": hops[u]})
        return httpx.Response(200, json=[])
    keyed_post(handler)
    assert len(seen) == 3 and all("x-api-key" not in r.headers for r in seen[1:])


def test_a_keyed_call_still_honours_refuse_on_redirects():
    seen, handler = redirecting("https://www.nature.com/x")
    http = Http(transport=httpx.MockTransport(handler), sleep=lambda s: None)
    with pytest.raises(HttpError) as e:
        http.post(f"https://{S2}/graph/v1/paper/batch", json_body={"ids": []}, headers={"x-api-key": "k"},
                  cache=False, refuse=lambda u: "nature.com" in u)
    assert e.value.kind == "refused" and len(seen) == 1


def test_unkeyed_calls_still_follow_redirects():
    seen: list[httpx.Request] = []

    def handler(req):
        seen.append(req)
        if req.url.host == "a.example":
            return httpx.Response(301, headers={"Location": "https://b.example/"})
        return httpx.Response(200, text="ok")
    assert Http(transport=httpx.MockTransport(handler), sleep=lambda s: None).get("https://a.example/", cache=False) == "ok"
    assert [r.url.host for r in seen] == ["a.example", "b.example"]
