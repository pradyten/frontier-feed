"""Claims vs evidence and stated limitations (#38): quotes located in code, verdict thresholds from
config, sentences added to the limits slide, their span check, the decision and the bundle. All
model answers are scripted; nothing calls the API."""

import copy
import json
from collections import Counter
from types import SimpleNamespace as NS

import pytest

from frontier_feed import bundle, bundle_example, config
from frontier_feed.cards import checks, claims, extract, parse, pipeline
from frontier_feed.cards.rounds import Calls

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
           lims=None, extra_claims=()):
    return {"claims": [{"claim": "Works anywhere", "claim_quote": claim_quote, "status": status, "gap": gap,
                        "missing_evidence": "Tests on other arms and homes.", "evidence_quotes": list(evidence),
                        "note": note}, *extra_claims],
            "limitations": lims if lims is not None else [
                {"sentence": "It fails on see-through objects.", "quotes": ["The policy fails when objects are transparent."],
                 "on_card": False},
                {"sentence": "Lighting changes weren't studied.", "quotes": ["Lighting changes were not studied."],
                 "on_card": True},
                {"sentence": "All tests were in one building.", "quotes": ["All tests ran in a single building"],
                 "on_card": False}]}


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
    text = "He said \u201cit works every time\u201d \u2014 twice.\nSuccess was 81%  on\tseen objects."
    n, a, b = claims.locate("Success was 81% on seen objects.", [text])
    assert n == 0 and text[a:b] == "Success was 81%  on\tseen objects."
    n, a, b = claims.locate('said "it works every time" - twice', [text])
    assert text[a:b] == "said \u201cit works every time\u201d \u2014 twice"
    assert claims.locate("Success was 82% on seen objects.", [text]) is None      # a changed number
    assert claims.locate("so other homes may differ", ["nothing here at all", LIMITS])[0] == 1


def test_locate_is_case_sensitive():
    assert claims.locate("success was 81% on seen objects.", ["Success was 81% on seen objects."]) is None


def test_locate_needs_five_words():
    assert claims.locate("on seen objects", ["Success was 81% on seen objects."]) is None
    assert claims.locate("81% on seen objects only", ["81% on seen objects only."]) is not None


@pytest.mark.parametrize("text", [
    "The model uses a \ufb01xed learning rate in all runs.",            # ligature (NFKC)
    "The model uses a fi\u00adxed learning rate in all runs.",          # soft hyphen
    "The model uses a fi\u200bxed learning rate in all runs.",          # zero-width space
    "The model uses a fi-\nxed learning rate in all runs.",             # hyphen at a line break
    "The model uses a fi- \n  xed learning rate in all runs.",
    "The\u00a0model uses a fixed learning rate in all runs.",            # non-breaking space
    "The model uses a fixed learning rate in all runs.",       # full-width letters (NFKC)
])
def test_locate_normalises_pdf_and_unicode_artefacts(text):
    hit = claims.locate("The model uses a fixed learning rate", [text])
    assert hit is not None and hit[1] == 0 and text[hit[2] - 4:hit[2]] in ("rate", "ｒａｔｅ")


def test_a_real_hyphen_before_a_line_break_and_a_capital_stays():
    assert claims.locate("results for the state of the art", ["results for the state-\nOf the art"]) is None


def test_ambiguous_quotes_are_rejected_unless_every_occurrence_reads_the_same():
    same = "We show it works on every arm. Intro. We show it works on every arm."
    n, a, b = claims.locate("We show it works on every arm.", [same])
    assert (a, b) == (0, 30)                                                     # the first occurrence
    differ = "We show it works on every arm. Later: We show it  works on every arm."
    assert claims.locate("We show it works on every arm.", [differ]) is None   # same words, different text
    assert claims.locate("We show it works on every arm.", [same.split(" Intro")[0], same]) is not None


