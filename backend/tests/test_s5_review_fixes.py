"""S5 (#35) review fixes on PR #77: interrupted submissions never pay twice, the hard stop with
calibration and worst case, the Sonnet gate and cap, and mutant-killing checks on the spend guard;
plus the triage-baseline rate, C1 venue hiding, source-mix matching, per-type AUC, the post-window
column and the OpenAlex server usage."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from frontier_feed import store
from spikes import s5 as main
from spikes import s5_backtest as bt
from spikes import s5_common as cm
from spikes import s5_judge as jd

S5 = cm.load_s5()
CFG = cm.load_pipeline()


def item(jid, group="space", kind="journal", positive=False, target="curated"):
    return {"jid": jid, "group": group, "target": target, "positive": positive, "title": "Placeholder",
            "abstract": "Placeholder abstract.", "authors": [], "source_kind": kind,
            "categories": ["astro-ph.GA"], "venue": "Nature Astronomy"}


def reqs(n, prefix="p", model=None):
    return jd.score_requests([item(f"{prefix}{i}") for i in range(n)], "J2", S5, "S" * 100, model)[0]


class Batches:
    """Fake Message Batches API. fail_create: 'after' = the batch is created server-side but the
    call never returns (an interrupt); 'before' = it dies before reaching the API."""

    def __init__(self, out_tokens=150, err=False):
        self.created, self.store, self.out_tokens, self.err = [], {}, out_tokens, err
        self.fail_create = None
        self.ended = True

    def create(self, requests):
        if self.fail_create == "before":
            raise KeyboardInterrupt
        bid = f"msgbatch_{len(self.created):06d}"
        self.created.append(bid)
        self.store[bid] = SimpleNamespace(id=bid, reqs=requests, created_at=datetime.now(timezone.utc),
                                          request_counts=SimpleNamespace(processing=len(requests), succeeded=0,
                                                                         errored=0, canceled=0, expired=0))
        if self.fail_create == "after":
            raise KeyboardInterrupt
        return SimpleNamespace(id=bid)

    def list(self, limit=100):
        return [SimpleNamespace(id=b.id, created_at=b.created_at, request_counts=b.request_counts,
                                processing_status="ended" if self.ended else "in_progress")
                for b in sorted(self.store.values(), key=lambda b: b.created_at, reverse=True)]

    def retrieve(self, bid):
        return SimpleNamespace(processing_status="ended")

    def results(self, bid):
        for r in self.store[bid].reqs:
            if self.err:
                yield SimpleNamespace(custom_id=r["custom_id"], result=SimpleNamespace(type="errored"))
                continue
            msg = SimpleNamespace(content=[SimpleNamespace(type="text", text='{"score": 7}')],
                                  usage=SimpleNamespace(input_tokens=1000, output_tokens=self.out_tokens),
                                  stop_reason="end_turn")
            yield SimpleNamespace(custom_id=r["custom_id"], result=SimpleNamespace(type="succeeded", message=msg))


def client(b):
    return SimpleNamespace(messages=SimpleNamespace(batches=b))


@pytest.fixture
def tmp_out(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "OUT", tmp_path / "s5")
    monkeypatch.setattr(cm, "DEV_SPEND_LOG", tmp_path / "dev_spend.jsonl")
    return tmp_path


def run(b, rs, s5=S5, name="t"):
    return cm.run_batches(name, rs, "score", s5, CFG, client=client(b), poll_s=0)


# ---- interrupted submissions ---------------------------------------------------------------------
def test_interrupt_after_create_is_recovered_not_resubmitted(tmp_out):
    b = Batches()
    rs = reqs(5)
    b.fail_create = "after"
    with pytest.raises(KeyboardInterrupt):
        run(b, rs)
    assert cm.Spend(S5).pending > 0                         # the unknown submission counts
    b.fail_create = None
    out = run(b, rs)
    assert len(out) == 5 and b.created == ["msgbatch_000000"]  # re-attached, never paid twice
    sp = cm.Spend(S5)
    assert sp.pending == 0 and list(sp.data["batches"]) == ["msgbatch_000000"]


def test_interrupt_before_create_resubmits_once(tmp_out):
    b = Batches()
    rs = reqs(3)
    b.fail_create = "before"
    with pytest.raises(KeyboardInterrupt):
        run(b, rs)
    b.fail_create = None
    assert len(run(b, rs)) == 3 and len(b.created) == 1
    assert cm.Spend(S5).pending == 0


def test_ambiguous_submission_refuses_and_keeps_counting(tmp_out):
    b = Batches()
    rs = reqs(4)
    b.fail_create = "after"
    with pytest.raises(KeyboardInterrupt):
        run(b, rs)
    other = reqs(4, prefix="q")                              # a second batch, same size, same minute
    b.fail_create = None
    b.store["msgbatch_x"] = SimpleNamespace(id="msgbatch_x", reqs=other, created_at=datetime.now(timezone.utc),
                                            request_counts=b.store["msgbatch_000000"].request_counts)
    b.ended = False                                          # can't check results yet
    with pytest.raises(cm.BatchUnresolved, match="Console"):
        run(b, rs)
    assert cm.Spend(S5).pending > 0 and len(b.created) == 1
    b.ended = True                                           # once ended, the first custom_id settles it
    assert len(run(b, rs)) == 4 and len(b.created) == 1


def test_reconcile_ignores_old_and_other_sized_batches():
    at = datetime.now(timezone.utc)
    rc = lambda n: SimpleNamespace(processing=n, succeeded=0, errored=0, canceled=0, expired=0)  # noqa: E731
    lst = [SimpleNamespace(id="new_other_size", created_at=at + timedelta(seconds=5), request_counts=rc(9)),
           SimpleNamespace(id="old", created_at=at - timedelta(hours=2), request_counts=rc(4))]
    c = client(SimpleNamespace(list=lambda limit: lst))
    assert cm.reconcile(c, {"at": at.isoformat(), "n": 4, "first_id": "x"}) is None


# ---- the stop ------------------------------------------------------------------------------------
def test_batch_size_cap_splits_batches(tmp_out):
    s5 = json.loads(json.dumps(S5))
    s5["budget"]["max_batch_requests"] = 2
    b = Batches()
    run(b, reqs(5), s5)
    assert len(b.created) == 3
    assert S5["budget"]["max_batch_requests"] <= 3000


def test_calibration_raises_estimates_after_the_first_batch(tmp_out):
    rs = reqs(10)
    base = cm.estimate_requests(rs, "score", S5, CFG)
    cal = {"score": {"usd": 0.05, "n": 10}}                 # measured $0.005 per request
    assert cm.estimate_requests(rs, "score", S5, CFG, cal) == pytest.approx(10 * 0.005 * S5["budget"]["calibration_margin"])
    assert cm.estimate_requests(rs, "score", S5, CFG, {"score": {"usd": 1e-9, "n": 10}}) == pytest.approx(base)
    b = Batches(out_tokens=20000)                            # costs far more than the heuristic
    s5 = json.loads(json.dumps(S5))
    s5["budget"]["max_batch_requests"] = 5
    s5["budget"]["max_usd"] = 0.045                          # room for the first batch only
    with pytest.raises(cm.BudgetExceeded):
        run(b, rs, s5)
    assert len(b.created) == 1 and cm.Spend(S5).data["per_request"]["score"]["n"] == 5


def test_worst_case_checked_near_the_cap(tmp_out):
    sp = cm.Spend(S5)
    sp.data["batches"]["old"] = {"usd": 8.0, "what": "x"}
    sp.check(0.1, "x", worst=0.5)                            # worst case fits
    with pytest.raises(cm.BudgetExceeded, match="worst case"):
        sp.check(0.1, "x", worst=2.0)
    sp.data["batches"]["old"]["usd"] = 1.0                   # far from the cap: estimate decides
    sp.check(0.1, "x", worst=2.0)
    assert cm.worst_case(reqs(1), S5, CFG) > cm.estimate_requests(reqs(1), "score", S5, CFG)


def test_pending_counts_in_the_stop(tmp_out):
    sp = cm.Spend(S5)
    sp.submitted("running", 9.4)
    with pytest.raises(cm.BudgetExceeded):
        sp.check(0.2, "x")


def test_reattach_collects_running_batch_without_create(tmp_out):
    b = Batches()
    rs = reqs(3)
    b.store["msgbatch_r"] = SimpleNamespace(id="msgbatch_r", reqs=rs, created_at=datetime.now(timezone.utc),
                                            request_counts=None)
    store.dump(tmp_out / "s5" / "batches" / "t.state.json", {"running": ["msgbatch_r"], "attempts": {}})
    assert len(run(b, rs)) == 3 and b.created == []


def test_each_request_submitted_at_most_twice(tmp_out):
    b = Batches(err=True)
    rs = reqs(2)
    run(b, rs)
    assert len(b.created) == 2                               # first try + one retry
    run(b, rs)
    assert len(b.created) == 2


def test_dev_log_booked_once(tmp_out):
    sp = cm.Spend(S5)
    sp.collected("b1", 0.5, "x")
    sp.collected("b1", 0.5, "x")
    cm.Spend(S5).collected("b1", 0.5, "x")
    assert len((tmp_out / "dev_spend.jsonl").read_text().splitlines()) == 1


def test_max_usd_only_lowers_the_cap(tmp_out, monkeypatch):
    seen = []
    monkeypatch.setattr(main, "phase_estimate", lambda a, s5, cfg: seen.append(s5["budget"]["max_usd"]) or True)
    main.main(["--phase", "estimate", "--max-usd", "50"])
    main.main(["--phase", "estimate", "--max-usd", "4"])
    assert seen == [S5["budget"]["max_usd"], 4.0]


# ---- Sonnet ----------------------------------------------------------------------------------------
def test_sonnet_requests_turn_thinking_down_haiku_unchanged():
    r_s = reqs(1, model="claude-sonnet-5-5")[0]["params"]
    r_h = reqs(1)[0]["params"]
    assert r_s["thinking"] == {"type": "between_tools"} and "thinking" not in r_h


def _tables(lo, hi, measurable=True):
    return {"judge": {"setups": {"space|curated|J2": {"auc_lo": lo, "auc_hi": hi, "measurable": measurable},
                                 "space|curated:journal|J2": {"auc_lo": 0.8, "auc_hi": 0.9, "measurable": True}}}}


def test_sonnet_gate():
    assert main.sonnet_allowed(_tables(0.4, 0.6))
    assert not main.sonnet_allowed(_tables(0.55, 0.7))
    assert not main.sonnet_allowed(None)


def test_sonnet_refused_without_gate_and_capped_with_it(tmp_out, monkeypatch):
    out = tmp_out / "s5"
    store.append_jsonl(out / "judge_set.jsonl", [item("a", positive=True), item("b")])
    store.append_jsonl(out / "cohorts" / "pool.sample.jsonl", [{}])
    caps = []
    monkeypatch.setattr(cm, "run_batches", lambda name, r, kind, s5, cfg, dry_run=False: caps.append(s5["budget"]["max_usd"]))
    a = SimpleNamespace(dry_run=False, model="claude-sonnet-5-5", setup="J2", force_sonnet=False)
    store.dump(out / "tables.json", _tables(0.6, 0.8))
    assert main.phase_judge(a, S5, CFG) is False and caps == []
    store.dump(out / "tables.json", _tables(0.4, 0.6))
    cm.Spend(S5).collected("haiku", 2.0, "x")
    assert main.phase_judge(a, S5, CFG)
    assert caps == [pytest.approx(2.0 + S5["judge"]["sonnet_max_usd"])]
    caps.clear()
    store.dump(out / "tables.json", _tables(0.6, 0.8))
    assert main.phase_judge(SimpleNamespace(**{**vars(a), "force_sonnet": True}), S5, CFG) and len(caps) == 1


# ---- method fixes ----------------------------------------------------------------------------------
def test_triage_baseline_uses_the_bars_pick_rate():
    ps = [{"key": f"k{i}", "triage": float(i) if i < 10 else None, "ev": {}} for i in range(100)]
    outcome = {"k9"}
    # bar picked 10 of 100 papers (10%): triage picks 10% of the 10 it scored = 1 paper, the top one
    assert bt.triage_baseline(ps, outcome, 10) == pytest.approx(10.0)


def test_c1_triage_hides_venue():
    r = {"c": {"title": "Secret", "source": "openalex", "abstract": "A placeholder abstract long enough.",
               "venue": "Prestige Journal", "doi": "10.1/x", "signals": []}}
    hidden = jd.triage_requests([r], CFG, hide_title=True)[0]["params"]["messages"][0]["content"]
    shown = jd.triage_requests([r], CFG, hide_title=False)[0]["params"]["messages"][0]["content"]
    assert "Prestige Journal" not in hidden and "Prestige Journal" in shown


def test_negatives_match_positive_source_mix():
    pos = [item("p1", kind="journal", positive=True), item("p2", kind="journal", positive=True),
           item("p3", kind="arxiv", positive=True), item("p4", kind="arxiv", positive=True)]
    negs = [item(f"a{i}", kind="arxiv") for i in range(50)] + [item(f"j{i}", kind="journal") for i in range(5)]
    got = main.select_negatives(negs, pos, 20, "s", True)
    kinds = [x["source_kind"] for x in got]
    assert len(got) == 20 and kinds.count("journal") == 5            # all the pool has, rest filled
    got2 = main.select_negatives(negs, pos, 8, "s", True)
    assert [x["source_kind"] for x in got2].count("journal") == 4     # half, as in the positives
    assert len(main.select_negatives(negs, pos, 8, "s", False)) == 8


def test_judge_tables_report_auc_per_source_type(tmp_out):
    out = tmp_out / "s5"
    its = [item(f"j{i}", kind="journal", positive=i < 3) for i in range(8)] + \
          [item(f"a{i}", kind="arxiv", positive=i < 3) for i in range(8)]
    store.append_jsonl(out / "judge_set.jsonl", its)
    index, rows = {}, []
    for k, it in enumerate(its):
        cid = f"c{k}"
        index[cid] = ["J2", it["jid"], 0]
        score = 9 if it["source_kind"] == "journal" else 2       # the judge only reacts to the source
        rows.append({"id": cid, "text": json.dumps({"score": score}), "usage": {}, "err": None})
    store.dump(out / "judge_index.json", index)
    store.append_jsonl(out / "batches" / "judge_J2.jsonl", rows)
    s5 = json.loads(json.dumps(S5))
    s5["analysis"]["bootstrap"] = 30
    t = main.judge_tables(s5, CFG)
    assert t["setups"]["space|curated:journal|J2"]["auc"] == 0.5
    assert t["setups"]["space|curated:arxiv|J2"]["auc"] == 0.5
    assert t["source_mix"]["space|curated"]["positives"] == {"journal": 3, "arxiv": 3}


def _p(key, cites, total=None):
    return {"key": key, "group": "space", "week": 0, "ev": {"cites": cites, "influential": [], "commentary": [],
            "reuse": [], "accepted": [], "criticism": [], "community": []},
            "total_cites": len(cites) if total is None else total, "o2": False, "o3": False}


def test_grid_cells_carry_post_window_lift_and_any_no_accepted():
    ps = [_p(f"k{i}", [2, 4] + ([300] * 20 if i < 5 else [])) for i in range(50)]
    o = bt.outcomes(ps, 0.1)["O1"]
    cells = bt.grid(ps, S5, 1.0, 7, o)
    c = next(c for c in cells if c["bar"] == "cited_gain>=1" and c["window"] == 14)
    assert c["lift_post"] is not None and "lift_post" in bt.evaluate_cell(ps, c, S5, 1.0, 7, o)
    assert "any_no_accepted" in bt.ANY_VARIANTS
    sc = bt.signal_scores(ps, "any_no_accepted", 10)
    assert set(sc) == {p["key"] for p in ps}


def test_openalex_usage_seeded_from_server(tmp_out, monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", "k")
    h = SimpleNamespace(get=lambda url, **kw: {"rate_limit": {"daily_used_usd": 0.9}})
    oa = cm.metered_openalex(h, S5, usage_path=tmp_out / "u.json")
    with pytest.raises(cm.OpenAlexDailyStop):
        oa._get("/works")


def test_sonnet_j2_fits_its_cap_even_in_the_worst_case():
    sys_p = (cm.ROOT / S5["judge"]["prompt"]).read_text()
    its = [dict(item(f"x{i}", kind="arxiv"), title="t" * 90, abstract="a" * 1400) for i in range(1900)]
    r, _ = jd.score_requests(its, "J2", S5, sys_p, "claude-sonnet-5-5")
    assert r[0]["params"]["max_tokens"] == 128
    assert cm.estimate_requests(r, "score", S5, CFG) <= cm.worst_case(r, S5, CFG) < S5["judge"]["sonnet_max_usd"]


# ---- second review ----------------------------------------------------------------------------------
def test_create_goes_through_the_no_retry_resource(tmp_out):
    retrying, no_retry = Batches(), Batches()
    c = SimpleNamespace(messages=SimpleNamespace(batches=retrying), no_retry_batches=no_retry)
    no_retry.store = retrying.store                          # same server, two views
    no_retry.created = retrying.created
    cm.run_batches("t", reqs(2), "score", S5, CFG, client=c, poll_s=0)
    assert retrying.created == no_retry.created and len(no_retry.created) == 1
    assert cm.Spend(S5).pending == 0


def test_anthropic_client_disables_sdk_retries_for_create(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    c = cm.anthropic_client()
    assert c.no_retry_batches._client.max_retries == 0
    assert not hasattr(c.messages, "create")                 # still batch-only


def test_reconcile_tolerates_a_fast_laptop_clock():
    now = datetime.now(timezone.utc)
    rc = SimpleNamespace(processing=4, succeeded=0, errored=0, canceled=0, expired=0)
    lst = [SimpleNamespace(id="real", created_at=now, request_counts=rc)]
    c = client(SimpleNamespace(list=lambda limit: lst))
    marker = {"at": (now + timedelta(minutes=5)).isoformat(), "n": 4, "first_id": "x"}   # clock 5 min fast
    assert cm.reconcile(c, marker, 900, 600) == "real"
    assert cm.reconcile(c, marker, 900, 60) is None                                      # old 60 s bound missed it


def test_reconcile_skips_known_batches_and_resolves_several_by_first_id():
    now = datetime.now(timezone.utc)
    rc = SimpleNamespace(processing=0, succeeded=2, errored=0, canceled=0, expired=0)
    mine = SimpleNamespace(id="mine", created_at=now, request_counts=rc, processing_status="ended")
    other = SimpleNamespace(id="other", created_at=now - timedelta(seconds=30), request_counts=rc, processing_status="ended")
    prev = SimpleNamespace(id="prev", created_at=now - timedelta(seconds=60), request_counts=rc, processing_status="ended")
    res = {"mine": ["a1", "a2"], "other": ["b1", "b2"], "prev": ["c1", "c2"]}
    api = SimpleNamespace(list=lambda limit: [mine, other, prev],
                          results=lambda bid: [SimpleNamespace(custom_id=i) for i in res[bid]])
    marker = {"at": now.isoformat(), "n": 2, "first_id": "a1"}
    assert cm.reconcile(client(api), marker, 900, 600, known={"prev"}) == "mine"
    other.processing_status = mine.processing_status = "in_progress"
    with pytest.raises(cm.BatchUnresolved):
        cm.reconcile(client(api), marker, 900, 600, known={"prev"})
    assert cm.reconcile(client(api), dict(marker, n=3), 900, 600) is None


def test_orphan_submitting_estimates_are_cleared(tmp_out):
    sp = cm.Spend(S5)
    sp.submitted("submitting:gone", 3.0)                     # its state entry was removed by hand
    sp.submitted("submitting:live", 1.0)
    sp.submitted("msgbatch_running", 0.5)
    store.dump(tmp_out / "s5" / "batches" / "x.state.json",
               {"running": [], "attempts": {}, "submitting": [{"marker": "submitting:live"}]})
    sp.clear_orphans(cm.active_markers())
    assert set(cm.Spend(S5).data["pending"]) == {"submitting:live", "msgbatch_running"}


def test_sonnet_needs_an_explicit_setup(tmp_out, monkeypatch):
    out = tmp_out / "s5"
    store.append_jsonl(out / "judge_set.jsonl", [item("a", positive=True), item("b")])
    store.append_jsonl(out / "cohorts" / "pool.sample.jsonl", [{}])
    store.dump(out / "tables.json", _tables(0.4, 0.6))
    calls = []
    monkeypatch.setattr(cm, "run_batches", lambda *x, **k: calls.append(x[0]))
    a = SimpleNamespace(dry_run=False, model="claude-sonnet-5-5", setup=None, force_sonnet=False)
    assert main.phase_judge(a, S5, CFG) is False and calls == []
    assert main.phase_judge(SimpleNamespace(**{**vars(a), "setup": "J2"}), S5, CFG) and calls == ["judge_J2_claude_sonnet_5_5"]


def test_dry_run_never_replaces_real_tables_or_report(tmp_out):
    out = tmp_out / "s5"
    store.dump(out / "tables.json", {"real": True})
    (out / "report.md").write_text("REAL")
    a = SimpleNamespace(dry_run=True)
    assert main.phase_backtest(a, S5, CFG) and main.phase_report(a, S5, CFG)
    assert store.load(out / "tables.json") == {"real": True} and (out / "report.md").read_text() == "REAL"
    assert (out / "tables.dryrun.json").exists() and (out / "report.dryrun.md").exists()


def test_openalex_usage_keyed_by_utc_date(tmp_out, monkeypatch):
    from frontier_feed.ingest.openalex import OpenAlex

    def fake_get(self, p, **kw):
        self.cost_usd += 0.1
        return {}
    monkeypatch.setattr(OpenAlex, "_get", fake_get)
    oa = cm.metered_openalex(None, S5, usage_path=tmp_out / "u.json")
    oa._get("/works")
    assert list(store.load(tmp_out / "u.json")) == [datetime.now(timezone.utc).date().isoformat()]
