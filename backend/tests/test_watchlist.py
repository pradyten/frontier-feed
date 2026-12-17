"""Watch list, curated lane and day-0 judge (#55). Synthetic data, no network."""

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from frontier_feed import config, curated, judge_day0, watchlist
from frontier_feed.models import Candidate, Signal
from frontier_feed.storage import MemoryStorage

CFG = config.load()
T0 = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)


def surv(i, group="ai_ml", signals=(), **kw):
    d = {"key": f"arxiv:2612.{i:05d}", "group": group, "title": f"Paper {i}", "arxiv_id": f"2612.{i:05d}",
         "doi": None, "openalex_id": None, "published": "2026-12-05", "venue": "", "venue_type": "",
         "categories": ["cs.LG"], "topic_ids": [], "item_type": "frontier", "hype": False,
         "abstract": "An abstract.", "signals": list(signals)}
    d.update(kw)
    return d


def sig(tier, source, url="https://x/1"):
    return {"tier": tier, "source": source, "url": url, "seen": "2026-12-06", "weight": 1.0}


class FakeRef:
    def __init__(self, oa=None, s2=None, cr=None, hf=None):
        self.data = {"oa": oa or {}, "s2": s2 or {}, "cr": cr or {}, "hf": hf or {}}
        self.asked = Counter()
        self.failed = Counter()

    def _get(self, kind, rows):
        self.asked[kind] += len(rows)
        return {r["key"]: self.data[kind][r["key"]] for r in rows if r["key"] in self.data[kind]}

    def openalex(self, rows):
        return self._get("oa", rows)

    def s2_counts(self, rows):
        return self._get("s2", rows)

    def crossref(self, rows):
        return self._get("cr", rows)

    def hf(self, rows):
        return self._get("hf", rows)


def run_night(s, night, survivors=None, signals=None, ref=None, cfg=CFG):
    pre = f"nights/{night}/"
    if survivors is not None:
        s.put_json("job", pre + "survivors.json", {f"c{i}": d for i, d in enumerate(survivors)})
    if signals is not None:
        s.put_json("job", pre + "signals.json", signals)
    ref = ref or FakeRef()
    st = {}
    assert watchlist.Watchlist(s, cfg, refresher_factory=lambda: ref).start({"night": night}, st, T0) is None
    return st, ref


def shard(s, night):
    return s.get_json("job", f"watchlist/{night}.json")[0] or {}


def test_survivors_join_and_signals_attach_later():
    s = MemoryStorage()
    st, _ = run_night(s, "2026-12-07", [surv(1), surv(2, group="quantum")])
    assert set(shard(s, "2026-12-07")) == {"arxiv:2612.00001", "arxiv:2612.00002"}
    assert st["counts"]["added:ai_ml"] == 1 and st["counts"]["rows"] == 2
    assert st["note"].startswith("2 rows, +2 added")
    # next night: commentary on paper 1, and a signal for a paper not on the list
    st, _ = run_night(s, "2026-12-08", [], {"arxiv:2612.00001": [sig(1, "quanta")],
                                            "arxiv:9999.00001": [sig(1, "quanta")]})
    row = shard(s, "2026-12-07")["arxiv:2612.00001"]
    assert row["signals"][0]["source"] == "quanta"
    assert st["counts"]["signals_attached"] == 1 and st["counts"]["signals_for_unlisted"] == 1
    # the same signal again isn't added twice
    run_night(s, "2026-12-09", [], {"arxiv:2612.00001": [sig(1, "quanta")]})
    assert len(shard(s, "2026-12-07")["arxiv:2612.00001"]["signals"]) == 1


def test_expert_picks_are_fresh_and_made_once():
    s = MemoryStorage()
    st, _ = run_night(s, "2026-12-07", [surv(1, signals=[sig(1, "quanta")]), surv(2, signals=[sig(5, "hn")]),
                                        surv(3, signals=[sig(5, "hn"), sig(5, "hf", "https://hf/1")])])
    picks = s.get_json("job", "nights/2026-12-07/picks.json")[0]
    assert set(picks) == {"arxiv:2612.00001"}            # community never nominates, even HF + HN (§4)
    rows = shard(s, "2026-12-07")
    assert len(rows["arxiv:2612.00003"]["signals"]) == 2 and rows["arxiv:2612.00003"]["picked"] is None
    assert picks["arxiv:2612.00001"]["lane"] == "fresh"
    assert picks["arxiv:2612.00001"]["why_picked"] == {"kind": "expert", "reason": "commentary: quanta"}
    run_night(s, "2026-12-08", [])
    assert s.get_json("job", "nights/2026-12-08/picks.json")[0] == {}