def test_citations_point_into_the_card_documents():
    st = Counter()
    loc = claims.Located(PAPER, LIMITS, 3, "T", st)
    c = loc.cite("on two arms in one laboratory kitchen")
    assert c["document_index"] == 0 and PAPER[c["start_char_index"]:c["end_char_index"]] == c["cited_text"]
    d = loc.cite("so other homes may differ")
    assert d["document_index"] == 3 and loc.uses_limits_doc                     # the extra limitations doc
    assert LIMITS[d["start_char_index"]:d["end_char_index"]] == d["cited_text"]  # offsets into that section
    assert bundle.doc_title(d["document_title"]) == "T (limitations section)"   # never shown as the paper
    assert loc.cite("a sentence that the paper never wrote") is None
    assert st == Counter(claims_quote_found=2, claims_quote_missing=1)


# ---- verdicts ------------------------------------------------------------------------------------
@pytest.mark.parametrize("gap,verdict", [(0, "supported"), (1, "supported"), (2, "overstated"),
                                         (3, "clearly_overstated")])
def test_verdict_follows_the_thresholds(gap, verdict):
    assert assess(answer(gap=gap))["verdict"] == verdict


def test_no_drop_without_located_evidence():
    st = Counter()
    r = assess(answer(gap=3, evidence=("Evidence the paper never reports anywhere.",)), stats=st)
    assert r["verdict"] == "overstated" and st["claims_drop_without_evidence"] == 1


def test_an_unlocated_overclaim_makes_the_verdict_unclear_not_supported():
    other = {"claim": "x", "claim_quote": "A claim the paper does not make anywhere.", "status": "scored", "gap": 2,
             "missing_evidence": "", "evidence_quotes": [], "note": ""}
    r = assess(answer(gap=0, extra_claims=(other,)))
    assert r["verdict"] == "unclear" and r["claims_scored"] == 1
    other["gap"] = 1                                       # a slight stretch that can't be located: no effect
    assert assess(answer(gap=0, extra_claims=(other,)))["verdict"] == "supported"
    # a located overclaim still counts when another one can't be located
    other["gap"] = 3
    assert assess(answer(gap=2, extra_claims=(other,)))["verdict"] == "overstated"


def test_the_note_is_the_worst_claims_own():
    worse = {"claim": "y", "claim_quote": "Our robot policy works on any robot arm and in any home.",
             "status": "scored", "gap": 2, "missing_evidence": "", "evidence_quotes": [
                 "Success was 81% on   seen objects and 40% on new ones."],
             "note": "The note for the worse claim, which is the one shown."}
    r = assess(answer(gap=1, note="A note for a claim that only stretches slightly.", extra_claims=(worse,)))
    assert r["note"]["text"] == "The note for the worse claim, which is the one shown."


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


def test_note_failure_downgrades_with_the_unverified_flag_by_default():
    """Owner's decision on #38: repair instead of drop."""
    *_, d, _, _, _ = checked_card(gap=2, span={4: "not_supported", "all": True})
    assert d["action"] == "downgrade" and d["note"] is None and d["unverified_claim"]
    assert d["penalty"] == CFG["claims"]["downgrade_penalty"]
    *_, d, _, _, _ = checked_card(gap=2, span={4: "not_supported", "all": True}, c=cfg(on_note_failure="drop"))
    assert d["action"] == "drop"
    *_, d, _, _, _ = checked_card(gap=2)
    assert d["action"] == "downgrade" and not d["unverified_claim"]


def test_clearly_overstated_is_dropped_and_unclear_kept():
    assert checked_card(gap=3)[2]["action"] == "drop"
    r = claims.unclear("no results found")
    assert claims.decide(card_parsed(), r, CFG, Counter())["action"] == "keep"


