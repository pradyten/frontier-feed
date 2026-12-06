"""Card stage: parsing, the uncited-sentence rule, checker retries, gate, evidence, concept state."""

from collections import Counter

import pytest

from frontier_feed.cards import checks, concept_state, documents, evidence, extract, parse


def cite(text, doc=0):
    return {"cited_text": text, "document_index": doc}


def blocks(*parts):
    """parts: (text, [citations]) in order, as the Citations API returns text blocks."""
    return [{"type": "text", "text": t, "citations": c} for t, c in parts]


CARD = blocks(
    ("HEADLINE: ", []), ("Sorting gets faster.", [cite("We sort faster.")]),
    ("\nLINE: ", []), ("Big lists finish sooner.", [cite("Large inputs finish sooner.")]),
    ("\nIDEA: ", []), ("The old bound stood for decades.", [cite("The bound stood since 1984.")]),
    (" This matters a lot.", []),
    ("\nHOW: ", []), ("It splits the list cleverly.", [cite("We split the input.")]),
    ("\nRESULT: ", []), ("It is twice as fast.", [cite("2x speedup", 0)]),
    ("\nCONNECTS: graphs ; search\nQUESTIONS: Is it optimal? | Does it scale?\nSOURCE: arXiv 2026\n"
     "EXPLAINS: bound @ IDEA ; divide and conquer @ HOW", []),
)


def test_parse_fields_sentences_and_explains():
    p = parse.parse(CARD)
    assert p["missing"] == []
    assert [s["field"] for s in p["sentences"]] == ["HEADLINE", "LINE", "IDEA", "IDEA", "HOW", "RESULT"]
    assert p["sentences"][3]["text"] == "This matters a lot." and p["sentences"][3]["citations"] == []
    assert p["explains"] == [("bound", "idea"), ("divide and conquer", "how")]
    card = parse.as_card(p, {"evidence": "preprint"})
    assert card["doors"]["open_questions"] == ["Is it optimal?", "Does it scale?"]
    assert "[tags]" in parse.shown(card)


def fake_ask(answers):
    """ask() that pops one prepared answer per call, recording the bodies it was given."""
    calls = []

    def ask(system, body, schema):
        calls.append(body)
        return answers.pop(0)
    ask.calls = calls
    return ask


def test_uncited_sentence_takes_slide_citations_when_supported():
    p = parse.parse(CARD)
    ask = fake_ask([{"items": [{"index": 3, "reason": "framing", "supported": True}]}])
    stats = Counter()
    checks.uncited_rule(ask, p, ["paper"], stats)
    s = p["sentences"][3]
    assert s["inherited"] and s["citations"][0]["cited_text"] == "The bound stood since 1984."
    assert stats["uncited_attached"] == 1 and not s.get("deleted")


def test_uncited_sentence_deleted_when_not_supported():
    p = parse.parse(CARD)
    ask = fake_ask([{"items": [{"index": 3, "reason": "not in passages", "supported": False}]}])
    stats = Counter()
    checks.uncited_rule(ask, p, ["paper"], stats)
    assert p["sentences"][3]["deleted"] and stats["uncited_deleted"] == 1
    assert parse.slide_text(p, "IDEA") == "The old bound stood for decades."
    assert p["missing"] == []


def test_deleted_headline_empties_the_field_and_fails_the_card():
    card = blocks(("HEADLINE: Sorting gets faster.\nLINE: ", []), ("x.", [cite("x")]),
                  ("\nIDEA: ", []), ("i.", [cite("i")]), ("\nHOW: ", []), ("h.", [cite("h")]),
                  ("\nRESULT: ", []), ("r.", [cite("r")]),
                  ("\nCONNECTS: a ; b\nQUESTIONS: q?\nSOURCE: s\nEXPLAINS: none", []))
    p = parse.parse(card)
    stats = Counter()
    # the hook slide has the LINE's citation, so the headline is asked about, and rejected
    checks.uncited_rule(fake_ask([{"items": [{"index": 0, "reason": "no", "supported": False}]}]),
                        p, ["paper"], stats)
    assert "HEADLINE" in p["missing"] and stats["field_emptied_by_rule"] == 1
    assert not checks.outcome(p, {"passed": True, "hook_readable": True, "understood": True,
                                   "undefined_terms": []})["passed"]


def test_checker_items_missing_from_answer_are_asked_again_once():
    p = parse.parse(CARD)
    cited = [i for i, s in enumerate(p["sentences"]) if s["citations"]]
    first = {"items": [{"index": i, "reason": "ok", "verdict": "supported"} for i in cited[:-1]]}
    ask = fake_ask([first, {"items": []}])           # the last item never comes back
    stats = Counter()
    checks.span_check(ask, p, ["paper"], stats)
    assert len(ask.calls) == 2 and f"ITEM {cited[-1]}" in ask.calls[1] and "ITEM 0" not in ask.calls[1]
    assert p["sentences"][cited[-1]]["verdict"] == "not_checked"
    assert stats["span_retried_items"] == 1 and stats["span_missing_after_retry"] == 1
    assert checks.faithfulness_problems(p)[0]["verdict"] == "not_checked"