def test_refresh_series_acceptance_influence_reuse_and_cadence():
    s = MemoryStorage()
    k = "arxiv:2612.00001"
    run_night(s, "2026-12-07", [surv(1)], ref=FakeRef(oa={k: {"openalex": "W1", "cited_by": 0, "retracted": False, "accepted": None}}))
    ref = FakeRef(oa={k: {"openalex": "W1", "cited_by": 4, "retracted": False, "accepted": "journal"}},
                  s2={k: {"influential": 2}}, hf={k: {"models": 3, "datasets": 0, "spaces": 1}})
    st, _ = run_night(s, "2026-12-08", [], ref=ref)
    row = shard(s, "2026-12-07")[k]
    assert row["cites"] == [["2026-12-07", 0], ["2026-12-08", 4]] and watchlist.cited_gain(row) == 4
    assert row["accepted"] == {"type": "journal", "night": "2026-12-08"} and row["ids"]["openalex"] == "W1"
    assert row["influential"] == 2
    assert row["reuse"] == {"models": 3, "datasets": 0, "spaces": 1}   # no HF answer on night 1: retried
    assert st["counts"]["with_citations"] == 1 and st["counts"]["accepted_now"] == 1
    run_night(s, "2026-12-09", [], ref=ref)
    assert ref.asked["hf"] == 1                                 # HF is weekly once it has an answer
    # an old row (past young_days) is refreshed every third night only
    row["entered"] = "2026-10-01"
    row["checked"]["openalex"] = "2026-12-08"
    assert not watchlist._due(row, "openalex", date(2026, 12, 9), CFG)
    assert watchlist._due(row, "openalex", date(2026, 12, 11), CFG)


def test_criticism_from_crossref():
    row = {"criticism": None}
    assert watchlist.apply_criticism(row, ["correction"], []) is None and row["criticism"] == "caveat"
    assert watchlist.apply_criticism(row, [], ["has-comment", "has-review"]) is None and row["criticism"] == "contested"
    assert watchlist.apply_criticism(row, ["expression_of_concern"], []) is None and row["criticism"] == "disputed"
    assert watchlist.apply_criticism(row, ["correction"], []) is None and row["criticism"] == "disputed"   # never downgraded
    assert watchlist.apply_criticism(row, ["retraction"], []) == "retracted"


def test_retracted_rows_leave_and_are_recorded():
    s = MemoryStorage()
    k = "doi:10.1/a"
    d = surv(1, doi="10.1/a", arxiv_id=None, key=k, venue_type="journal")
    ref = FakeRef(oa={k: {"openalex": "W1", "cited_by": 0, "retracted": True, "accepted": "journal"}})
    st, _ = run_night(s, "2026-12-07", [d], ref=ref)
    assert shard(s, "2026-12-07") == {} and st["counts"]["retracted:ai_ml"] == 1
    assert s.get_json("job", "watchlist/retracted.json")[0] == [k]


def test_expiry_at_the_window():
    s = MemoryStorage()
    run_night(s, "2026-08-01", [surv(1)])
    st, _ = run_night(s, "2026-08-01", [])        # same night: nothing expires
    assert st["counts"]["rows"] == 1
    later = (date(2026, 8, 1) + timedelta(days=CFG["watchlist"]["default_window_days"] + 1)).isoformat()
    st, _ = run_night(s, later, [])
    assert st["counts"]["expired:ai_ml"] == 1 and st["counts"]["rows"] == 0
    assert s.get_json("job", "watchlist/2026-08-01.json") == (None, None)      # empty shard deleted


def test_proven_off_until_bar_then_on():
    s = MemoryStorage()
    k = "arxiv:2612.00001"
    run_night(s, "2026-12-07", [surv(1)], ref=FakeRef(oa={k: {"openalex": "W1", "cited_by": 0, "retracted": False, "accepted": None}}))
    ref = FakeRef(oa={k: {"openalex": "W1", "cited_by": 30, "retracted": False, "accepted": None}})
    run_night(s, "2026-12-08", [], ref=ref)
    assert s.get_json("job", "nights/2026-12-08/picks.json")[0] == {}             # bar is null: collects only
    cfg = {**CFG, "watchlist": {**CFG["watchlist"], "groups": {"ai_ml": {"bar": {"cited_gain": 10}}}}}
    run_night(s, "2026-12-09", [], ref=ref, cfg=cfg)
    p = s.get_json("job", "nights/2026-12-09/picks.json")[0][k]
    assert p["lane"] == "proven" and p["why_picked"] == {"kind": "proven", "reason": "cited by 30 papers since it appeared"}