def test_a_failed_check_is_retried_then_held_never_shipped_unchecked():
    """Owner's decision on #38: retry in the next collect, hold at publish time."""
    r, st = claims.unclear("the check failed", failed=True), Counter()
    assert claims.decide(card_parsed(), r, CFG, st)["action"] == "retry"
    assert claims.decide(card_parsed(), r, CFG, st, at_publish=True)["action"] == "held"
    assert st["claims_action:held"] == 1 and st["claims_action:retry"] == 1
    assert claims.decide(card_parsed(), r, cfg(on_check_failure="unclear"), Counter(), at_publish=True)["action"] == "keep"
    assert claims.decide(card_parsed(), r, cfg(on_check_failure="drop"), Counter(), at_publish=True)["action"] == "drop"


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
    assert "unverified_claim" not in card["claims"]
    assert b["cards"][0]["prior_score"] == 3.4                                    # no claims: unchanged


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


def _build(p, kinds, urls, d, prior=0.0):
    return bundle.build_card(parsed=p, kinds=kinds, doc_urls=urls, paper={"title": "t", "url": "https://example.org/p",
                             "arxiv_id": "2612.00002"}, pick={"group": "g", "lane": "fresh", "why_kind": "expert",
                             "why_reason": "r", "prior_score": prior}, evidence_level="preprint", concepts=[],
                             statuses={}, stats={}, rewritten=False, gate_model="g", hook_model="h",
                             prompt_version="v", created=bundle_example.RUN_DATE, claims=d)


def _with_citations(p):
    for s in p["sentences"]:
        if not s["citations"]:
            s["citations"] = [{"type": "char_location", "cited_text": "x", "document_index": 0,
                               "document_title": "PAPER: t", "start_char_index": 0, "end_char_index": 1}]
    return p


@pytest.mark.parametrize("action", ["drop", "held", "retry"])
def test_only_kept_or_downgraded_cards_are_built(action):
    p, r, d, st, kinds, urls = checked_card(gap=2)
    with pytest.raises(ValueError, match=action):
        _build(p, kinds, urls, {**d, "action": action})


def test_unverified_claim_reaches_the_bundle_and_prior_is_rounded_only_when_downgraded():
    p, r, d, st, kinds, urls = checked_card(gap=2, span={4: "not_supported", "all": True})
    card = _build(_with_citations(p), kinds, urls, d, prior=4.1)
    assert card["claims"]["unverified_claim"] is True and card["claims_note"] is None
    assert card["prior_score"] == 3.1
    errs = bundle._validator().iter_errors(bundle.make_bundle([card], bundle_example.RUN_DATE))
    assert [e for e in errs if "claims" in map(str, e.absolute_path)] == []    # the minimal card lacks slides
    p2, r2, d2, *_ = checked_card(gap=0)
    kept = _build(_with_citations(p2), kinds, urls, d2, prior=3.14159)
    assert kept["prior_score"] == 3.14159 and "unverified_claim" not in kept["claims"]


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
    assert claims.result_sentences(card_parsed()) == ["It succeeded 81% of the time on seen objects.",
                                                       "New objects were harder."]
    json.dumps(req)                                               # batch requests must serialise


# ---- the night's hook: claims.Check over the replay cache (rounds.Calls) ----------------------------
def _msg(obj=None, stop="end_turn", raw=None):
    return {"content": [{"type": "text", "text": raw if raw is not None else json.dumps(obj), "citations": []}],
            "stop_reason": stop, "usage": {"input_tokens": 7000, "output_tokens": 2000}}


