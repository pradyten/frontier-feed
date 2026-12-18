"""S5 (#35) with the OpenAlex commentary sources from #83 (Nature Medicine and NMI News & Views).

These sources have no feed. Preflight checks each one with a free OpenAlex source lookup, and the
commentary rebuild reads them from OpenAlex window by window through the night's own code
(ingest/commentary.py), so the companion rule is the night's: newest reference within
curated.companion_max_age_days, max_refs 1. ICLR preflight fails, not skips, without the OpenReview
login. No network: fake clients."""

import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from spikes import s5 as main
from spikes import s5_common as cm

FX = Path(__file__).parent / "fixtures" / "s5"
NM, NMI, NATURE = "S203256638", "S2912241403", "S137773608"


class FakeOA:
    """OpenAlex list calls as commentary.items makes them. `works`: {source id: [(W id, doi, date)]};
    `refs`: {W id: [(doi, date)]}."""

    def __init__(self, works, refs, stop_on=None, full=False):
        self.works, self.refs, self.stop_on, self.full = works, refs, stop_on, full
        self.list_calls, self.cost_usd, self.filters = 0, 0.0, []

    def _get(self, path, **kw):
        f = kw["filter"]
        self.filters.append(f)
        if self.stop_on and self.stop_on in f:
            raise cm.OpenAlexDailyStop("daily stop")
        if f.startswith("cited_by:"):
            wid = f.split(":", 1)[1]
            return {"results": [{"id": f"https://openalex.org/W{i}", "doi": "https://doi.org/" + d,
                                 "publication_date": p} for i, (d, p) in enumerate(self.refs.get(wid, []))]}
        src = re.search(r"primary_location\.source\.id:(\w+)", f).group(1)
        lo = date.fromisoformat(re.search(r"from_publication_date:([\d-]+)", f).group(1))
        hi = date.fromisoformat(re.search(r"to_publication_date:([\d-]+)", f).group(1))
        if self.full:
            return {"results": [{"id": f"https://openalex.org/WX{i}", "doi": None, "publication_date": str(lo)}
                                for i in range(kw["per_page"])]}
        res = [{"id": f"https://openalex.org/{w}", "doi": "https://doi.org/" + doi, "publication_date": p,
                "referenced_works_count": len(self.refs.get(w, []))}
               for w, doi, p in self.works.get(src, []) if lo <= date.fromisoformat(p) <= hi]
        return {"results": res}


def specs():
    cfg = cm.load_pipeline()
    return cfg, [s for s in cfg["sources"] if s["kind"] == "openalex_commentary"]


WORKS = {NM: [("W1", "10.1038/s41591-025-00001-x", "2025-02-10"),
              ("W2", "10.1038/s41591-025-00002-x", "2025-04-01")],
         NMI: [("W3", "10.1038/s42256-025-00003-x", "2025-03-20")],
         NATURE: [("W9", "10.1038/d41586-025-00009-x", "2025-02-01")]}
REFS = {"W1": [("10.1038/s41591-025-11111-1", "2025-01-20"),     # newest within 120 days: the companion
               ("10.1038/s41591-024-22222-2", "2024-12-01"),     # older recent ref: max_refs 1 drops it
               ("10.1000/old-landmark", "2010-05-01")],
        "W2": [("10.1000/background", "2023-01-01")],              # only old refs: no companion
        "W3": [("10.48550/arxiv.2502.01234", "2025-02-14")]}     # arXiv DOI becomes an arxiv ref


def test_rebuild_tiles_windows_and_uses_the_night_companion_rule():
    cfg, oac = specs()
    oa = FakeOA(WORKS, REFS)
    enabled = [dict(s, lookback_days=0) for s in oac if s.get("enabled", True)]
    items = main.openalex_commentary(oa, None, enabled, date(2025, 1, 13), date(2025, 4, 30),
                                     cfg["curated"], Counter(), 60)
    got = {it.url: it.refs for it in items}
    assert got == {"https://doi.org/10.1038/s41591-025-00001-x": [("doi", "10.1038/s41591-025-11111-1")],
                   "https://doi.org/10.1038/s41591-025-00002-x": [],
                   "https://doi.org/10.1038/s42256-025-00003-x": [("arxiv", "2502.01234")]}
    lists = [f for f in oa.filters if f.startswith("primary_location")]
    nm = [re.findall(r"(?:from|to)_publication_date:([\d-]+)", f) for f in lists if NM in f]
    assert nm == [["2025-01-13", "2025-03-13"], ["2025-03-14", "2025-04-30"]]   # tiled, no look-back
    assert not any(NATURE in f for f in oa.filters)                              # disabled source
    assert oa.list_calls == len(oa.filters)                                       # metered on the real client


def test_daily_stop_is_not_swallowed():
    cfg, oac = specs()
    oa = FakeOA(WORKS, REFS, stop_on="cited_by:W1")
    with pytest.raises(cm.OpenAlexDailyStop):
        main.openalex_commentary(oa, None, [dict(oac[1], lookback_days=0)], date(2025, 1, 13),
                                 date(2025, 4, 30), cfg["curated"], Counter(), 60)