def test_hf_cap_and_counts_are_numbers_only():
    s = MemoryStorage()
    cfg = {**CFG, "watchlist": {**CFG["watchlist"], "hf_max_per_night": 2}}
    st, ref = run_night(s, "2026-12-07", [surv(i) for i in range(5)] + [surv(9, group="space")], cfg=cfg)
    assert ref.asked["hf"] == 2
    assert all(isinstance(v, int) for v in st["counts"].values())


# ---- curated lane ---------------------------------------------------------------------------
def test_curated_attach_links_looks_up_and_skips_old(monkeypatch):
    fire = Candidate("A", "arxiv", arxiv_id="2612.00001", published=date(2026, 12, 5), in_firehose=True)
    looked = Candidate("B", "arxiv_lookup", arxiv_id="2612.00002", published=date(2026, 12, 1))
    old = Candidate("C", "openalex", doi="10.1/old", published=date(2001, 1, 1))
    monkeypatch.setattr(curated.arxiv, "lookup", lambda http, ids: [looked])
    monkeypatch.setattr(curated.crossref, "retracted", lambda http, dois: {"10.1/old"})
    oa = NS(by_doi=lambda doi: old, topics_for_arxiv=lambda ids: {"2612.00002": (["T1"], ["1702"])})
    seen = date(2026, 12, 6)
    refs = [(("arxiv", "2612.00001"), Signal(1, "quanta", "u1", seen)),
            (("arxiv", "2612.00001"), Signal(1, "quanta", "u1", seen)),        # duplicate item
            (("arxiv", "2612.00002"), Signal(4, "blog_tao", "u2", seen)),
            (("doi", "10.1/old"), Signal(1, "nature_news_views", "u3", seen))]
    out, st = curated.attach([fire], refs, CFG, http=None, oa=oa)
    assert [len(c.signals) for c in out] == [1, 1, 0]
    assert out[1].topic_ids == ["T1"] and out[2].is_retracted
    assert st["attached"] == 2 and st["linked_old"] == 1 and st["looked_up"] == 2


# ---- day-0 judge ----------------------------------------------------------------------------
def test_judge_is_off_by_default():
    st = {}
    assert judge_day0.Judge(MemoryStorage(), CFG).start({"night": "2026-12-07"}, st, T0) is None
    assert st["counts"] == {"off": 1}


def test_judge_hides_authors_and_picks_above_the_bar():
    s = MemoryStorage()
    survivors = {f"c{i}": surv(i, authors=["Someone"], signals=[sig(5, "hn")] if i == 3 else []) for i in range(4)}
    s.put_json("job", "nights/2026-12-07/survivors.json", survivors)
    cfg = {**CFG, "judge_day0": {**CFG["judge_day0"], "enabled": True, "bar": 9.0, "k": 2, "shortlist": 3, "pairwise_top": 2}}
    short = judge_day0.shortlist(survivors, cfg, "2026-12-07")
    assert short["ai_ml"][0] == "c3" and len(short["ai_ml"]) == 3          # signals first
    created = {}

    def results(bid):
        for r in created["reqs"]:
            c = r["params"]["messages"][0]["content"]
            assert "Someone" not in c
            body = {"better": "A"} if c.startswith("Which") else {"score": 9 if "Paper 3" in c else 4}
            yield NS(custom_id=r["custom_id"], result=NS(type="succeeded", message=NS(
                content=[NS(type="text", text=json.dumps(body))], usage=NS(input_tokens=100, output_tokens=5),
                stop_reason="end_turn")))
    batches = NS(create=lambda requests: created.update(reqs=requests) or NS(id="b1"),
                 retrieve=lambda bid: NS(processing_status="ended"), results=results)
    j = judge_day0.Judge(s, cfg, client_factory=lambda: NS(messages=NS(batches=batches)))
    st = {}
    st["batch"] = j.start({"night": "2026-12-07"}, st, T0)
    assert st["counts"] == {"shortlisted": 3, "requests": 3 * 2 + 2}
    assert j.check({"night": "2026-12-07"}, st, T0)
    picks = s.get_json("job", "nights/2026-12-07/picks.json")[0]
    assert list(picks) == ["arxiv:2612.00003"] and picks["arxiv:2612.00003"]["why_picked"]["kind"] == "day0_judge"


