"""Focus-field groups, the junk filter and the night's triage stage (#54). Synthetic data, no network."""

import copy
import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from frontier_feed import config, groups, job, jobstate, junk, night
from frontier_feed.cards import evidence
from frontier_feed.ingest import openalex
from frontier_feed.models import Candidate, Signal
from frontier_feed.storage import MemoryStorage

CFG = config.load()
T0 = datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc)
ABS = "We propose a method and show on three benchmarks that it reduces error by a measured margin."


def ax(*cats, topics=(), subs=(), **kw):
    return Candidate("T", "arxiv", arxiv_id=kw.pop("aid", "2612.00001"), categories=list(cats),
                     topic_ids=list(topics), topic_subfields=list(subs), abstract=ABS, **kw)


# ---- groups ---------------------------------------------------------------------------------
@pytest.mark.parametrize("c, group", [
    (ax("cs.LG"), "ai_ml"),
    (ax("stat.ML", "math.ST"), "ai_ml"),
    (ax("q-bio.BM", "cs.LG"), "pharma_health"),          # bio category together with an AI one
    (ax("q-bio.BM"), None),                               # biology without AI: paused
    (ax("cs.LG", topics=["T1", "T2"], subs=["1702", "2718"]), "pharma_health"),  # AI + health topic
    (ax("eess.IV", "cs.CV"), "ai_ml"),                    # eess.IV is not a health signal
    (ax("cs.RO", "cs.LG"), "robotics"),                   # precedence: robotics over AI and ML
    (ax("quant-ph", "cs.LG"), "quantum"),
    (ax("astro-ph.CO"), "space"),                         # space: astrophysics and cosmology (PR #63)
    (ax("hep-th", "gr-qc"), "space"),                     # hep-th cross-listed into gr-qc
    (ax("hep-th"), None),                                 # hep-th alone: paused
    (ax("physics.space-ph"), None),                       # heliophysics: out since PR #63
    (ax("astro-ph.IM"), None),                            # instrumentation: out since PR #63
    (Candidate("T", "openalex", topic_ids=["T10025"], topic_subfields=["3106"]), "space"),
    (ax("math.NT"), None),
    (ax("cs.DC"), None),
    (ax("cs.DC", topics=["T10653"], subs=["2207"]), "robotics"),   # OpenAlex primary topic
    (Candidate("T", "openalex", topic_ids=["T9"], topic_subfields=["1707"]), "ai_ml"),
    (Candidate("T", "openalex", topic_ids=["T9", "T8"], topic_subfields=["1707", "1702"]), "ai_ml"),
    (Candidate("T", "openalex", topic_ids=["T8", "T9"], topic_subfields=["2718", "1702"]), "pharma_health"),
    (Candidate("T", "openalex", topic_ids=["T8"], topic_subfields=["2718"]), None),   # health, no AI
])
def test_assign(c, group):
    assert groups.assign(c, CFG) == group


def test_config_shares_and_scope_checks():
    act = CFG["fields"]["active"]
    assert set(CFG["fields"]["precedence"]) == set(act)
    assert sum(g["share"] for g in act.values()) == pytest.approx(1.0, abs=0.01)
    assert {g for g in act if groups.scope_check(g, CFG)} == {"pharma_health", "space", "quantum"}
    assert "math" not in CFG["scope"]["arxiv_sets"] and "q-bio" in CFG["scope"]["arxiv_sets"]


def test_journal_filters():
    f = groups.journal_filters(CFG, date(2026, 11, 16), date(2026, 11, 22))
    # no AI-and-ML journal lane (product decision on PR #66): AI and ML is arXiv plus curated only
    assert set(f) == {"robotics", "pharma_health", "pharma_health:ai_primary", "quantum", "preprints",
                      "space:primary_topic.subfield.id", "space:primary_topic.id"}
    assert "primary_topic.subfield.id:3103" in f["space:primary_topic.subfield.id"]
    # the only AI-primary journal query is pharma and health's, and it requires a health topic
    assert [k for k, v in f.items() if "primary_topic.subfield.id:1702" in v] == ["pharma_health:ai_primary"]
    assert "primary_topic.id:T10682|T10020" in f["quantum"]
    assert "primary_location.source.type:journal" in f["pharma_health"]
    assert f["pharma_health"].endswith("topics.subfield.id:1702|1707")     # AND an AI topic
    assert "primary_location.source.id:S3005729997|S4306402567" in f["preprints"]
    assert "type:article" not in f["preprints"]
    assert all("from_publication_date:2026-11-16" in v for v in f.values())


