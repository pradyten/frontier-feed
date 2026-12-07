"""Unit tests: merge, filters, nomination, prior score, triage parsing. Synthetic data only."""

import json
from datetime import date

import pytest

from frontier_feed import config, filters, merge, prior, triage
from frontier_feed.models import (TIER_BLOG, TIER_COMMENTARY, TIER_COMMUNITY, Candidate, Signal,
                                  norm_arxiv, norm_doi)

CFG = config.load()


def _s4():
    """The S4 spike module (it keeps the pre-#54 field list for re-runs)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("s4", config.ROOT / "backend" / "spikes" / "s4_selection.py")
    s4 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(s4)
    return s4


def tr(**kw):
    base = dict(field="Quantum", subfield="error correction", item_type="frontier", idea_clarity=4,
                surprise=4, consequence=4, substance=4, hype=False, junk=False, junk_reason="none",
                in_scope=True, summary="A synthetic summary.")
    base.update(kw)
    return triage.TriageResult(**base)


def test_norm_ids():
    assert norm_arxiv("https://arxiv.org/abs/2611.01234v3") == "2611.01234"
    assert norm_arxiv("arXiv:math/0211159v1") == "math/0211159"
    assert norm_doi("https://doi.org/10.1103/PhysRevLett.1.2") == "10.1103/physrevlett.1.2"


def test_merge_transitive_and_signals_kept():
    a = Candidate("T", "arxiv", arxiv_id="2611.00001", abstract="abs", in_firehose=True,
                  categories=["quant-ph"])
    b = Candidate("T", "quanta", arxiv_id="2611.00001v2", doi="10.1/X",
                  signals=[Signal(TIER_COMMENTARY, "quanta")])
    c = Candidate("T", "openalex", doi="10.1/x", openalex_id="W1")
    d = Candidate("Other", "arxiv", arxiv_id="2611.00002", in_firehose=True)
    out = merge.merge([a, b, c, d])
    assert len(out) == 2
    m = next(x for x in out if x.arxiv_id == "2611.00001")
    assert m.doi == "10.1/X" and m.openalex_id == "W1" and m.abstract == "abs"
    assert m.in_firehose and [s.source for s in m.signals] == ["quanta"]
    assert m.categories == ["quant-ph"]


def test_free_filters():
    ok = Candidate("T", "arxiv", categories=["cs.LG"])
    assert filters.free_filter_reason(ok, CFG) is None
    assert filters.free_filter_reason(Candidate("T", "x", is_retracted=True), CFG) == "retracted"
    assert filters.free_filter_reason(Candidate("T", "x", withdrawn=True), CFG) == "withdrawn"
    # since #54 the live config has no out-of-scope primaries (groups.py decides scope); S4's had
    legacy = _s4().legacy_config(CFG)
    bio_only = Candidate("T", "arxiv", categories=["q-bio.NC"])
    assert filters.free_filter_reason(bio_only, CFG) is None
    assert filters.free_filter_reason(bio_only, legacy) == "out_of_scope_category"
    bio_cross = Candidate("T", "arxiv", categories=["q-bio.NC", "physics.bio-ph"])
    assert filters.free_filter_reason(bio_cross, legacy) is None
    assert filters.interfaces_candidate(bio_cross, legacy)


def test_community_cannot_nominate_alone():
    one = Candidate("T", "hf", signals=[Signal(TIER_COMMUNITY, "hf")])
    assert not filters.nominated(one, CFG)
    assert filters.lane(one, CFG) is None                     # held, not in the harvest
    one.in_firehose = True
    assert filters.lane(one, CFG) == "firehose"
    two = Candidate("T", "x", signals=[Signal(TIER_COMMUNITY, "hf"), Signal(TIER_COMMUNITY, "hn")])
    assert not filters.nominated(two, CFG)                    # two community sources: still community
    assert filters.lane(two, CFG) is None
    same_twice = Candidate("T", "x", signals=[Signal(TIER_COMMUNITY, "hn"), Signal(TIER_COMMUNITY, "hn")])
    assert not filters.nominated(same_twice, CFG)
    blog = Candidate("T", "x", signals=[Signal(TIER_BLOG, "blog_tao")])
    assert filters.lane(blog, CFG) == "curated"


def test_signal_fresh():
    recent = Candidate("T", "x", published=date(2026, 10, 1))
    old = Candidate("T", "x", published=date(1976, 1, 1))
    undated = Candidate("T", "x")
    seen = date(2026, 11, 20)
    assert filters.signal_fresh(recent, seen, CFG)
    assert not filters.signal_fresh(old, seen, CFG)
    assert filters.signal_fresh(undated, seen, CFG)


def test_signals_for_one_paper_count_as_one():
    """Requirements §4: outlets covering one announcement count as one signal: the bonus is the
    strongest tier's, never a sum over outlets."""
    many = Candidate("T", "x", signals=[Signal(TIER_COMMENTARY, "quanta"), Signal(TIER_COMMENTARY, "aps_physics"),
                                        Signal(TIER_COMMENTARY, "nature_news_views"), Signal(TIER_BLOG, "blog_tao")])
    one = Candidate("T", "x", signals=[Signal(TIER_COMMENTARY, "quanta")])
    assert prior.signal_bonus(many, CFG) == prior.signal_bonus(one, CFG) == CFG["signals"]["tier_bonus"][1]
    blog = Candidate("T", "x", signals=[Signal(TIER_BLOG, "blog_tao")])
    assert prior.signal_bonus(blog, CFG) == CFG["signals"]["tier_bonus"][4]
    assert prior.signal_bonus(Candidate("T", "x"), CFG) == 0.0
    assert prior.prior_score(one, tr(), CFG) == pytest.approx(4 + CFG["signals"]["tier_bonus"][1])
    assert prior.prior_score(one, tr(hype=True), CFG) == pytest.approx(
        4 + CFG["signals"]["tier_bonus"][1] - CFG["triage"]["hype_penalty"])


