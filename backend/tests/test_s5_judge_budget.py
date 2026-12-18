"""S5 (#35): judge request building (venue and author hiding, J3 reuse, pairs), the triage baseline
and probe requests, the spend guard (hard stop, note, dry run, resume) and the backtest grid,
then the backtest and report phases end to end on synthetic data (no network, no API)."""

import json
import re
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from frontier_feed import store
from spikes import s5_backtest as bt
from spikes import s5_common as cm
from spikes import s5_judge as jd

S5 = cm.load_s5()
CFG = cm.load_pipeline()
CID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def item(jid, group="space", target="curated", kind="journal", positive=False):
    return {"jid": jid, "group": group, "target": target, "positive": positive, "title": "Placeholder",
            "abstract": "Placeholder abstract.", "authors": [{"name": "Ada Example", "affiliations": ["Inst"]}],
            "source_kind": kind, "categories": ["astro-ph.GA"], "venue": "Nature Astronomy"}


def test_paper_text_hides_venue_and_authors_unless_asked():
    it = item("a")
    t = jd.paper_text(it)
    assert "Nature Astronomy" not in t and "Source: journal article" in t and "Ada" not in t
    assert "Source: Nature Astronomy" in jd.paper_text(it, show_venue=True)
    assert "Authors: Ada Example (Inst)" in jd.paper_text(it, show_authors=True)
    assert "Source: arXiv preprint (astro-ph.GA)" in jd.paper_text(item("b", kind="arxiv"))
    assert "Source: preprint" in jd.paper_text(item("c", kind="iclr"))


def test_score_requests_setups():
    items = [item("a"), item("b", group="ai_ml")]
    sys_p = "S"
    r1, i1 = jd.score_requests(items, "J1", S5, sys_p)
    r2, i2 = jd.score_requests(items, "J2", S5, sys_p)
    r3, i3 = jd.score_requests(items, "J3", S5, sys_p)
    rv, iv = jd.score_requests(items, "venue", S5, sys_p)
    assert all(CID.match(r["custom_id"]) for r in r1 + r2 + r3 + rv)
    assert "Authors:" in r1[0]["params"]["messages"][0]["content"]
    assert "Authors:" not in r2[0]["params"]["messages"][0]["content"]
    assert len(r3) == 2 * (S5["judge"]["k_max"] - 1)
    # J3's runs repeat J2's exact text and are filed under J2 (runs 1..k-1)
    assert r3[0]["params"]["messages"] == r2[0]["params"]["messages"]
    assert {v[0] for v in i3.values()} == {"J2"} and {v[2] for v in i3.values()} == set(range(1, S5["judge"]["k_max"]))
    assert not set(i2) & set(i3)
    # venue ablation: space and quantum only, venue shown
    assert {i[1] for i in iv.values()} == {"a"} and "Nature Astronomy" in rv[0]["params"]["messages"][0]["content"]
    assert r1[0]["params"]["output_config"]["format"]["type"] == "json_schema"


def test_pairs_within_group_and_target_both_orders():
    items = [item(f"s{i}") for i in range(30)] + [item(f"q{i}", group="quantum") for i in range(5)] \
        + [item(f"i{i}", target="iclr") for i in range(6)]
    pairs = jd.pair_plan(items, 10, seed=1)
    grp = {it["jid"]: (it["group"], it["target"]) for it in items}
    assert all(grp[a] == grp[b] for a, b in pairs)
    deg = {}
    for a, b in pairs:
        deg[a] = deg.get(a, 0) + 1
        deg[b] = deg.get(b, 0) + 1
    assert 6 <= min(deg[f"s{i}"] for i in range(30)) and max(deg.values()) <= 10
    reqs, idx = jd.pair_requests(items, S5, "S", 1)
    assert len(reqs) == 2 * len(pairs)
    comps, a_share = jd.collect_pairs({reqs[0]["custom_id"]: {"better": "A"}, reqs[1]["custom_id"]: {"better": "A"}}, idx)
    assert a_share == 1.0 and comps[0][0] != comps[1][0]          # both orders: each wins once as "A"