def test_journals_false_skips_only_that_groups_journal_lane():
    assert CFG["fields"]["active"]["ai_ml"]["journals"] is False
    assert all(g.get("journals", True) for n, g in CFG["fields"]["active"].items() if n != "ai_ml")
    cfg = copy.deepcopy(CFG)
    cfg["fields"]["active"]["ai_ml"]["journals"] = True        # the flag, not a missing subfield
    f = groups.journal_filters(cfg, date(2026, 11, 16), date(2026, 11, 22))
    assert "primary_topic.subfield.id:1702|1707" in f["ai_ml"]
    cfg["fields"]["active"]["quantum"]["journals"] = False
    f = groups.journal_filters(cfg, date(2026, 11, 16), date(2026, 11, 22))
    assert "quantum" not in f and "pharma_health" in f and "preprints" in f


def test_ingest_fetches_no_ai_journal_lane_but_keeps_ai_arxiv_and_other_lanes(monkeypatch):
    """The night asks OpenAlex for no AI-and-ML journal articles; AI arXiv papers and the pharma
    and health, quantum and space lanes still come in and reach the junk filter. An AI journal
    paper that arrives through the curated lane still gets the AI-and-ML group."""
    from frontier_feed import curated
    from frontier_feed.ingest import arxiv as arxiv_mod

    def jr(doi, topic, sub):
        return Candidate("T", "openalex", doi=doi, topic_ids=[topic, "T9"],
                         topic_subfields=[sub, "1702"], abstract=ABS, venue_type="journal")

    class FakeOA:
        cost_usd = 0.0

        def __init__(self):
            self.filters = []

        def topics_for_arxiv(self, ids):
            return {}

        def works(self, f):
            self.filters.append(f)
            if "primary_topic.subfield.id:1702|1707" in f and "topics.subfield.id" not in f:
                return [jr("10.1/ai", "T1", "1702")]                 # would be an AI journal article
            if "source.type:journal" in f and "subfield.id:2718" in f:
                return [jr("10.1/health", "T2", "2718")]
            if "T10682" in f:
                return [jr("10.1/quantum", "T10682", "3107")]
            if "subfield.id:3103" in f:
                return [jr("10.1/space", "T3", "3103")]
            return []

    curated_paper = jr("10.1/curated-ai", "T4", "1707")
    curated_paper.signals = [Signal(1, "nature_news_views", "https://n/1")]
    monkeypatch.setattr(arxiv_mod, "harvest", lambda *a, **k: iter([ax("cs.LG", aid="2612.00009")]))
    monkeypatch.setattr(curated, "signals", lambda *a, **k: ([], Counter()))
    monkeypatch.setattr(curated, "attach", lambda m, refs, *a: (m + [curated_paper], Counter()))
    oa = FakeOA()
    cands, stats = night.ingest(CFG, date(2026, 12, 8), http=object(), oa=oa)
    assert not any("primary_topic.subfield.id:1702|1707" in f and "source.type:journal" in f
                   and "topics.subfield.id" not in f for f in oa.filters)
    assert "openalex:ai_ml" not in stats
    out, st, _ = night.screen(cands, CFG, seen={})
    got = {(c.doi or c.arxiv_id): c.group for c in out}
    assert got == {"2612.00009": "ai_ml", "10.1/health": "pharma_health", "10.1/quantum": "quantum",
                   "10.1/space": "space", "10.1/curated-ai": "ai_ml"}


# ---- OpenAlex topics and evidence -----------------------------------------------------------
def _topic(t, sub):
    return {"id": f"https://openalex.org/{t}", "subfield": {"id": f"https://openalex.org/subfields/{sub}"}}


