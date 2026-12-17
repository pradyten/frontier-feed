"""Claims vs evidence and stated limitations (#38): quotes located in code, verdict thresholds from
config, sentences added to the limits slide, their span check, the decision and the bundle. All
model answers are scripted; nothing calls the API."""

import copy
import json
from collections import Counter
from types import SimpleNamespace as NS

import pytest

from frontier_feed import bundle, bundle_example, config, night
from frontier_feed.cards import checks, claims, extract, parse

CFG = config.load()
PAPER = ("ABSTRACT\nOur robot policy works on any robot arm and in any home.\n\n[RESULTS]\n"
         "We tested the policy on two arms in one laboratory kitchen. Success was 81% on   seen objects "
         "and 40% on new ones.\n\n[CONCLUSION / DISCUSSION]\nThe policy fails when objects are "
         "transparent. Lighting changes were not studied.")
LIMITS = "Limitations\nAll tests ran in a single building, so other homes may differ."


def cfg(**over):
    c = copy.deepcopy(CFG)
    c["claims"].update(over)
    return c


def answer(gap=2, status="scored", claim_quote="Our robot policy works on any robot arm and in any home.",
           evidence=("We tested the policy on two arms in one laboratory kitchen.",),
           note="The paper says the policy works on any arm, but it was tested on two arms in one lab.",
           lims=None):
    return {"claims": [{"claim": "Works anywhere", "claim_quote": claim_quote, "status": status, "gap": gap,
                        "missing_evidence": "Tests on other arms and homes.", "evidence_quotes": list(evidence)}],
            "limitations": lims if lims is not None else [
                {"sentence": "It fails on see-through objects.", "quotes": ["The policy fails when objects are transparent."],
                 "on_card": False},
                {"sentence": "Lighting changes weren't studied.", "quotes": ["Lighting changes were not studied."],
                 "on_card": True},
                {"sentence": "All tests were in one building.", "quotes": ["All tests ran in a single building"],
                 "on_card": False}],
            "note": note}


def card_parsed():
    """A checked card (span check and uncited rule done) with a two-sentence result slide."""
    parsed = {"text": "", "missing": [], "fields": {}, "explains": [], "sentences": [
        {"field": "HEADLINE", "text": "A robot that tidies kitchens.", "citations": [], "verdict": "supported"},
        {"field": "RESULT", "text": "It succeeded 81% of the time on seen objects.", "citations": [], "verdict": "supported"},
        {"field": "RESULT", "text": "New objects were harder.", "citations": [], "verdict": "partial"},
        {"field": "RESULT", "text": "A deleted one.", "citations": [], "verdict": "deleted", "deleted": True},
    ]}
    return parsed


def assess(ans, c=None, limits=LIMITS, stats=None):
    return claims.assess(ans, PAPER, limits, 2, "A robot paper", c or CFG, stats if stats is not None else Counter())


# ---- locating quotes ---------------------------------------------------------------------------
def test_locate_is_verbatim_up_to_whitespace_and_typography():
    text = "He said \u201cit works\u201d \u2014 twice.\nSuccess was 81%  on\tseen objects."
    n, a, b = claims.locate("Success was 81% on seen objects.", [text])
    assert n == 0 and text[a:b] == "Success was 81%  on\tseen objects."
    n, a, b = claims.locate('said "it works" - twice', [text])
    assert text[a:b] == "said \u201cit works\u201d \u2014 twice"
    assert claims.locate("Success was 82% on seen objects.", [text]) is None      # a changed number
    assert claims.locate("works", [text]) is None                                   # too short to mean anything
    assert claims.locate("other homes may differ", ["no", LIMITS])[0] == 1


def test_citations_point_into_the_card_documents():
    st = Counter()
    loc = claims.Located(PAPER, LIMITS, 3, "T", st)
    c = loc.cite("on two arms in one laboratory kitchen")
    assert c["document_index"] == 0 and PAPER[c["start_char_index"]:c["end_char_index"]] == c["cited_text"]
    d = loc.cite("so other homes may differ")
    assert d["document_index"] == 3 and loc.uses_limits_doc                     # the extra limitations doc
    assert loc.cite("a sentence that the paper never wrote") is None
    assert st == Counter(claims_quote_found=2, claims_quote_missing=1)


# ---- verdicts ------------------------------------------------------------------------------------
@pytest.mark.parametrize("gap,verdict", [(0, "supported"), (1, "supported"), (2, "overstated"),
                                         (3, "clearly_overstated")])
def test_verdict_follows_the_thresholds(gap, verdict):
    assert assess(answer(gap=gap))["verdict"] == verdict


def test_thresholds_are_config():
    assert assess(answer(gap=1), cfg(overstated_at=1))["verdict"] == "overstated"
    assert assess(answer(gap=2), cfg(drop_at=2))["verdict"] == "clearly_overstated"