def test_collect_scores_and_k_curve():
    index = {"x1": ("J2", "a", 0), "x2": ("J2", "a", 1), "x3": ("J2", "b", 0), "x4": ("J2", "b", 1)}
    res = {"x1": {"score": 9}, "x2": {"score": 7}, "x3": {"score": 2}, "x4": {"score": 4}}
    sc = jd.collect_scores(res, index)
    assert sc["J2"]["a"] == {0: 9.0, 1: 7.0}
    curve = jd.k_curve(sc["J2"], {"a"}, 2, 5, 0)
    assert curve[1] == 1.0 and curve[2] == 1.0


def _rec(key, title="Placeholder", group="space", published="2025-01-14"):
    return {"c": {"title": title, "source": "arxiv", "arxiv_id": key, "doi": None, "openalex_id": None,
                  "abstract": "A placeholder abstract long enough to pass the free filter of forty characters.",
                  "published": published, "venue": "", "categories": ["astro-ph.GA"], "topics": [], "topic_ids": [],
                  "topic_subfields": [], "venue_type": "", "versions": 1, "group": group, "work_type": "preprint",
                  "in_firehose": True, "signals": [{"tier": 1, "source": "quanta", "url": "u", "seen": None, "weight": 1.0}],
                  "is_retracted": False, "withdrawn": False, "publisher": ""},
            "authors": [{"name": "Ada Example", "affiliations": []}]}


def test_triage_baseline_hides_title_and_signals():
    reqs = jd.triage_requests([_rec("2501.1", title="Secret Title")], CFG, hide_title=True)
    msg = reqs[0]["params"]["messages"][0]["content"]
    assert "Secret Title" not in msg and jd.HIDDEN_TITLE in msg
    assert "curation signals" not in msg and "Related papers" not in msg
    shown = jd.triage_requests([_rec("2501.1", title="Secret Title")], CFG, hide_title=False)
    assert "Secret Title" in shown[0]["params"]["messages"][0]["content"]
    assert jd.triage_composite({"idea_clarity": 4, "surprise": 4, "consequence": 2, "substance": 2}, CFG) == 3.0


def test_probe_request_has_no_title_or_author_and_scoring():
    r = jd.probe_requests([_rec("2501.1", title="Secret Title")], S5, "S")[0]
    assert "Secret Title" not in r["params"]["messages"][0]["content"]
    assert "Ada" not in r["params"]["messages"][0]["content"]
    assert jd.recalled({"title": "secret title", "first_author": "unknown"}, "Secret Title", "Ada Example", 0.6)
    assert jd.recalled({"title": "unknown", "first_author": "A. Example"}, "Secret Title", "Ada Example", 0.6)
    assert not jd.recalled({"title": "unknown", "first_author": "unknown"}, "Secret Title", "Ada Example", 0.6)


# ---- spend guard --------------------------------------------------------------------------------
class FakeBatches:
    def __init__(self, out_tokens=150):
        self.created, self.out_tokens = [], out_tokens
        self._reqs = {}

    def create(self, requests):
        bid = f"msgbatch_{len(self.created):06d}"
        self.created.append(bid)
        self._reqs[bid] = requests
        return SimpleNamespace(id=bid)

    def retrieve(self, bid):
        return SimpleNamespace(processing_status="ended")

    def results(self, bid):
        for r in self._reqs[bid]:
            msg = SimpleNamespace(content=[SimpleNamespace(type="text", text='{"score": 7}')],
                                  usage=SimpleNamespace(input_tokens=1000, output_tokens=self.out_tokens),
                                  stop_reason="end_turn")
            yield SimpleNamespace(custom_id=r["custom_id"], result=SimpleNamespace(type="succeeded", message=msg))


@pytest.fixture
def tmp_out(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "OUT", tmp_path / "s5")
    monkeypatch.setattr(cm, "DEV_SPEND_LOG", tmp_path / "dev_spend.jsonl")
    return tmp_path


def _reqs(n):
    return jd.score_requests([item(f"p{i}") for i in range(n)], "J2", S5, "S" * 100)[0]


def test_dry_run_calls_nothing(tmp_out):
    class Boom:
        def __getattr__(self, k):
            raise AssertionError("client used in a dry run")
    out = cm.run_batches("t", _reqs(5), "score", S5, CFG, dry_run=True, client=Boom())
    assert out == {}