def test_topics_primary_first_and_deduped():
    w = {"primary_topic": _topic("T2", "1707"), "topics": [_topic("T1", "2718"), _topic("T2", "1707")]}
    assert openalex._topics(w) == (["T2", "T1"], ["1707", "2718"])
    c = openalex.work_to_candidate({**w, "id": "https://openalex.org/W1", "title": "T",
                                    "primary_location": {"source": {"type": "repository"}}}, True)
    assert c.topic_ids == ["T2", "T1"] and c.venue_type == "repository"


def test_topics_for_arxiv_by_doi():
    class Http:
        cache_hits = Counter()

        def get(self, url, params, expect_json):
            assert params["filter"].startswith("doi:10.48550/arxiv.2612.00001|")
            return {"results": [{"doi": "https://doi.org/10.48550/arxiv.2612.00001",
                                 "primary_topic": _topic("T5", "1702"), "topics": []}]}
    oa = openalex.OpenAlex(Http(), api_key="x")
    assert oa.topics_for_arxiv(["2612.00001", "2612.00002"]) == {"2612.00001": (["T5"], ["1702"])}


def test_preprint_servers_are_preprints():
    assert evidence.evidence_level({"doi": "10.1101/2026.11.01.123", "venue_type": "repository"}) == "preprint"
    assert evidence.evidence_level({"doi": "10.1038/s1", "venue_type": "journal"}) == "peer-reviewed"


# ---- junk filter ----------------------------------------------------------------------------
def test_verdicts():
    keep = junk.Verdict("frontier", True, "none", True)
    assert keep.keep and keep.drop_reason is None                      # hype alone doesn't drop
    assert junk.Verdict("frontier", True, "salami", False).drop_reason == "junk:salami"
    assert junk.Verdict("frontier", False, "none", False).drop_reason == "out_of_scope"
    assert junk.Verdict("other", True, "none", False).drop_reason == "not_research"
    with pytest.raises(ValueError):
        junk.Verdict.from_json(json.dumps({"item_type": "x", "in_scope": True, "junk_reason": "none", "hype": False}))
    s = junk.schema()
    assert set(s["required"]) == set(s["properties"]) and s["additionalProperties"] is False


def test_user_message_carries_group_and_scope_check_only():
    c = ax("q-bio.BM", "cs.LG")
    c.group = "pharma_health"
    m = junk.user_message(c, CFG)
    assert "Group: AI in pharma and health" in m and "Scope check: AI or machine learning" in m
    c2 = ax("cs.RO")
    c2.group = "robotics"
    assert "Scope check: (none for this group)" in junk.user_message(c2, CFG)
    assert "Related papers" not in m and "Author" not in m
    r = junk.build_requests({"c1": c}, CFG)[0]
    assert r["params"]["system"].startswith("You screen new research papers")
    assert r["params"]["output_config"]["format"]["schema"] == junk.schema()


def test_free_drop_without_abstract():
    assert junk.free_drop_reason(Candidate("T", "x", abstract=""), CFG) == "no_abstract"
    assert junk.free_drop_reason(ax("cs.LG"), CFG) is None


def test_screen_drops_paused_seen_and_abstractless():
    cs = [ax("cs.LG", aid="1"), ax("math.NT", aid="2"), ax("cs.LG", aid="3"),
          Candidate("T", "arxiv", arxiv_id="4", categories=["cs.LG"]), ax("cs.LG", aid="5", is_retracted=True)]
    cs[2].signals = [Signal(1, "quanta", "https://q/1")]
    out, st, updates = night.screen(cs, CFG, seen={"arxiv:3": "2026-12-01"})
    assert list(updates) == ["arxiv:3"] and updates["arxiv:3"][0]["source"] == "quanta"
    assert [c.arxiv_id for c in out] == ["1"] and out[0].group == "ai_ml"
    assert st == Counter({"to_junk_filter:ai_ml": 1, "dropped:paused_field": 1, "dropped:seen": 1,
                          "dropped:no_abstract": 1, "dropped:retracted": 1})


