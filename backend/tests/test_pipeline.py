"""Unit tests: merge, filters, nomination, prior score, triage parsing. Synthetic data only."""

import json
from datetime import date

import pytest

from frontier_feed import config, filters, merge, prior, triage
from frontier_feed.models import (TIER_BLOG, TIER_COMMENTARY, TIER_COMMUNITY, Candidate, Signal,
                                  norm_arxiv, norm_doi)

CFG = config.load()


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
    bio_only = Candidate("T", "arxiv", categories=["q-bio.NC"])
    assert filters.free_filter_reason(bio_only, CFG) == "out_of_scope_category"
    bio_cross = Candidate("T", "arxiv", categories=["q-bio.NC", "physics.bio-ph"])
    assert filters.free_filter_reason(bio_cross, CFG) is None
    assert filters.interfaces_candidate(bio_cross, CFG)


def test_community_cannot_nominate_alone():
    one = Candidate("T", "hf", signals=[Signal(TIER_COMMUNITY, "hf")])
    assert not filters.nominated(one, CFG)
    assert filters.lane(one, CFG) is None                     # held, not in the harvest
    one.in_firehose = True
    assert filters.lane(one, CFG) == "firehose"
    two = Candidate("T", "x", signals=[Signal(TIER_COMMUNITY, "hf"), Signal(TIER_COMMUNITY, "hn")])
    assert filters.lane(two, CFG) == "curated"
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


def test_prior_caps_signals_and_counts_outlet_once():
    c = Candidate("T", "x", signals=[Signal(TIER_COMMENTARY, "quanta"), Signal(TIER_COMMENTARY, "quanta"),
                                     Signal(TIER_COMMENTARY, "aps_physics"), Signal(TIER_BLOG, "blog_tao")])
    assert prior.signal_bonus(c, CFG) == CFG["signals"]["cap"]
    one = Candidate("T", "x", signals=[Signal(TIER_COMMENTARY, "quanta"), Signal(TIER_COMMENTARY, "quanta")])
    assert prior.signal_bonus(one, CFG) == CFG["signals"]["tier_bonus"][1]
    t = tr()
    assert prior.prior_score(one, t, CFG) == pytest.approx(4 + CFG["signals"]["tier_bonus"][1])
    assert prior.prior_score(one, tr(hype=True), CFG) == pytest.approx(
        4 + CFG["signals"]["tier_bonus"][1] - CFG["triage"]["hype_penalty"])


def test_reject_rules():
    assert prior.rejected(tr(), CFG) is None
    assert prior.rejected(tr(junk=True, junk_reason="salami"), CFG) == "junk:salami"
    assert prior.rejected(tr(in_scope=False), CFG) == "out_of_scope"
    low = tr(idea_clarity=2, surprise=2, consequence=3, substance=3)
    assert prior.rejected(low, CFG) == "below_threshold"


def test_triage_schema_and_parse():
    s = triage.schema(CFG["fields"])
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


def test_arxiv_field_map_longest_prefix():
    assert config.arxiv_field(["math-ph"], CFG) == "Applied maths"
    assert config.arxiv_field(["math.NT"], CFG) == "Pure maths"
    assert config.arxiv_field(["math.NA"], CFG) == "Applied maths"
    assert config.arxiv_field(["hep-th"], CFG) == "High-energy physics"
    assert config.arxiv_field(["cs.DC"], CFG) == "Other"
    assert set(CFG["arxiv_field_map"].values()) <= set(CFG["fields"])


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