def test_reject_rules():
    assert prior.rejected(tr(), CFG) is None
    assert prior.rejected(tr(junk=True, junk_reason="salami"), CFG) == "junk:salami"
    assert prior.rejected(tr(in_scope=False), CFG) == "out_of_scope"
    low = tr(idea_clarity=2, surprise=2, consequence=3, substance=3)
    assert prior.rejected(low, CFG) == "below_threshold"


def test_triage_schema_and_parse():
    s = triage.schema(_s4().legacy_config(CFG)["fields"])
    assert set(s["required"]) == set(s["properties"]) and s["additionalProperties"] is False
    good = {k: v for k, v in tr().__dict__.items() if k != "usage"}
    assert triage.TriageResult.from_json(json.dumps(good)).surprise == 4
    with pytest.raises(ValueError):
        triage.TriageResult.from_json(json.dumps({**good, "surprise": 7}))


def test_user_message_shape():
    c = Candidate("A title", "arxiv", abstract="One.  Two.", categories=["hep-th", "gr-qc"],
                  signals=[Signal(TIER_COMMENTARY, "quanta")])
    msg = triage.user_message(c, [{"title": "Rel", "abstract": "First sentence. Second."}], 5)
    assert "Title: A title" in msg and "arXiv hep-th, gr-qc" in msg and "commentary" in msg
    assert "- Rel: First sentence." in msg and "Second" not in msg
    empty = triage.user_message(Candidate("X", "openalex"), [], 5)
    assert "Abstract: (missing)" in empty and "(none found)" in empty


def test_build_requests_uses_config():
    reqs = triage.build_requests({"c1": (Candidate("X", "arxiv"), [])}, CFG)
    p = reqs[0]["params"]
    assert reqs[0]["custom_id"] == "c1"
    assert p["model"] == CFG["triage"]["model"]
    assert p["output_config"]["format"]["type"] == "json_schema"
    assert p["output_config"]["effort"] == CFG["triage"]["effort"]


def test_s4_spike_keeps_its_legacy_fields():
    """#54 replaced the field list; the S4 spike re-runs with its frozen copy."""
    s4 = _s4()
    cfg = s4.legacy_config(CFG)
    assert s4.arxiv_field(["math-ph"], cfg) == "Applied maths"
    assert s4.arxiv_field(["math.NT"], cfg) == "Pure maths"
    assert s4.arxiv_field(["cs.DC"], cfg) == "Other"
    assert set(cfg["arxiv_field_map"].values()) <= set(cfg["fields"])
    assert "math" in cfg["scope"]["arxiv_sets"]


def test_cost():
    assert triage.cost({"input_tokens": 1_000_000, "output_tokens": 1_000_000},
                       "claude-haiku-5-5", CFG) == pytest.approx(0.30)


def test_user_message_without_related():
    c = Candidate("A title", "arxiv", abstract="One.")
    msg = triage.user_message(c, [{"title": "Rel"}], 5, include_related=False)
    assert "Related papers" not in msg and "Abstract: One." in msg


def test_jsonl_roundtrip_skips_cut_line(tmp_path):
    from frontier_feed import store
    p = tmp_path / "x.jsonl"
    store.append_jsonl(p, [{"a": 1}, {"a": 2}])
    with p.open("a", encoding="utf-8") as f:
        f.write('{"a": 3')                     # a line cut short by a stop
    assert [r["a"] for r in store.iter_jsonl(p)] == [1, 2]


def test_custom_ids_fit_batch_limit_and_dont_collide():
    import re, sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spikes"))
    import s4_selection as s4
    long1 = Candidate("T", "x", doi="10.1000/" + "a" * 80 + "1")
    long2 = Candidate("T", "x", doi="10.1000/" + "a" * 80 + "2")
    short = Candidate("T", "x", arxiv_id="2611.00001")
    ids = [s4.cid_for(c) for c in (long1, long2, short)]
    assert len(set(ids)) == 3
    for i in ids:
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", i + s4.NOREF)


def test_compare_variants_and_rate_table(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spikes"))
    import s4_selection as s4
    monkeypatch.setattr(s4, "OUT", tmp_path)
    a, b = Candidate("A", "x", arxiv_id="2611.1"), Candidate("B", "x", arxiv_id="2611.2")
    row = lambda c, t: {"c": c, "t": t, "reject": prior.rejected(t, CFG)}   # noqa: E731
    main = [row(a, tr()), row(b, tr())]
    noref = [row(a, tr(idea_clarity=2, surprise=2, consequence=2, substance=2)), row(b, tr(hype=True))]
    res = s4.compare_variants(main, noref, CFG)
    assert res["pairs"] == 2 and res["pick_changed"] == 1 and res["pick_only_with_refs"] == 1
    assert res["hype_changed"] == 1 and res["any_score_beyond_1"] == 1
    rt = s4.rate_table(main + noref, lambda r: r["c"].title)
    assert rt["A"] == {"n": 2, "qualified": 1, "rate": 0.5}