# ---- the night's triage stage ---------------------------------------------------------------
class FakeBatches:
    def __init__(self, verdict=None):
        self.created, self.status = [], {}
        self.verdict = verdict or (lambda req: {"item_type": "frontier", "in_scope": True,
                                                "junk_reason": "none", "hype": False})

    def create(self, requests):
        bid = f"msgbatch_{len(self.created)}"
        self.created.append(NS(id=bid, requests=requests, created_at=datetime.now(timezone.utc),
                               request_counts=NS(processing=len(requests), succeeded=0, errored=0,
                                                 canceled=0, expired=0)))
        self.status[bid] = "in_progress"
        return NS(id=bid)

    def retrieve(self, bid):
        return NS(processing_status=self.status[bid])

    def list(self, limit):
        return NS(data=list(reversed(self.created))[:limit])

    def results(self, bid):
        b = next(x for x in self.created if x.id == bid)
        for r in b.requests:
            msg = NS(content=[NS(type="text", text=json.dumps(self.verdict(r)))],
                     usage=NS(input_tokens=500, output_tokens=40), stop_reason="end_turn")
            yield NS(custom_id=r["custom_id"], result=NS(type="succeeded", message=msg))


def stage_with(fake, cands, clock=None):
    client = NS(messages=NS(batches=fake))
    return night.Triage(MemoryStorage(), CFG, client_factory=lambda: client,
                        ingest_fn=lambda cfg, d, **kw: (list(cands), Counter({"arxiv_new": len(cands)})),
                        clock=clock)


def nightfile():
    return {"night": "2026-12-07"}


def test_triage_submits_once_and_collects_survivors():
    fake = FakeBatches(verdict=lambda r: {"item_type": "frontier", "in_scope": "Group: AI in pharma" not in
                                          r["params"]["messages"][0]["content"],
                                          "junk_reason": "none", "hype": False})
    t = stage_with(fake, [ax("cs.LG", aid="1"), ax("q-bio.BM", "cs.LG", aid="2"), ax("math.NT", aid="3")])
    n, st = nightfile(), {}
    bid = t.start(n, st, T0)
    assert bid == "msgbatch_0" and len(fake.created[0].requests) == 2
    assert st["counts"]["dropped:paused_field"] == 1
    claim, _ = t.s.get_json("job", "nights/2026-12-07/triage-claim.json")
    assert claim["batch"] == bid and claim["n"] == 2
    assert t.s.get_json("job", "seen.json") == (None, None)       # seen only once judged
    # a second start (e.g. a run that lost its save) adopts the batch instead of sending another
    assert t.start(n, {}, T0 + timedelta(minutes=5)) == bid and len(fake.created) == 1
    st["batch"] = bid
    assert t.check(n, st, T0) is False
    fake.status[bid] = "ended"
    assert t.check(n, st, T0) is True
    surv, _ = t.s.get_json("job", "nights/2026-12-07/survivors.json")
    assert [v["group"] for v in surv.values()] == ["ai_ml"]       # the pharma paper failed its scope
    assert st["counts"]["kept:ai_ml"] == 1 and st["counts"]["dropped:out_of_scope"] == 1
    assert st["counts"]["usd"] > 0
    seen, _ = t.s.get_json("job", "seen.json")
    assert set(seen) == {"arxiv:1", "arxiv:2"}


def test_claim_without_batch_waits_then_is_taken_over():
    fake = FakeBatches()
    clock = {"t": T0 + timedelta(minutes=5)}
    t = stage_with(fake, [ax("cs.LG", aid="1")], clock=lambda: clock["t"])
    t.s.put_json("job", "nights/2026-12-07/triage-claim.json",
                 {"claimed_at": jobstate.iso(T0), "n": 1, "batch": None})
    assert t.start(nightfile(), {}, T0) == jobstate.WAIT        # may still be sending
    assert fake.created == []
    clock["t"] = T0 + timedelta(minutes=30)
    bid = t.start(nightfile(), {}, T0)                          # stale and no batch: send again
    assert bid == "msgbatch_0" and len(fake.created) == 1


def test_claim_without_batch_adopts_a_matching_batch():
    fake = FakeBatches()
    fake.create([{"custom_id": "x", "params": {}}])                # sent, but the id was never saved
    t = stage_with(fake, [ax("cs.LG", aid="1")])
    t.s.put_json("job", "nights/2026-12-07/triage-claim.json",
                 {"claimed_at": jobstate.iso(datetime.now(timezone.utc) - timedelta(seconds=5)),
                  "n": 1, "batch": None})
    assert t.start(nightfile(), {}, T0) == "msgbatch_0" and len(fake.created) == 1