def test_survivor_from_a_real_candidate_joins():
    """night.py's survivor dict (not a hand-built one) must carry what new_row reads."""
    from frontier_feed import night
    c = Candidate("A real one", "openalex", doi="10.1/x", published=date(2026, 12, 5), group="quantum",
                  venue="Some Journal", venue_type="journal")
    c.signals = [Signal(2, "aps_editors", "https://aps/1", date(2026, 12, 6))]
    d = {**night._cand_dict(c), "key": c.key, "item_type": "frontier", "hype": False}
    s = MemoryStorage()
    run_night(s, "2026-12-07", [d])
    row = shard(s, "2026-12-07")[c.key]
    assert row["ids"]["doi"] == "10.1/x" and row["group"] == "quantum" and row["signals"][0]["tier"] == 2


# ---- review fixes: refresher parsing, misses, breaker, HF order, re-runs, shard writes --------
class FakeHttp:
    def __init__(self, fn):
        self.fn, self.calls = fn, 0

    def get(self, url, params=None, expect_json=True):
        self.calls += 1
        return self.fn(url, params)


def row(key, **ids):
    r = watchlist.new_row({"key": key, "group": "ai_ml", "title": "t", "arxiv_id": ids.get("arxiv"),
                           "doi": ids.get("doi"), "openalex_id": ids.get("openalex")}, "2026-12-07")
    return r


def test_refresher_openalex_parses_prefers_id_and_reports_misses():
    asked = []

    def get(path, **kw):
        asked.append(kw["filter"])
        if kw["filter"].startswith("openalex:"):
            return {"results": [{"id": "https://openalex.org/W1", "doi": "https://doi.org/10.9/new", "cited_by_count": 7,
                                 "is_retracted": True, "locations": [{"source": {"type": "repository"}}, {"source": {"type": "journal"}}]}]}
        return {"results": [{"id": "https://openalex.org/W2", "doi": "https://doi.org/10.48550/arxiv.2612.00002",
                             "cited_by_count": 0, "locations": [{"source": None}]}]}
    oa = NS(_get=get, list_calls=0)
    ref = watchlist.Refresher(None, oa, None)
    out = ref.openalex([row("a", arxiv="2612.00001", openalex="W1"), row("b", arxiv="2612.00002"), row("c", doi="10.1/gone")])
    assert asked[0] == "openalex:W1" and asked[1].startswith("doi:")
    assert out["a"] == {"openalex": "W1", "cited_by": 7, "retracted": True, "accepted": "journal"}
    assert out["b"]["accepted"] is None and out["c"] is None          # c: asked, not found


def test_refresher_crossref_and_hf_parsing():
    def cr(url, params):
        return {"message": {"items": [{"DOI": "10.1/A", "updated-by": [{"type": "correction"}],
                                       "relation": {"has-reply": [{}], "has-review": [{}]}}]}}
    ref = watchlist.Refresher(FakeHttp(cr), None, None)
    out = ref.crossref([row("a", doi="10.1/a"), row("b", doi="10.1/b"), row("x", doi="10.48550/arxiv.1")])
    assert out == {"a": {"updates": ["correction"], "relations": ["has-reply", "has-review"]}, "b": None}
    r = {"criticism": None}
    watchlist.apply_criticism(r, out["a"]["updates"], out["a"]["relations"])
    assert r["criticism"] == "contested"

    from frontier_feed.http import HttpError

    def hf(url, params):
        if url.endswith("2612.00001"):
            raise HttpError("HTTP 404: https://huggingface.co/api/papers/2612.00001")
        if url.endswith("2612.04040"):                                # id contains "404"; a timeout
            raise HttpError("ReadTimeout: https://huggingface.co/api/papers/2612.04040")
        return {"numTotalModels": 2, "numTotalSpaces": 1}
    ref = watchlist.Refresher(FakeHttp(hf), None, None)
    out = ref.hf([row("a", arxiv="2612.00001"), row("b", arxiv="2612.04040"), row("c", arxiv="2612.00003")])
    assert out == {"a": {"models": 0, "datasets": 0, "spaces": 0}, "c": {"models": 2, "datasets": 0, "spaces": 1}}