class Night:
    """One paper's replay cache, answered by a scripted model: how the card stage drives the check."""

    def __init__(self, claims_answer, span=None, c=None):
        self.state, self.memo, self.c = {"results": {}}, {}, c or CFG
        self.claims_answer, self.span = claims_answer, span if span is not None else {"all": True}
        self.sent = []

    def check(self, at_publish=False, key_text=PAPER, limits_text=LIMITS):
        calls = Calls(self.state, self.c["cards"]["night"]["max_tokens"])
        req = pipeline.Requests(calls, self.memo)
        kinds, urls = ["paper", "metadata"], ["https://example.org/p", "https://example.org/p"]
        parsed, st = card_parsed(), Counter()
        d = claims.Check(self.c).check(req, parsed=parsed, kinds=kinds, doc_urls=urls,
                                       paper={"title": "A robot paper", "url": "https://example.org/p"},
                                       key_text=key_text, stats=st, at_publish=at_publish, limits_text=limits_text)
        if d is not None and d["action"] == "retry" and not calls.pending:      # as pipeline._claims does
            d = claims.Check(self.c).check(req, parsed=parsed, kinds=kinds, doc_urls=urls,
                                           paper={"title": "A robot paper", "url": "https://example.org/p"},
                                           key_text=key_text, stats=st, at_publish=at_publish,
                                           limits_text=limits_text)
        self.pending = dict(calls.new)
        return d, parsed, kinds, st

    def answer_round(self):
        """The batch ends: every pending request gets its scripted answer."""
        for k, params in self.pending.items():
            self.sent.append(params)
            if params["system"] == checks.SPAN_SYSTEM:
                self.state["results"][k] = _msg(scripted_span(self.span)(params["system"],
                                                params["messages"][0]["content"], None))
            else:
                a = self.claims_answer() if callable(self.claims_answer) else self.claims_answer
                self.state["results"][k] = a if "stop_reason" in a or "error" in a else _msg(a)
        self.pending = {}


def test_night_check_runs_in_two_rounds_and_ships_a_cited_limits_block():
    n = Night(answer(gap=2))
    d, *_ = n.check()
    assert d is None and len(n.pending) == 1                     # round 1: the claims request
    (params,) = n.pending.values()
    assert params["model"] == CFG["claims"]["model"] and params["output_config"]["format"]["schema"] == claims.SCHEMA
    assert "A robot paper" not in params["messages"][0]["content"]          # no title
    n.answer_round()
    d, *_ = n.check()
    assert d is None and len(n.pending) == 1                     # round 2: the added sentences' span check
    (span,) = n.pending.values()
    assert span["model"] == CFG["cards"]["checker_model"] and span["system"] == checks.SPAN_SYSTEM
    n.answer_round()
    d, parsed, kinds, st = n.check()
    assert not n.pending and d["action"] == "downgrade"
    assert d["prior_penalty"] == CFG["claims"]["downgrade_penalty"] and d["claims_note"].startswith("The paper says")
    assert d["card_fields"]["claims"] == {"verdict": "overstated", "downgrade": True, "limitations_stated": 3,
                                          "limitations_shown": 3}
    assert kinds == ["paper", "metadata", "paper"]               # the limitations document, in place
    added = [s for s in parsed["sentences"] if s["field"] == claims.FIELD]
    assert [s["role"] for s in added] == ["claims_note", "limitation", "limitation"]
    # replaying the same answers gives the same card (a pass may run the check more than once)
    d2, parsed2, *_ = n.check()
    assert d2 == d and parsed2 == parsed


def test_night_check_note_failing_its_span_check_is_an_unverified_downgrade():
    n = Night(answer(gap=2), span={"all": True, 4: "not_supported"})   # item 4: the note
    for _ in range(2):
        n.check()
        n.answer_round()
    d, parsed, *_ = n.check()
    assert d["action"] == "downgrade" and d["claims_note"] is None
    assert d["card_fields"]["claims"]["unverified_claim"] is True
    assert parsed["sentences"][4]["deleted"]


def test_night_check_supported_with_nothing_to_add_needs_one_round():
    n = Night(answer(gap=0, lims=[]))
    n.check()
    n.answer_round()
    d, parsed, kinds, _ = n.check()
    assert d["action"] == "keep" and d["prior_penalty"] == 0.0 and not n.pending
    assert d["card_fields"]["claims"]["verdict"] == "supported" and kinds == ["paper", "metadata"]
    assert not any(s["field"] == claims.FIELD for s in parsed["sentences"])


def test_night_check_clearly_overstated_with_evidence_is_dropped():
    n = Night(answer(gap=3))
    n.check()
    n.answer_round()
    n.check()
    n.answer_round()
    d, *_ = n.check()
    assert d == {"action": "drop"}