def test_nothing_new_finishes_without_a_batch():
    fake = FakeBatches()
    t = stage_with(fake, [ax("math.NT", aid="1")])
    st = {}
    assert t.start(nightfile(), st, T0) is None and fake.created == []


def test_wait_keeps_the_stage_pending():
    class Waits:
        name, final = "triage", False

        def start(self, night, stage, now):
            return jobstate.WAIT

        def check(self, night, stage, now):
            raise AssertionError

    n = jobstate.new_night("2026-12-07", [Waits()], T0, 10, False)
    assert jobstate.advance(n, [Waits()], T0) == ["triage: waiting"]
    assert n["stages"][0]["status"] == "pending" and not n["closed"]


def test_real_night_stages():
    assert [s.name for s in job.stages(MemoryStorage(), CFG, dry_run=False)] == ["triage", "judge", "watchlist", "cards", "publish"]


def test_losing_the_claim_race_waits():
    fake = FakeBatches()
    t = stage_with(fake, [ax("cs.LG", aid="1")])
    real_put = t.s.put_json

    def racing_put(role, key, obj, **kw):
        if key.endswith("triage-claim.json") and kw.get("if_none_match"):
            real_put(role, key, {"claimed_at": jobstate.iso(T0), "n": 1, "batch": "other"})  # the other run
        return real_put(role, key, obj, **kw)
    t.s.put_json = racing_put
    assert t.start(nightfile(), {}, T0) == jobstate.WAIT and fake.created == []
    assert t.s.get_json("job", "nights/2026-12-07/candidates.json") == (None, None)


def test_errored_results_are_not_seen_and_retry():
    fake = FakeBatches()
    t = stage_with(fake, [ax("cs.LG", aid="1"), ax("cs.LG", aid="2")])
    st = {"batch": t.start(nightfile(), {}, T0)}
    fake.status[st["batch"]] = "ended"
    real = fake.results

    def half_errored(bid):
        for i, r in enumerate(real(bid)):
            yield r if i == 0 else NS(custom_id=r.custom_id, result=NS(type="expired"))
    fake.results = half_errored
    assert t.check(nightfile(), st, T0)
    seen, _ = t.s.get_json("job", "seen.json")
    assert len(seen) == 1 and sum(v for k, v in st["counts"].items() if k.startswith("errored")) == 1


def test_adopted_batch_still_marks_seen():
    fake = FakeBatches()
    t = stage_with(fake, [ax("cs.LG", aid="1")])
    bid = t.start(nightfile(), {}, T0)
    t2 = night.Triage(t.s, CFG, client_factory=t.client_factory, ingest_fn=t.ingest_fn)   # another run
    assert t2.start(nightfile(), {}, T0) == bid
    fake.status[bid] = "ended"
    assert t2.check(nightfile(), {"batch": bid}, T0)
    assert set(t.s.get_json("job", "seen.json")[0]) == {"arxiv:1"}


def test_missing_candidates_file_raises():
    fake = FakeBatches()
    t = stage_with(fake, [ax("cs.LG", aid="1")])
    bid = t.start(nightfile(), {}, T0)
    t.s.delete("job", "nights/2026-12-07/candidates.json")
    fake.status[bid] = "ended"
    with pytest.raises(RuntimeError):
        t.check(nightfile(), {"batch": bid}, T0)


def test_journal_ref_beats_repository():
    assert evidence.evidence_level({"journal_ref": "Phys. Rev. X 1, 2", "venue_type": "repository"}) == "peer-reviewed"


def test_arxiv_harvest_stamp_window():
    from frontier_feed.ingest import arxiv
    calls = []

    class Http:
        def get(self, url, params):
            calls.append(params)
            return ('<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
                    '<error code="noRecordsMatch"/></OAI-PMH>')
    list(arxiv.harvest(Http(), ["cs"], date(2026, 11, 26), date(2026, 12, 6), until=date(2026, 12, 6),
                       stamp_from=date(2026, 12, 4)))
    assert calls[0]["from"] == "2026-12-04" and calls[0]["until"] == "2026-12-06"


