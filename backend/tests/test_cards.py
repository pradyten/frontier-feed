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


def gate_answers(understood="yes", terms=()):
    return {"understood": {"verdict": understood, "reason": "u"},
            "undefined_terms": [{"term": t, "slide": sl, "reason": "x"} for t, sl in terms]}


def hook_answer(ok="yes", terms=()):
    return {"hook_readable": {"verdict": ok, "reason": "h"}, "terms": list(terms)}


def run_gate(und, hook, stats=None):
    card = parse.as_card(parse.parse(CARD), {})
    u, h = fake_ask([und]), fake_ask([hook])
    g = checks.gate(u, h, card, "card", "profile", "-", stats if stats is not None else Counter(), paper="PAPER")
    return g, u, h


def test_gate_fails_only_on_hook_or_understanding():
    stats = Counter()
    g, u, h = run_gate(gate_answers(terms=[("Unitree G1", "how"), ("SysID", "idea")]), hook_answer(), stats)
    assert g["passed"] and g["body_terms"] == 2 and stats["gate_body_terms"] == 2
    assert "Headline: Sorting gets faster." in h.calls[0] and "PAPER" in h.calls[0]   # the hook alone
    assert "CARD\ncard" in u.calls[0]
    out = checks.outcome(parse.parse(CARD), g)
    assert out["passed"] and out["reasons"] == [] and len(out["hints"]) == 2
    g, _, _ = run_gate(gate_answers(), hook_answer("no", ["O(n log n)"]))
    assert not g["passed"] and any("O(n log n)" in r for r in checks.outcome(parse.parse(CARD), g)["reasons"])
    g, _, _ = run_gate(gate_answers(understood="no"), hook_answer(), stats)
    assert not g["passed"] and stats["gate_understood_fail"] == 1


LONG = blocks(
    ("HEADLINE: ", []), ("Sorting gets faster.", [cite("We sort faster.")]),
    ("\nLINE: ", []), ("Big lists finish sooner.", [cite("Large inputs finish sooner.")]),
    ("\nIDEA: ", []), ("One two three four five six seven eight.", [cite("a")]),
    (" Nine ten eleven twelve.", [cite("b")]),
    ("\nHOW: ", []), ("h.", [cite("h")]), ("\nRESULT: ", []), ("r.", [cite("r")]),
    ("\nCONNECTS: a ; b\nQUESTIONS: q?\nSOURCE: s\nEXPLAINS: none", []),
)
CAPS = {"headline": 15, "line": 35, "idea": 8, "how": 80, "result": 80}


def test_tolerance_lets_a_slide_run_a_little_over():
    p = parse.parse(LONG)                       # idea has 12 words; cap 8
    assert checks.overflows(p, CAPS, 0.5) == []          # limit floor(8 * 1.5) = 12
    assert checks.overflows(p, CAPS, 0.15) == ["idea 12/8 words"]


def test_trim_shortens_keeps_citations_and_rechecks_changed_sentences():
    p = parse.parse(LONG)
    stats = Counter()
    ask = fake_ask([{"sentences": [{"source": 0, "text": "One two three four five."}]},   # drops sentence 1
                    {"items": [{"index": 2, "reason": "ok", "verdict": "supported"}]}])
    left = checks.trim_slides(ask, p, CAPS, 0.15, ["paper"], stats)
    assert left == [] and stats["trim_sentences_changed"] == 1 and stats["trim_sentences_dropped"] == 1
    s = p["sentences"]
    assert s[2]["text"] == "One two three four five." and s[2]["citations"][0]["cited_text"] == "a"
    assert s[3]["deleted"] and parse.slide_text(p, "IDEA") == "One two three four five."
    assert "ITEM 2" in ask.calls[1]                         # only the changed sentence is re-checked


def test_trim_reverts_a_changed_sentence_that_fails_the_span_check():
    p = parse.parse(LONG)
    stats = Counter()
    ask = fake_ask([{"sentences": [{"source": 0, "text": "Wrong claim now."}, {"source": 1, "text": "Nine ten."}]},
                    {"items": [{"index": 2, "reason": "no", "verdict": "not_supported"},
                               {"index": 3, "reason": "ok", "verdict": "supported"}]}])
    left = checks.trim_slides(ask, p, CAPS, 0.15, ["paper"], stats)
    assert p["sentences"][2]["text"] == "One two three four five six seven eight."   # reverted
    assert stats["trim_reverted"] == 1 and left == ["idea 10/8 words"]
    out = checks.outcome(p, {"passed": True, "hook_readable": True, "understood": True, "undefined_terms": []}, left)
    assert not out["passed"] and any("over the word cap" in r for r in out["reasons"])


def test_trim_ignores_bad_answers():
    p = parse.parse(LONG)
    stats = Counter()
    ask = fake_ask([{"sentences": [{"source": 7, "text": "Out of range."}, {"source": 0, "text": "  "}]}])
    left = checks.trim_slides(ask, p, CAPS, 0.15, ["paper"], stats)
    assert stats["trim_failed"] == 1 and left == ["idea 12/8 words"]
    assert not any(s.get("deleted") for s in p["sentences"])          # slide left as it was


def test_hook_check_sees_concept_statuses():
    card = parse.as_card(parse.parse(CARD), {})
    systems = []

    def hook(system, body, schema):
        systems.append(system)
        return hook_answer()
    checks.gate(fake_ask([gate_answers()]), hook, card, "card", "profile", "- sorting: skip", Counter())
    assert "- sorting: skip" in systems[0]


def test_sentences_dont_split_after_abbreviations():
    assert parse.split_sentences("See Fig. 2 here. It beats A vs. B. The U.S. Navy too. Smith et al. 2024 agree.") == [
        "See Fig. 2 here.", "It beats A vs. B.", "The U.S. Navy too.", "Smith et al. 2024 agree."]


def test_rewrite_says_replace_not_explain():
    turns = checks.rewrite_turns("orig", ["[hook] not readable"], ["[idea] \"SysID\": x"], CAPS)
    msg = turns[1]["content"]
    assert "SysID" in msg and "replace it with plain" in msg and "Word caps: headline 15" in msg
    assert turns[0]["content"] == "orig"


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