def test_batches_run_resume_and_book_spend_once(tmp_out):
    fb = FakeBatches()
    client = SimpleNamespace(messages=SimpleNamespace(batches=fb))
    reqs = _reqs(4)
    out = cm.run_batches("t", reqs, "score", S5, CFG, client=client, poll_s=0)
    assert len(out) == 4 and len(fb.created) == 1
    sp = cm.Spend(S5)
    assert sp.measured == pytest.approx(4 * (1000 * 0.05 + 150 * 0.25) / 1e6, abs=1e-4)
    cm.run_batches("t", reqs, "score", S5, CFG, client=client, poll_s=0)        # re-run: nothing resubmitted
    assert len(fb.created) == 1
    lines = (tmp_out / "dev_spend.jsonl").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["issue"] == 35


def test_hard_stop_refuses_before_submitting(tmp_out):
    fb = FakeBatches()
    client = SimpleNamespace(messages=SimpleNamespace(batches=fb))
    s5 = json.loads(json.dumps(S5))
    s5["budget"]["max_usd"] = 0.0001
    with pytest.raises(cm.BudgetExceeded):
        cm.run_batches("t", _reqs(50), "score", s5, CFG, client=client, poll_s=0)
    assert fb.created == []


def test_hard_stop_counts_measured_and_monthly_cap(tmp_out):
    sp = cm.Spend(S5)
    sp.data["batches"]["old"] = {"usd": 9.4, "what": "x"}
    with pytest.raises(cm.BudgetExceeded, match="hard stop"):
        sp.check(0.2, "x")
    sp.check(0.05, "x")
    store.append_jsonl(tmp_out / "dev_spend.jsonl", [{"date": date.today().isoformat(), "issue": 1, "usd": 29.99}])
    with pytest.raises(cm.BudgetExceeded, match="month"):
        cm.Spend(S5).check(0.05, "x")


def test_note_at_five_dollars(tmp_out, capsys):
    sp = cm.Spend(S5)
    sp.collected("b1", 4.0, "x")
    assert "Post the budget note" not in capsys.readouterr().out
    sp.collected("b2", 1.5, "x")
    assert "Post the budget note" in capsys.readouterr().out
    assert (tmp_out / "s5" / "NOTE_DUE.json").exists()
    sp.collected("b2", 1.5, "x")                                  # booked once
    assert cm.Spend(S5).measured == 5.5


def test_batch_price_falls_back_to_half_list():
    assert cm.batch_price("claude-haiku-5-5", CFG) == {"input": 0.05, "output": 0.25}
    assert cm.batch_price("claude-sonnet-5-5", CFG) == {"input": 1.0, "output": 5.0}


def test_openalex_daily_stop(tmp_out, monkeypatch):
    from frontier_feed.ingest.openalex import OpenAlex
    calls = []

    def fake_get(self, p, **kw):
        calls.append(p)
        self.cost_usd += 0.5
        return {"meta": {"cost_usd": 0.5}, "results": []}
    monkeypatch.setattr(OpenAlex, "_get", fake_get)
    oa = cm.metered_openalex(None, S5, usage_path=tmp_out / "u.json")
    oa._get("/works")
    oa._get("/works")                                             # reaches $1.0 >= $0.8
    with pytest.raises(cm.OpenAlexDailyStop):
        oa._get("/works")
    assert len(calls) == 2


# ---- backtest -------------------------------------------------------------------------------------
def paper(key, cites, group="space", week=0, comm=(), reuse=(), infl=(), total=None, triage=None):
    return {"key": key, "group": group, "week": week, "ev": {"cites": list(cites), "influential": list(infl),
            "commentary": list(comm), "reuse": list(reuse), "accepted": [], "criticism": [], "community": []},
            "total_cites": len(cites) if total is None else total, "undated": 0, "oa_top10": False,
            "o2": bool(comm), "o3": False, "triage": triage}


def test_pick_day_and_cited_gain_baseline():
    p = paper("a", [0, 5, 9, 30])
    assert bt.pick_day(p, {"cited_gain": 2}, 28) == 9            # day-0 citation is the baseline
    assert bt.pick_day(p, {"cited_gain": 3}, 28) is None          # third gain at day 30 > window
    assert bt.pick_day(paper("b", [], comm=[40]), {"cited_gain": 1, "commentary": 1}, 56) == 40