def test_breaker_skips_a_source_that_is_down():
    from frontier_feed.http import HttpError

    def down(url, params):
        raise HttpError("HTTP 503: x")
    http = FakeHttp(down)
    ref = watchlist.Refresher(http, None, None)
    assert ref.hf([row(f"k{i}", arxiv=f"2612.{i:05d}") for i in range(50)]) == {}
    assert http.calls == watchlist.Refresher.BREAK and ref.failed["hf:skipped_after_failures"] == 1

    class S2:
        def batch_blocks(self, ids, fields):
            self.failed_blocks = 0
            for i in range(0, len(ids), 2):
                self.failed_blocks += 1
                yield ids[i:i + 2], {}
    ref = watchlist.Refresher(None, None, S2())
    assert ref.s2_counts([row(f"k{i}", arxiv=f"2612.{i:05d}") for i in range(20)]) == {}
    assert ref.failed["s2:HttpError"] == watchlist.Refresher.BREAK


def test_misses_are_dated_so_rows_are_not_asked_every_night():
    s = MemoryStorage()
    k = "arxiv:2612.00001"
    ref = FakeRef(oa={k: None})
    st, _ = run_night(s, "2026-12-07", [surv(1)], ref=ref)
    assert st["counts"]["missing:openalex"] == 1
    assert shard(s, "2026-12-07")[k]["checked"]["openalex"] == "2026-12-07"


def test_hf_cap_prefers_never_checked_newest_rows():
    s = MemoryStorage()
    cfg = {**CFG, "watchlist": {**CFG["watchlist"], "hf_max_per_night": 2}}
    run_night(s, "2026-12-01", [surv(1), surv(2)], cfg=cfg, ref=FakeRef(hf={f"arxiv:2612.{i:05d}": {"models": 0} for i in (1, 2)}))
    ref = FakeRef(hf={f"arxiv:2612.{i:05d}": {"models": 0} for i in range(1, 6)})
    seen = []
    ref.hf = lambda rows: seen.extend(r["key"] for r in rows) or {}
    run_night(s, "2026-12-08", [surv(3), surv(4)], cfg=cfg, ref=ref)
    assert sorted(seen) == ["arxiv:2612.00003", "arxiv:2612.00004"]   # new rows, not the week-old ones


def test_rerun_after_retraction_does_not_readd_and_only_changed_shards_are_written():
    s = MemoryStorage()
    k = "arxiv:2612.00001"
    ref = FakeRef(oa={k: {"openalex": "W1", "cited_by": 0, "retracted": True, "accepted": None}})
    run_night(s, "2026-12-07", [surv(1), surv(2)], ref=ref)
    st, _ = run_night(s, "2026-12-07", None, ref=FakeRef())             # the stage re-run after a crash
    assert k not in shard(s, "2026-12-07") and st["counts"]["retracted_skipped"] == 1
    # an old shard whose rows don't change tonight isn't rewritten
    writes = []
    orig = s.put_json
    s.put_json = lambda b, key, v, **kw: writes.append(key) or orig(b, key, v, **kw)
    run_night(s, "2026-12-07", None, ref=FakeRef())
    assert not [w for w in writes if w.startswith("watchlist/2026")]


def test_expert_pick_does_not_overwrite_another_stages_pick():
    s = MemoryStorage()
    s.put_json("job", "nights/2026-12-07/picks.json", {"arxiv:2612.00001": {"why_picked": {"kind": "day0_judge"}}})
    run_night(s, "2026-12-07", [surv(1, signals=[sig(1, "quanta")])])
    assert s.get_json("job", "nights/2026-12-07/picks.json")[0]["arxiv:2612.00001"]["why_picked"]["kind"] == "day0_judge"


def test_curated_feed_counts_per_source(monkeypatch):
    items = [NS(source="quanta", refs=[("arxiv", "1")], tier=1, url="u", published=None),
             NS(source="quanta", refs=[], tier=1, url="u2", published=None)]
    def collect(http, specs, d0, d1, stats, **kw):        # the real collect counts per source
        stats["feed_items:quanta"] += len(items)
        return items
    monkeypatch.setattr(curated.feeds, "collect", collect)
    monkeypatch.setattr(curated.feeds, "to_signal", lambda i: Signal(1, i.source, i.url))
    monkeypatch.setattr(curated.community, "hf_daily", lambda *a: [])
    monkeypatch.setattr(curated.community, "hn_stories", lambda *a: [])
    _, st = curated.signals(None, CFG, date(2026, 12, 5), date(2026, 12, 6))
    assert st["feed_items:quanta"] == 2 and st["feed_items_unlinked"] == 1