def test_unclear_when_no_claim_can_be_scored():
    assert assess(answer(status="unclear"))["verdict"] == "unclear"
    st = Counter()
    r = assess(answer(gap=3, claim_quote="A claim the paper does not make anywhere."), stats=st)
    assert r["verdict"] == "unclear" and st["claims_claim_unlocated"] == 1      # unverifiable claims don't count


def test_note_carries_the_claim_and_the_evidence_as_citations():
    r = assess(answer(gap=2))
    texts = [c["cited_text"] for c in r["note"]["citations"]]
    assert texts == ["Our robot policy works on any robot arm and in any home.",
                     "We tested the policy on two arms in one laboratory kitchen."]


@pytest.mark.parametrize("kw,reason", [
    ({"evidence": ("Evidence the paper never reports.",)}, "no evidence quote found in the paper"),
    ({"note": ""}, "no note written"),
    ({"note": " ".join(["word"] * 31)}, "note over its word cap")])
def test_unusable_note(kw, reason):
    r = assess(answer(gap=2, **kw))
    assert r["verdict"] == "overstated" and r["note"] is None and r["reason"] == reason


def test_supported_papers_get_no_note():
    assert assess(answer(gap=1))["note"] is None


def test_limitations_need_located_quotes():
    st = Counter()
    r = assess(answer(gap=0, lims=[{"sentence": "Made up.", "quotes": ["not in the paper at all, anywhere"],
                                    "on_card": False}]), stats=st)
    assert r["limitations"] == [] and st["claims_limitation_unlocated"] == 1


# ---- the limits slide ------------------------------------------------------------------------------
def test_apply_adds_note_first_then_missing_limitations_within_budget():
    p, st = card_parsed(), Counter()
    r = assess(answer(gap=2))
    claims.apply(p, r, CFG, st)
    added = [s for s in p["sentences"] if s["field"] == claims.FIELD]
    # note (18 words) + the first limitation not on the card (6 words); the third fits the budget
    # (40) but max_limitations is 2: one on the card doesn't count, so both missing ones fit
    assert [s["role"] for s in added] == ["claims_note", "limitation", "limitation"]
    assert sum(len(s["text"].split()) for s in added) <= CFG["claims"]["limits_block_words"]
    assert all(s["citations"] for s in added)


def test_apply_respects_max_limitations_and_the_word_budget():
    p = card_parsed()
    claims.apply(p, assess(answer(gap=0)), cfg(max_limitations=1), Counter())
    assert [s["role"] for s in p["sentences"] if s["field"] == claims.FIELD] == ["limitation"]
    p, st = card_parsed(), Counter()
    claims.apply(p, assess(answer(gap=2)), cfg(limits_block_words=20), st)
    assert [s["role"] for s in p["sentences"] if s["field"] == claims.FIELD] == ["claims_note"]
    assert st["claims_limitation_no_room"] == 2


def test_apply_refuses_to_run_before_the_checks():
    p = card_parsed()
    del p["sentences"][1]["verdict"]
    with pytest.raises(ValueError):
        claims.apply(p, assess(answer()), CFG, Counter())


def scripted_span(verdicts):
    def ask(system, body, schema):
        assert system == checks.SPAN_SYSTEM
        idx = [int(line.split()[1]) for line in body.splitlines() if line.startswith("ITEM ")]
        return {"items": [{"index": i, "reason": "scripted", "verdict": verdicts.get(i, "supported")}
                          for i in idx if i in verdicts or verdicts.get("all")]}
    return ask


def checked_card(gap=2, span=None, c=None):
    c = c or CFG
    p, st = card_parsed(), Counter()
    r = assess(answer(gap=gap), c, stats=st)
    claims.apply(p, r, c, st)
    kinds, urls = claims.extend_docs(["paper", "metadata"], ["https://example.org/p", "https://example.org/p"],
                                     r, "https://example.org/p")
    claims.span_check_added(scripted_span(span if span is not None else {"all": True}), p, kinds, st)
    return p, r, claims.decide(p, r, c, st), st, kinds, urls


def test_overstated_with_a_checked_note_is_downgraded():
    p, r, d, st, kinds, _ = checked_card(gap=2)
    assert kinds == ["paper", "metadata", "paper"]                 # a limitation cites the limitations doc
    assert d["action"] == "downgrade" and d["downgrade"] and d["note"].startswith("The paper says")
    assert d["penalty"] == CFG["claims"]["downgrade_penalty"]
    assert d["limitations_stated"] == 3 and d["limitations_on_card"] == 1 and d["limitations_added"] == 2
    assert d["limitations_shown"] == 3