@pytest.mark.parametrize("bad", [_msg(raw="{not json"), _msg(answer(), stop="max_tokens"), {"error": "expired"},
                                 _msg({"claims": [{"status": "maybe"}], "limitations": []})])
def test_night_check_failure_is_retried_then_held_and_asked_afresh(bad):
    n = Night(bad)
    n.check()
    n.answer_round()
    d, _, _, st = n.check()
    # "retry": the answer is forgotten and, as the stage does, the check runs again and records
    # the request for the next round (so the pass ends waiting on it)
    assert d is None and len(n.pending) == 1
    assert n.memo["failures"] == 1 and st["claims_retried"] == 1
    assert sum(k.startswith("claims_check_failed") for k in st) == 1
    n.answer_round()
    d, *_ = n.check()                                            # failed again: past claims.max_retries
    assert d == {"action": "held"} and n.memo["failures"] == 0 and not n.state["results"]
    # the next night asks afresh, and a good answer ships the card
    n.claims_answer = answer(gap=0, lims=[])
    d, *_ = n.check()
    assert d is None and len(n.pending) == 1
    n.answer_round()
    assert n.check()[0]["action"] == "keep"


def test_night_check_failure_at_publish_is_held_never_shipped():
    n = Night(_msg(raw="nope"))
    n.check()
    n.answer_round()
    d, *_ = n.check(at_publish=True)
    assert d == {"action": "held"} and not n.state["results"]


def test_night_check_unanswered_at_publish_waits_for_the_stage_to_hold_it():
    d, *_ = Night(answer()).check(at_publish=True)
    assert d is None                                             # pipeline._claims turns this into held


def test_night_check_span_unanswered_at_publish_deletes_the_added_sentences():
    n = Night(answer(gap=2))
    n.check()
    n.answer_round()
    d, parsed, *_ = n.check(at_publish=True)                     # the span round never ran
    assert d["action"] == "downgrade" and d["claims_note"] is None
    assert d["card_fields"]["claims"]["unverified_claim"] is True
    assert all(s["deleted"] for s in parsed["sentences"] if s["field"] == claims.FIELD)


def test_night_check_span_request_failure_is_not_fatal():
    n = Night(answer(gap=2))
    n.check()
    n.answer_round()
    n.check()
    (k,) = n.pending
    n.state["results"][k] = {"error": "errored"}
    d, parsed, *_ = n.check()
    assert d["action"] == "downgrade" and d["card_fields"]["claims"]["unverified_claim"] is True


def test_night_check_on_check_failure_settings():
    for setting, want in (("unclear", "keep"), ("drop", "drop")):
        n = Night(_msg(raw="nope"), c=cfg(on_check_failure=setting, max_retries=0))
        n.check()
        n.answer_round()
        d, *_ = n.check()
        assert d["action"] == want
        if want == "keep":
            assert d["card_fields"]["claims"]["verdict"] == "unclear"


def test_night_check_abstract_only_makes_no_call():
    d, _, _, st = Night(answer()).check(key_text="")
    assert d["action"] == "keep" and d["card_fields"]["claims"]["verdict"] == "unclear"
    assert st["claims_abstract_only"] == 1


def test_night_check_limitations_text_is_capped_by_config():
    n = Night(answer(gap=0, lims=[]), c=cfg(limitations_max_chars=20))
    n.check()
    (params,) = n.pending.values()
    assert LIMITS[:20] in params["messages"][0]["content"] and LIMITS not in params["messages"][0]["content"]


def test_the_night_never_reaches_the_regular_messages_api():
    """The check only records requests in the replay cache; the stage sends them as Message Batches
    through BatchOnlyClient (test_cards_night). Nothing in claims.py holds a client."""
    src = (config.ROOT / "backend" / "frontier_feed" / "cards" / "claims.py").read_text(encoding="utf-8")
    assert "messages.create" not in src and "client" not in src.split("class Check")[1]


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