def test_a_full_window_stops_rather_than_dropping_works():
    cfg, oac = specs()
    with pytest.raises(main.WindowFull):
        main.openalex_commentary(FakeOA(WORKS, REFS, full=True), None, [dict(oac[1], lookback_days=0)],
                                 date(2025, 1, 13), date(2025, 4, 30), cfg["curated"], Counter(), 60)


def test_fetch_commentary_includes_openalex_sources(monkeypatch):
    from frontier_feed.ingest import community, feeds
    s5, cfg = cm.load_s5(), cm.load_pipeline()
    s5["signals"]["commentary"]["from"] = "2025-01-13"
    seen = {}

    real = feeds.collect

    def collect(h, specs, d0, d1, stats=None, defaults=None, oa=None):
        if any(s["kind"] == "rss" for s in specs):
            seen["rss"] = [s["name"] for s in specs]
            seen["defaults"] = defaults
            return []
        return real(h, specs, d0, d1, stats=stats, defaults=defaults, oa=oa)
    monkeypatch.setattr(feeds, "collect", collect)
    monkeypatch.setattr(community, "hf_daily", lambda h, d0, d1: [])
    oa = FakeOA(WORKS, REFS)
    out = main.fetch_commentary(None, s5, cfg, oa)
    assert {(x["source"], x["kind"], x["id"]) for x in out} == {
        ("nm_news_views", "doi", "10.1038/s41591-025-11111-1"),
        ("natmachintell_news_views", "arxiv", "2502.01234")}
    assert all(x["tier"] == 1 and x["date"] for x in out)
    assert "ieee_spectrum" not in seen["rss"] and "aps_editors_suggestions" not in seen["rss"]
    assert "nature.com" in seen["defaults"]["no_fetch_hosts"]                     # night's no-fetch rule


# ---- preflight --------------------------------------------------------------------------------------
class PreflightHttp:
    max_retries = 3

    def __init__(self, login_ok=True):
        self.urls, self.login_ok, self.cache_hits = [], login_ok, {}

    def get(self, url, params=None, **kw):
        self.urls.append(url)
        m = re.search(r"/sources/(S\d+)$", url)
        if m:
            name = {NM: "Nature Medicine", NMI: "Nature Machine Intelligence"}[m.group(1)]
            return {"id": f"https://openalex.org/{m.group(1)}", "display_name": name}
        if url.endswith("/notes"):
            return json.loads((FX / "openreview_notes.json").read_text())
        raise RuntimeError("offline")

    def post(self, url, json_body=None, **kw):
        if url.endswith("/login") and self.login_ok:
            return {"token": "T"}
        raise RuntimeError("offline")


@pytest.fixture
def preflight(monkeypatch, tmp_path):
    for k in ("OPENREVIEW_USERNAME", "OPENREVIEW_PASSWORD", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(cm, "OUT", tmp_path / "s5")
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=None))
    s5, cfg = cm.load_s5(), cm.load_pipeline()

    def run(capsys, http):
        monkeypatch.setattr(cm, "http", lambda s5, **kw: http)
        main.phase_preflight(SimpleNamespace(), s5, cfg)
        return capsys.readouterr().out
    return run


def test_preflight_checks_openalex_sources_by_lookup(preflight, capsys):
    h = PreflightHttp()
    out = preflight(capsys, h)
    assert "openalex nm_news_views" in out and "ok (Nature Medicine)" in out
    assert "ok (Nature Machine Intelligence)" in out
    assert "nature_news_views" not in out                                        # disabled
    assert "feed nm_news_views" not in out and "feed ieee_spectrum" not in out
    assert not any("nature.com" in u for u in h.urls)


def test_preflight_iclr_fails_without_login(preflight, capsys):
    out = preflight(capsys, PreflightHttp())
    line = next(l for l in out.splitlines() if "openreview iclr" in l)
    assert "FAIL" in line and "SKIPPED" not in line


def test_preflight_iclr_ok_with_login_and_never_prints_it(preflight, capsys, monkeypatch):
    monkeypatch.setenv("OPENREVIEW_USERNAME", "user-secret-name")
    monkeypatch.setenv("OPENREVIEW_PASSWORD", "pw-secret-value")
    out = preflight(capsys, PreflightHttp())
    line = next(l for l in out.splitlines() if "openreview iclr" in l)
    assert line.split()[3] == "ok" and "readable review ratings" in line
    assert "user-secret-name" not in out and "pw-secret-value" not in out
    pf = json.loads((cm.OUT / "preflight.json").read_text())
    assert pf["iclr_reviews_public"] is True and "pw-secret-value" not in json.dumps(pf)


def test_a_failed_window_stops_the_fetch():
    from frontier_feed.http import HttpError
    cfg, oac = specs()

    class Broken(FakeOA):
        def _get(self, path, **kw):
            if kw["filter"].startswith("primary_location") and "2025-03-14" in kw["filter"]:
                raise HttpError("HTTP 503: api.openalex.org", status=503, host="api.openalex.org")
            return super()._get(path, **kw)
    with pytest.raises(RuntimeError, match="window 2025-03-14..2025-04-30 failed"):
        main.openalex_commentary(Broken(WORKS, REFS), None, [dict(oac[1], lookback_days=0)],
                                 date(2025, 1, 13), date(2025, 4, 30), cfg["curated"], Counter(), 60)