def test_added_sentences_that_fail_the_span_check_are_deleted():
    p, r, d, st, *_ = checked_card(gap=0, span={4: "not_supported", 5: "partial"})
    assert p["sentences"][4]["deleted"] and not p["sentences"][5].get("deleted")
    assert p["sentences"][5]["verdict"] == "partial" and d["limitations_added"] == 1
    assert st["claims_span_failed"] == 1 and d["action"] == "keep"


def test_unchecked_added_sentences_never_ship():
    p, *_ = checked_card(gap=0, span={})                           # the checker answered nothing, twice
    assert all(s.get("deleted") for s in p["sentences"] if s["field"] == claims.FIELD)


def test_note_failure_drops_by_default_or_downgrades_by_config():
    *_, d, _, _, _ = checked_card(gap=2, span={4: "not_supported", "all": True})
    assert d["action"] == "drop" and d["note"] is None
    *_, d, _, _, _ = checked_card(gap=2, span={4: "not_supported", "all": True}, c=cfg(on_note_failure="downgrade"))
    assert d["action"] == "downgrade" and d["note"] is None


def test_clearly_overstated_is_dropped_and_unclear_kept():
    assert checked_card(gap=3)[2]["action"] == "drop"
    r = claims.unclear("no results found")
    assert claims.decide(card_parsed(), r, CFG, Counter())["action"] == "keep"


def test_the_writers_result_text_is_never_trimmed_for_the_limits_block():
    """Owner's decision on #38: limits get their own block; the result keeps its full cap."""
    p, *_ = checked_card(gap=2)
    before = [s["text"] for s in card_parsed()["sentences"] if s["field"] == "RESULT" and not s.get("deleted")]
    assert parse.slide_text(p, "RESULT") == " ".join(before)          # untouched, and the block isn't in it
    assert not hasattr(claims, "result_caps")                         # no cap borrowed from the result
    # the trim sees only the writer's text, against the full result cap
    assert checks.overflows(p, CFG["cards"]["word_caps"], CFG["cards"]["cap_tolerance"]) == []


# ---- the bundle ------------------------------------------------------------------------------------------
def test_bundle_carries_the_note_the_limitations_and_the_downgrade():
    b = bundle_example.example_bundle()
    assert bundle.check_bundle(b, CFG["cards"]["word_caps"], CFG["cards"]["cap_tolerance"]) == []
    card = b["cards"][1]
    result = card["slides"][3]
    assert [s.get("role") for s in result["sentences"]] == [None, None]          # the writer's text
    assert [s["role"] for s in result["limits"]] == ["claims_note", "limitation"]  # its own block
    assert card["claims_note"] == result["limits"][0]["text"]
    assert card["claims"] == {"verdict": "overstated", "downgrade": True, "limitations_stated": 2,
                              "limitations_shown": 2}
    assert card["prior_score"] == pytest.approx(4.1 - CFG["claims"]["downgrade_penalty"])
    assert "limits" not in b["cards"][0]["slides"][3]                             # nothing to add: no block


def _words(n):
    return " ".join(["word"] * (n - 1) + ["end."])


def test_limits_block_has_its_own_cap_and_does_not_count_against_the_result():
    caps, tol = CFG["cards"]["word_caps"], CFG["cards"]["cap_tolerance"]
    full_result = checks._limit(caps["result"], tol)
    b = bundle_example.example_bundle()
    res = b["cards"][1]["slides"][3]
    res["sentences"][0]["text"] = _words(full_result - len(res["sentences"][1]["text"].split()))
    block = CFG["claims"]["limits_block_words"]
    res["limits"][0]["text"] = _words(block - len(res["limits"][1]["text"].split()))
    assert bundle.check_bundle(b, caps, tol) == []           # a full result slide AND a full limits block
    res["limits"][0]["text"] += " over"
    assert any("limits block has" in e for e in bundle.check_bundle(b, caps, tol))
    assert bundle.check_bundle(b, caps, tol, limits_cap=block + 1) == []


def test_limits_block_only_on_the_result_slide():
    b = bundle_example.example_bundle()
    b["cards"][1]["slides"][1]["limits"] = b["cards"][1]["slides"][3]["limits"]
    assert any("only allowed on the result slide" in e for e in
               bundle.check_bundle(b, CFG["cards"]["word_caps"], CFG["cards"]["cap_tolerance"]))


def test_a_dropped_card_is_never_built():
    p, r, d, st, kinds, urls = checked_card(gap=3)
    with pytest.raises(ValueError, match="dropped"):
        bundle.build_card(parsed=p, kinds=kinds, doc_urls=urls, paper={"title": "t", "url": "https://example.org/p",
                          "arxiv_id": "2612.00002"}, pick={}, evidence_level="preprint", concepts=[], statuses={},
                          stats={}, rewritten=False, gate_model="g", hook_model="h", prompt_version="v",
                          created=bundle_example.RUN_DATE, claims=d)