def gate_answer(hook="yes", understood="yes", terms=()):
    return {"hook_readable": {"verdict": hook, "reason": "r"}, "understood": {"verdict": understood, "reason": "u"},
            "undefined_terms": [{"term": t, "slide": sl, "reason": "x"} for t, sl in terms]}


def test_gate_fails_only_on_hook_or_understanding():
    stats = Counter()
    # body terms alone don't fail the card; they become rewrite hints
    g = checks.gate(fake_ask([gate_answer(terms=[("Unitree G1", "how"), ("SysID", "idea")])]),
                    "card", "profile", "-", stats, paper="PAPER")
    assert g["passed"] and g["body_terms"] == 2 and stats["gate_body_terms"] == 2
    out = checks.outcome(parse.parse(CARD), g)
    assert out["passed"] and out["reasons"] == [] and len(out["hints"]) == 2
    # an undefined term in the headline fails the hook even if the model said "readable"
    g = checks.gate(fake_ask([gate_answer(terms=[("O(n log n)", "headline")])]), "card", "p", "-", stats)
    assert not g["hook_readable"] and not g["passed"]
    assert any("in the hook" in r for r in checks.outcome(parse.parse(CARD), g)["reasons"])
    # not understood fails
    g = checks.gate(fake_ask([gate_answer(understood="no")]), "card", "p", "-", stats)
    assert not g["passed"] and stats["gate_understood_fail"] == 1


def test_word_caps_are_hard_and_rewrite_says_replace_not_explain():
    p = parse.parse(CARD)
    card = parse.as_card(p, {})
    caps = {"headline": 2, "line": 35, "idea": 80, "how": 80, "result": 80}
    over = checks.cap_overflows(card, caps)
    assert over == ["headline 3/2 words"]
    g = checks.gate(fake_ask([gate_answer(terms=[("SysID", "idea")])]), "card", "p", "-", Counter())
    out = checks.outcome(p, g, over)
    assert out["faithful"] and not out["gate_passed"] and not out["passed"]
    turns = checks.rewrite_turns("orig", out["reasons"], out["hints"], caps)
    msg = turns[1]["content"]
    assert "over the word cap" in msg and "SysID" in msg and "replace it with plain" in msg
    assert "Word caps are hard: headline 2" in msg and turns[0]["content"] == "orig"


@pytest.mark.parametrize("meta,level", [
    ({"journal_ref": "Phys. Rev. Lett. 130, 1"}, "peer-reviewed"),
    ({"doi": "10.1103/PhysRevLett.130.1"}, "peer-reviewed"),
    ({"doi": "10.48550/arXiv.2601.00001"}, "preprint"),
    ({}, "preprint"),
])
def test_evidence_level_from_metadata(meta, level):
    assert evidence.evidence_level(meta) == level


def test_concept_state_maps_to_writer_instructions(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("concepts:\n  Graph theory: familiar\n  neutrino-oscillation: learning\n", encoding="utf-8")
    st = concept_state.load(f)
    assert concept_state.statuses(["graph theory", "Neutrino oscillation", "anyon"], st) == {
        "graph theory": "skip", "Neutrino oscillation": "reminder", "anyon": "full"}
    assert concept_state.field_summary("Quantum", st) == "(nothing recorded yet)"
    f.write_text("concepts:\n  x: known\n", encoding="utf-8")
    with pytest.raises(ValueError):
        concept_state.load(f)


def test_documents_and_prompt_fill():
    docs, kinds = documents.build({"title": "T", "abstract": "A"}, "[INTRODUCTION]\nI", ("Quanta", "C"),
                                  [{"concept": "x", "source": {"title": "X", "text": "x is"}},
                                   {"concept": "y", "source": None}])
    assert kinds == ["paper", "metadata", "commentary", "background"]
    assert all(d["citations"]["enabled"] for d in docs)
    sp = documents.system_prompt("{READER_PROFILE}|{FIELD_SUMMARY}|{CONCEPT_STATUS}", "P", "F", "S")
    assert sp == "P|F|S"


def test_key_sections_finds_results_between_intro_and_conclusion():
    secs = [("Abstract", "a"), ("1 Introduction", "intro"), ("2 Anomalous transport", "body"),
            ("3 Discussion", "disc"), ("References", "refs")]
    text, how, has_results = extract.key_sections(secs)
    assert has_results and "[RESULTS]\nbody" in text and "refs" not in text
    assert how == "intro, body sections, conclusion"
    text, how, has_results = extract.key_sections([("(body, no headings)", "z" * 9000)])
    assert "MAIN TEXT" in text and has_results