# ---- pharma and health: AI-primary journal articles with a health topic (DECISIONS 2026-12-16) ---
HEALTH = "2718|2741|3002|3003|3004|2204"


def test_health_angle_filter_is_ai_primary_with_a_health_topic_and_disjoint_from_the_main_one():
    f = groups.journal_filters(CFG, date(2026, 11, 16), date(2026, 11, 22))
    x = f["pharma_health:ai_primary"]
    assert x == ("from_publication_date:2026-11-16,to_publication_date:2026-11-22,type:article,"
                 "primary_location.source.type:journal,primary_topic.subfield.id:1702|1707,"
                 f"topics.subfield.id:{HEALTH}")
    # the main lane asks for a health primary topic with an AI topic: the reverse, so no overlap
    assert f"primary_topic.subfield.id:{HEALTH}" in f["pharma_health"]
    ph = CFG["fields"]["active"]["pharma_health"]
    also = ph["journal_also"]["ai_primary"]
    assert not set(also["primary_subfields"]) & set(ph["any_topic_subfields"])
    # values come from config: the AI group's subfields and the health subfields
    assert also["primary_subfields"] == CFG["fields"]["active"]["ai_ml"]["primary_subfields"]
    assert also["topic_subfields"] == ph["any_topic_subfields"]


def test_journal_also_follows_the_groups_journals_flag_and_leaves_other_lanes_alone():
    cfg = copy.deepcopy(CFG)
    del cfg["fields"]["active"]["pharma_health"]["journal_also"]
    without = groups.journal_filters(cfg, date(2026, 11, 16), date(2026, 11, 22))
    with_ = groups.journal_filters(CFG, date(2026, 11, 16), date(2026, 11, 22))
    assert {k: v for k, v in with_.items() if k != "pharma_health:ai_primary"} == without
    cfg = copy.deepcopy(CFG)
    cfg["fields"]["active"]["pharma_health"]["journals"] = False
    f = groups.journal_filters(cfg, date(2026, 11, 16), date(2026, 11, 22))
    assert not any(k.startswith("pharma_health") for k in f) and "preprints" in f


def test_ingest_brings_back_ai_primary_journal_papers_with_a_health_topic(monkeypatch):
    """The night sends the health-angle query; an AI-primary journal article with a secondary
    health topic comes back and lands in pharma and health; AI-primary journal articles without a
    health topic are still not fetched; the other lanes' queries are unchanged."""
    from frontier_feed import curated
    from frontier_feed.ingest import arxiv as arxiv_mod

    class FakeOA:
        cost_usd = 0.0

        def __init__(self):
            self.filters = []

        def topics_for_arxiv(self, ids):
            return {}

        def works(self, f):
            self.filters.append(f)
            if "primary_topic.subfield.id:1702|1707" in f and f"topics.subfield.id:{HEALTH}" in f:
                return [Candidate("T", "openalex", doi="10.1/ai-health", topic_ids=["T1", "T2"],
                                  topic_subfields=["1702", "2718"], abstract=ABS, venue_type="journal")]
            return []

    monkeypatch.setattr(arxiv_mod, "harvest", lambda *a, **k: iter([]))
    monkeypatch.setattr(curated, "signals", lambda *a, **k: ([], Counter()))
    monkeypatch.setattr(curated, "attach", lambda m, refs, *a: (m, Counter()))
    oa = FakeOA()
    cands, stats = night.ingest(CFG, date(2026, 12, 8), http=object(), oa=oa)
    assert stats["openalex:pharma_health:ai_primary"] == 1 and "openalex:ai_ml" not in stats
    # no AI journal query without a health topic (the AI-and-ML lane stays off)
    assert not any("primary_topic.subfield.id:1702|1707" in f and HEALTH not in f for f in oa.filters)
    y = date(2026, 12, 7)
    back = CFG["junk_filter"]["journal_lookback_days"]
    expected = groups.journal_filters(CFG, y - timedelta(days=back - 1), y)
    assert oa.filters == list(expected.values())
    out, _, _ = night.screen(cands, CFG, seen={})
    assert [(c.doi, c.group) for c in out] == [("10.1/ai-health", "pharma_health")]