def test_claims_record_rejects_clearly_overstated_in_the_schema():
    b = bundle_example.example_bundle()
    b["cards"][1]["claims"]["verdict"] = "clearly_overstated"
    assert bundle.check_bundle(b, CFG["cards"]["word_caps"], CFG["cards"]["cap_tolerance"])


# ---- requests and the batch-only client ----------------------------------------------------------------
def test_request_uses_config_and_hides_title_and_authors():
    req = claims.build_request("k1", CFG, PAPER, LIMITS, card_parsed())
    prm = req["params"]
    assert req["custom_id"] == "k1"
    assert prm["model"] == CFG["claims"]["model"] and prm["output_config"]["effort"] == CFG["claims"]["effort"]
    assert prm["output_config"]["format"]["schema"] == claims.SCHEMA
    assert prm["system"] == (config.PROMPTS / CFG["claims"]["prompt"]).read_text(encoding="utf-8")
    body = prm["messages"][0]["content"]
    assert PAPER in body and LIMITS in body and "A robot paper" not in body
    assert "- It succeeded 81% of the time on seen objects." in body and "A deleted one." not in body
    json.dumps(req)                                               # batch requests must serialise


class FakeBatches:
    def __init__(self, results):
        self.created, self._results = [], results

    def create(self, requests):
        self.created.append(requests)
        return NS(id="msgbatch_claims")

    def results(self, batch_id):
        for cid, text, err in self._results:
            if err:
                yield NS(custom_id=cid, result=NS(type=err))
            else:
                msg = NS(content=[NS(type="text", text=text)], usage=NS(input_tokens=7000, output_tokens=2000),
                         stop_reason="end_turn")
                yield NS(custom_id=cid, result=NS(type="succeeded", message=msg))


def test_night_path_goes_through_the_batch_only_client():
    fb = FakeBatches([("k1", json.dumps(answer(gap=2)), None), ("k2", "not json", None), ("k3", None, "expired")])
    full = NS(messages=NS(batches=fb, create=lambda **k: pytest.fail("regular Messages API called")))
    client = night.BatchOnlyClient(full)
    reqs = [claims.build_request(k, CFG, PAPER, LIMITS, card_parsed()) for k in ("k1", "k2", "k3")]
    assert claims.submit(client, reqs) == "msgbatch_claims" and fb.created == [reqs]
    out, usd, st = claims.read_results(client, "msgbatch_claims", CFG)
    assert out["k1"]["claims"][0]["gap"] == 2 and out["k2"] is None and out["k3"] is None
    assert st["claims_unparsable"] == 1 and st["claims_errored:expired"] == 1
    p = CFG["prices"][CFG["claims"]["model"]]
    assert usd == pytest.approx(2 * (7000 * p["input"] + 2000 * p["output"]) / 1e6)
    with pytest.raises(AttributeError):
        client.messages.create


def test_span_request_round_trip_for_the_batch_path():
    p, st = card_parsed(), Counter()
    r = assess(answer(gap=2))
    claims.apply(p, r, CFG, st)
    kinds, _ = claims.extend_docs(["paper", "metadata"], [None, None], r, None)
    items = claims.span_items(p, kinds)
    req = claims.span_request("s1", items, CFG)
    assert req["params"]["model"] == CFG["cards"]["checker_model"] and req["params"]["system"] == checks.SPAN_SYSTEM
    got = claims.span_answer(json.dumps({"items": [{"index": i, "reason": "", "verdict": "supported"} for i in items]}))
    claims.apply_span(p, items, got, st)
    assert all(s["verdict"] == "supported" for s in p["sentences"] if s["field"] == claims.FIELD)


def test_counts_only_no_text_in_stats():
    *_, st, _, _ = checked_card(gap=2)
    assert all(isinstance(v, int) for v in st.values())
    assert not any("robot" in k or "paper says" in k for k in st)


# ---- extraction -----------------------------------------------------------------------------------------
def test_limitations_section_from_sections_skips_what_key_sections_hold():
    secs = [("Abstract", "a"), ("1 Introduction", "intro"), ("5 Conclusion and limitations", "We conclude x."),
            ("A Limitations", "Our study has three limitations. " * 3)]
    key = "[CONCLUSION / DISCUSSION]\nWe conclude x."
    out = extract.limitations_text(secs, key)
    assert out.startswith("A Limitations\nOur study") and "We conclude" not in out
    assert extract.limitations_text([("Results", "r")], key) == ""


def test_limitations_from_pdf_text():
    body = "We only evaluate on English data, and the model may not transfer to other languages. " * 3
    text = f"5 Conclusion\nDone.\n\n6 Limitations\n{body}\n7 Ethics Statement\nNone.\nReferences\n[1] x"
    out = extract.limitations_from_text(text)
    assert out.startswith("6 Limitations\nWe only evaluate") and "Ethics" not in out
    assert extract.limitations_from_text("no such heading here") == ""
