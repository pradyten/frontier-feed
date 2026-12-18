"""S5 (#35): the fetch, filter (dry run), signals, triage/probe/judge (dry run) phases end to end with
fake network clients serving the hand-written fixtures. Checks the file layout and that the phases
chain; no network, no API."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from frontier_feed import store
from spikes import s5 as main
from spikes import s5_common as cm
from spikes import s5_judge as jd

FX = Path(__file__).parent / "fixtures" / "s5"
FEED = (FX / "arxiv_feed.xml").read_text()


class FakeHttp:
    def __init__(self):
        self.calls = []

    def get(self, url, params=None, **kw):
        self.calls.append(url)
        if "export.arxiv.org" in url:
            return FEED
        if url.endswith("/papers/2501.00001"):
            return json.loads((FX / "hf_paper.json").read_text())
        if "/papers/" in url:
            from frontier_feed.http import HttpError
            raise HttpError("HTTP 404: x")
        if url.endswith("/models"):
            return json.loads((FX / "hf_models.json").read_text())
        if "api.crossref.org" in url:
            return json.loads((FX / "crossref_works.json").read_text())
        if url.endswith("/citations"):
            return json.loads((FX / "s2_citations.json").read_text()) | {"next": None}
        raise AssertionError(url)

    def post(self, url, params=None, json_body=None, **kw):
        assert url.endswith("/paper/batch")
        ids = json_body["ids"]
        if params["fields"] == "citations.publicationDate":
            return [{"paperId": i, "citations": [{"publicationDate": "2025-02-01"}, {"publicationDate": None}]} for i in ids]
        return [{"paperId": i, "citationCount": 2, "influentialCitationCount": 1 if "00001" in i else 0,
                 "venue": "", "publicationVenue": None} for i in ids]


class FakeOA:
    def __init__(self):
        self.list_calls, self.cost_usd = 0, 0.0

    def works(self, filt):
        return iter([])

    def topics_for_arxiv(self, ids):
        return {}

    def by_doi(self, doi):
        return None

    def _get(self, path, **kw):
        if kw.get("filter", "").startswith("cites:"):
            return {"meta": {}, "results": [{"publication_date": "2025-02-02"}]}
        return {"meta": {}, "results": [json.loads((FX / "openalex_work.json").read_text())]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "OUT", tmp_path / "s5")
    monkeypatch.setattr(cm, "DEV_SPEND_LOG", tmp_path / "dev_spend.jsonl")
    h, oa = FakeHttp(), FakeOA()
    monkeypatch.setattr(cm, "http", lambda s5, **kw: h)
    monkeypatch.setattr(cm, "metered_openalex", lambda hh, s5, **kw: oa)
    from frontier_feed.ingest import community, feeds
    from frontier_feed.ingest.feeds import FeedItem
    from datetime import date
    item = FeedItem("quanta", 1, "https://example.org/story", date(2026, 8, 10), [("arxiv", "2501.00001")])
    monkeypatch.setattr(feeds, "collect", lambda h, specs, d0, d1, **kw: [item] if any(s["kind"] == "rss" for s in specs) else [])
    monkeypatch.setattr(community, "hf_daily", lambda h, d0, d1: [])
    s5 = cm.load_s5()
    s5["judge_pool"].update({"from": "2026-07-01", "to": "2026-07-04", "always": ["2026-07-02", "2026-07-02"]})
    s5["analysis"]["bootstrap"] = 20
    return SimpleNamespace(s5=s5, cfg=cm.load_pipeline(), h=h, out=tmp_path / "s5")


def args(**kw):
    return SimpleNamespace(**({"dry_run": False, "refresh": False, "max_usd": None, "setup": None, "model": None} | kw))


def keep_all(out):
    rows = []
    for name in ("C1", "C2", "pool", "positives"):
        for r in store.iter_jsonl(out / "cohorts" / f"{name}.sample.jsonl" if name != "positives" else out / "cohorts" / "positives.jsonl"):
            from frontier_feed import store as fs
            rows.append({"id": jd.rid("F", fs.candidate_from_dict(r["c"]).key), "usage": {}, "err": None,
                         "text": json.dumps({"item_type": "frontier", "in_scope": True, "junk_reason": "none", "hype": False})})
    store.append_jsonl(out / "batches" / "junk.jsonl", rows)


def test_fetch_filter_signals_and_dry_runs(env, capsys):
    s5, cfg, out = env.s5, env.cfg, env.out
    assert main.phase_fetch(args(), s5, cfg)
    meta = store.load(out / "cohorts" / "meta.json")
    assert meta["C1"]["population"] == {"quantum": 1, "robotics": 1}
    c1 = list(store.iter_jsonl(out / "cohorts" / "C1.sample.jsonl"))
    assert {r["week"] for r in c1} == {0} and all(r["cohort"] == "C1" for r in c1)
    # the commentary item links 2501.00001, but it was published in Jan 2025: not a pool positive
    assert list(store.iter_jsonl(out / "cohorts" / "positives.jsonl")) == []
    assert store.load(out / "commentary.json")[0]["source"] == "quanta"

    assert main.phase_filter(args(dry_run=True), s5, cfg)
    assert "to run" in capsys.readouterr().out
    keep_all(out)
    assert main.phase_signals(args(), s5, cfg)
    sig = store.load(out / "signals" / "C1.json")
    a = sig["arxiv:2501.00001"]
    assert a["s2"]["cite_dates"] == ["2025-02-01"] and a["s2"]["undated"] == 1
    assert a["s2"]["influential_dates"] == ["2025-03-01"]
    assert a["openalex"]["pct_top10"] is True
    assert a["crossref"]["published"] == "2025-06-03"              # journal DOI from the arXiv record
    assert len(a["hf"]["models"]) == 2
    assert "arxiv:2501.00002" not in sig                         # abstract < 40 chars: dropped for free
    assert set(sig["_done"]) == {"s2", "openalex", "crossref", "hf"}
    n_calls = len(env.h.calls)
    main.phase_signals(args(), s5, cfg)                               # resumable: nothing refetched
    assert len(env.h.calls) == n_calls

    for phase in (main.phase_triage, main.phase_probe, main.phase_judge):
        assert phase(args(dry_run=True), s5, cfg)
    text = capsys.readouterr().out
    assert "[triage]" in text and "[probe]" in text and "[judge_J4]" in text
    js = list(store.iter_jsonl(out / "judge_set.jsonl"))
    assert js and not any(x["positive"] for x in js)                # no curated positives in this fixture

    assert main.phase_backtest(args(), s5, cfg)
    t = store.load(out / "tables.json")
    assert t["survival"]["C1"]["survived"] == {"robotics": 1}
    assert t["survival"]["C1"]["drops"] == {"no_abstract": 1}
    assert main.phase_report(args(), s5, cfg)


def test_estimate_matches_plan_scale(env, capsys):
    assert main.phase_estimate(args(), env.s5, env.cfg)
    total = float(capsys.readouterr().out.split("**Total** | | **")[1].split("**")[0])
    assert 4.0 < total < env.s5["budget"]["max_usd"]                # plan: ~$6 expected, hard stop $9.5


def test_main_hard_stop_exit_code(env, monkeypatch):
    def boom(a, s5, cfg):
        raise cm.BudgetExceeded("x")
    monkeypatch.setattr(main, "phase_triage", boom)
    assert main.main(["--phase", "triage"]) == 2
    assert main.main(["--phase", "estimate", "--max-usd", "50"]) == 0


def test_curated_positives_window_age_and_tier(env, monkeypatch):
    from spikes import s5_cohorts as co
    recs, _ = co.parse_feed(FEED)
    for r in recs:
        r["c"]["published"] = "2026-07-02"
    monkeypatch.setattr(co, "lookup_arxiv", lambda h, ids: [r for r in recs if r["c"]["arxiv_id"] in ids])
    comm = [
        {"kind": "arxiv", "id": "2501.00001", "source": "quanta", "url": "u1", "date": "2026-07-03", "tier": 1},
        {"kind": "arxiv", "id": "2501.00002", "source": "hf", "url": "u2", "date": "2026-07-03", "tier": 5},
        {"kind": "arxiv", "id": "2501.00001", "source": "blog_tao", "url": "u3", "date": "2026-07-04", "tier": 4},
    ]
    pos = main.curated_positives(env.h, FakeOA(), env.s5, env.cfg, comm)
    assert [p["c"]["arxiv_id"] for p in pos] == ["2501.00001"]          # once, tier-5 never a positive
    assert pos[0]["curated_tier"] == 1 and pos[0]["c"]["group"] == "robotics"
    late = [dict(comm[0], date="2027-03-01")]                          # > link_max_age_days after publication
    assert main.curated_positives(env.h, FakeOA(), env.s5, env.cfg, late) == []