def test_outcomes_post_window_and_circularity_sets():
    ps = [paper(f"p{i}", [100] * i) for i in range(10)]
    ps[0]["o2"] = True
    o = bt.outcomes(ps, 0.1, post_after=50)
    assert o["O1"] == {"p9"} and o["O1_post"] == {"p9"}
    assert o["any"] == {"p9", "p0"} and o["any_no_o2"] == {"p9"}
    early = [paper(f"e{i}", [1] * 9 + ([200] if i == 3 else [])) for i in range(10)]
    assert bt.outcomes(early, 0.1, post_after=10)["O1_post"] == {"e3"}   # only post-window citations count


def test_grid_scales_per_day_and_finds_the_signal():
    ps = [paper(f"g{i}", [3, 6, 9] if i < 10 else [], total=50 if i < 10 else 0) for i in range(100)]
    o = bt.outcomes(ps, 0.1)["O1"]
    cells = bt.grid(ps, S5, scale=7.0, days=7, outcome=o)
    c = next(c for c in cells if c["bar"] == "cited_gain>=1" and c["window"] == 14)
    assert c["picks"] == 10 and c["lift"] == pytest.approx(10.0) and c["per_day"] == pytest.approx(10.0)
    best = bt.evaluate_cell(ps, c, S5, 7.0, 7, o)
    assert best["lift_lo"] is not None
    assert bt.min_per_day("space", CFG, S5) == pytest.approx(2 * 0.075 * 10)


def test_triage_and_random_baselines():
    ps = [paper(f"t{i}", [], total=i, triage=float(i)) for i in range(20)]
    o = bt.outcomes(ps, 0.1)["O1"]
    assert bt.triage_baseline(ps, o, 2) == pytest.approx(10.0)
    lo, hi = bt.random_baseline([p["key"] for p in ps], o, 5, reps=200)
    assert lo <= 1.0 <= hi


def test_backtest_and_report_end_to_end(tmp_out, monkeypatch):
    """Synthetic cohort files -> phase_backtest -> phase_report, through the real file layout."""
    from spikes import s5 as main
    import random
    rnd = random.Random(0)
    out = tmp_out / "s5"
    recs, sigs, junk_rows = [], {"_done": ["s2"]}, []
    for i in range(120):
        g = "space" if i % 2 else "quantum"
        r = _rec(f"2501.{i:05d}", group=g, published="2025-01-14" if i < 60 else "2025-01-21")
        r["c"]["signals"] = []
        r["week"] = 0 if i < 60 else 1
        recs.append(r)
        hot = i % 10 == 0
        n = rnd.randint(30, 60) if hot else rnd.randint(0, 4)
        sigs[f"arxiv:2501.{i:05d}"] = {"s2": {"citationCount": n, "cite_dates": [
            (date(2025, 1, 14) + timedelta(days=5 + 3 * k)).isoformat() for k in range(n)],
            "influential_dates": [], "venues": [], "undated": 0}}
        from frontier_feed import store as fs
        key = fs.candidate_from_dict(r["c"]).key
        junk_rows.append({"id": jd.rid("F", key), "text": json.dumps(
            {"item_type": "frontier", "in_scope": True, "junk_reason": "none", "hype": False}), "usage": {}, "err": None})
    store.append_jsonl(out / "cohorts" / "C1.sample.jsonl", recs)
    store.dump(out / "signals" / "C1.json", sigs)
    store.append_jsonl(out / "batches" / "junk.jsonl", junk_rows)
    store.dump(out / "cohorts" / "meta.json", {"C1": {"population": {"space": 600, "quantum": 600},
                                                       "sampled": {"space": 60, "quantum": 60}}})
    store.dump(out / "commentary.json", [])
    s5 = json.loads(json.dumps(S5))
    s5["analysis"]["bootstrap"] = 50
    a = SimpleNamespace(dry_run=False)
    assert main.phase_backtest(a, s5, CFG)
    t = store.load(out / "tables.json")
    rows = [r for r in t["buildup"]["C1"] if r["signal"] == "cites" and r["group"] == "space" and r["age"] == 14]
    assert rows and rows[0]["lift"] > 3
    assert set(t["chosen"]) == {"space", "quantum"}
    assert main.phase_report(a, s5, CFG)
    md = (out / "report.md").read_text()
    assert "Signal build-up" in md and "Watch-list backtest" in md
    assert "Placeholder" not in md and "2501.000" not in md       # aggregates only
