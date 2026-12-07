"""Contract test: card bundles match schemas/card.schema.json and the checks JSON Schema can't do."""

import copy
import json
import re
from datetime import date

import pytest

from frontier_feed import bundle, bundle_example, config
from frontier_feed.cards import checks, parse

CC = config.load()["cards"]
CAPS, TOL = CC["word_caps"], CC["cap_tolerance"]


def check(b):
    return bundle.check_bundle(b, CAPS, TOL)


@pytest.fixture
def example():
    return bundle_example.example_bundle()


def test_schema_is_valid_2020_12():
    bundle._validator()                                  # check_schema raises if the schema is broken


def test_v7_path_produces_valid_cards(example):
    assert check(example) == []
    a, b = example["cards"]
    assert [s["kind"] for s in a["slides"]] == ["hook", "idea", "how", "result", "doors"]
    # the uncited framing sentence took its slide's citations (uncited rule) and ships cited
    idea = a["slides"][1]["sentences"]
    assert idea[2]["inherited"] and idea[2]["citations"]
    assert a["checks"]["uncited_attached"] == 1
    # background citations carry the Wikipedia page; concept ids follow it
    assert any(c["doc_kind"] == "background" and c["doc_url"].startswith("https://en.wikipedia.org/wiki/")
               for c in idea[0]["citations"])
    assert a["concepts"][0]["id"] == "wikipedia:Sorting_algorithm"
    assert b["paper"]["et_al"] and len(b["paper"]["authors"]) == 3
    assert b["slides"][3]["sentences"][1]["support"] == "partial"
    assert b["expires"] == "2027-03-07"                  # 90 days


def test_committed_example_matches_the_code():
    """schemas/examples/bundle.example.json is the phone's fixture; regenerate it, don't hand-edit."""
    committed = bundle_example.OUT.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert committed == bundle_example.render(), "run: python -m frontier_feed.bundle_example"


def test_example_holds_only_synthetic_text(example):
    urls = re.findall(r"https://[^\"\s]+", json.dumps(example))
    assert urls and all(u.startswith(("https://example.org/", "https://en.wikipedia.org/wiki/")) for u in urls)


def test_deleted_sentences_are_left_out():
    parsed, stats = bundle_example.checked(bundle_example.DOCS_A, bundle_example.CARD_A,
                                           bundle_example.SPAN_A, {})   # the framing sentence is not attached
    assert stats["uncited_deleted"] == 1
    card = _card(parsed, stats)
    assert len(card["slides"][1]["sentences"]) == 2
    assert check(bundle.make_bundle([card], date(2026, 12, 7))) == []


def _card(parsed, stats, **over):
    kw = dict(parsed=parsed, kinds=[d[0] for d in bundle_example.DOCS_A],
              doc_urls=[d[2] for d in bundle_example.DOCS_A],
              paper={"title": "T", "authors": [], "venue": "", "year": None, "arxiv_id": "2612.00002v3",
                     "url": "https://example.org/p"},
              pick={"group": "AI and ML", "lane": "fresh", "why_kind": "expert", "why_reason": "r"},
              evidence_level="preprint", concepts=[], statuses={}, stats=stats, rewritten=False,
              gate_model="g", hook_model="h", prompt_version="card_v7", created=date(2026, 12, 7))
    return bundle.build_card(**(kw | over))


def test_card_id_is_stable_across_versions_and_case():
    assert bundle.card_id({"arxiv_id": "2612.00002v3"}) == bundle.card_id({"arxiv_id": "2612.00002"})
    assert bundle.card_id({"doi": "10.1/ABC"}) == bundle.card_id({"doi": "10.1/abc"})
    assert bundle.card_id({"arxiv_id": "2612.00002", "doi": "10.1/abc"}) == bundle.card_id({"arxiv_id": "2612.00002"})
    with pytest.raises(ValueError):
        bundle.card_id({"title": "no key"})


def _mutate(example, fn):
    b = copy.deepcopy(example)
    fn(b)
    return check(b)


@pytest.mark.parametrize("name, fn, expect", [
    ("over the word cap", lambda b: b["cards"][0]["slides"][2]["sentences"].append(
        {**b["cards"][0]["slides"][2]["sentences"][0], "text": " ".join(["word"] * 120)}), "how has"),
    ("uncited sentence", lambda b: b["cards"][0]["slides"][1]["sentences"][0].update(citations=[]),
     "minItems"),
    ("empty slide", lambda b: b["cards"][0]["slides"][3].update(sentences=[]), "minItems"),
    ("slides out of order", lambda b: b["cards"][0]["slides"].reverse(), "fails const"),
    ("four slides", lambda b: b["cards"][0]["slides"].pop(), "minItems 5"),
    ("bad lane", lambda b: b["cards"][0].update(lane="hot"), "fails enum"),
    ("model-written evidence", lambda b: b["cards"][0]["evidence"].update(level="strong"), "fails enum"),
    ("unknown field", lambda b: b["cards"][0].update(note="x"), "Additional properties"),
    ("missing claims_note", lambda b: b["cards"][0].pop("claims_note"), "'claims_note' is a required"),
    ("bad date", lambda b: b.update(run_date="7 Dec 2026"), "fails format"),
    ("http url", lambda b: b["cards"][0]["paper"].update(url="http://example.org/p"), "fails pattern"),
    ("wrong schema version", lambda b: b.update(schema_version="2"), "fails const"),
    ("duplicate id", lambda b: b["cards"].append(copy.deepcopy(b["cards"][0])), "duplicate id"),
    ("empty citation span", lambda b: b["cards"][0]["slides"][1]["sentences"][1]["citations"][0].update(
        end=b["cards"][0]["slides"][1]["sentences"][1]["citations"][0]["start"]), "span"),
    ("expires before created", lambda b: b["cards"][0].update(expires="2026-01-01"), "expires"),
    ("idea and how swapped", lambda b: b["cards"][0]["slides"].insert(1, b["cards"][0]["slides"].pop(2)),
     "slides/1/kind: fails const"),
    ("background without its Wikipedia link", lambda b: b["cards"][0]["slides"][1]["sentences"][0]["citations"][0]
     .update(doc_url=None), "doc_url"),
    ("sentence without a verdict", lambda b: b["cards"][0]["slides"][1]["sentences"][0].pop("support"),
     "'support' is a required"),
    ("bad concept slide", lambda b: b["cards"][0]["concepts"][0].update(slide="doors"), "fails enum"),
])
def test_contract_rejects(example, name, fn, expect):
    errors = _mutate(example, fn)
    assert errors, name
    assert any(expect in e for e in errors), (name, errors)


def test_errors_never_carry_card_text(example):
    """check_bundle's messages go to the nightly job's log: paths and rules only."""
    secret = "Unique sentence text that must not be logged"

    def fn(b):
        s = b["cards"][0]["slides"][1]["sentences"][0]
        s.update(text=secret, support="unsure")
        b["cards"][0]["slides"][2]["sentences"][0].update(text=" ".join([secret] * 30))
    errors = _mutate(example, fn)
    assert errors and not any("Unique sentence" in e for e in errors)


def test_unpassed_sentence_is_never_built():
    parsed, stats = bundle_example.checked(bundle_example.DOCS_A, bundle_example.CARD_A,
                                           {"supported": [0, 1, 2, 3, 6, 7], "not_supported": [5]},
                                           bundle_example.ATTACH_A)
    with pytest.raises(ValueError, match="HOW sentence has verdict 'not_supported'"):
        _card(parsed, stats)


def test_trimmed_sentence_ships_its_new_text():
    parsed, stats = bundle_example.checked(bundle_example.DOCS_A, bundle_example.CARD_A,
                                           bundle_example.SPAN_A, bundle_example.ATTACH_A)
    s = next(x for x in parsed["sentences"] if x["field"] == "HOW")
    s.update(original_text=s["text"], text="Blocks are merged two at a time.", trimmed=True)
    card = _card(parsed, stats)
    assert card["slides"][2]["sentences"][0]["text"] == "Blocks are merged two at a time."
    assert check(bundle.make_bundle([card], date(2026, 12, 7))) == []


def test_citations_are_deduplicated_and_titled(example):
    parsed, stats = bundle_example.checked(bundle_example.DOCS_A, bundle_example.CARD_A,
                                           bundle_example.SPAN_A, bundle_example.ATTACH_A)
    s = parsed["sentences"][0]
    s["citations"] = s["citations"] * 2
    card = _card(parsed, stats)
    cites = card["slides"][0]["headline"][0]["citations"]
    assert len(cites) == 1 and cites[0]["doc_title"] == "A synthetic example of faster sorting"
    bg = example["cards"][0]["slides"][1]["sentences"][0]["citations"][0]
    assert (bg["doc_kind"], bg["doc_title"]) == ("background", "Sorting algorithm")


def test_odd_concept_names_and_doi_forms():
    assert bundle.concept_id("π", None).startswith("slug:h-")
    assert bundle.concept_id("π", None) == bundle.concept_id("π", None)
    one = bundle.card_id({"doi": "10.1/abc"})
    assert one == bundle.card_id({"doi": "https://doi.org/10.1/ABC"}) == bundle.card_id({"doi": "doi:10.1/abc"})


def test_word_cap_tolerance_matches_the_trim(example):
    """A slide at exactly floor(cap × (1 + tolerance)) words passes; one more word fails."""
    limit = checks._limit(CAPS["result"], TOL)
    s0 = example["cards"][0]["slides"][3]["sentences"][0]

    def fill(n):
        def fn(b):
            b["cards"][0]["slides"][3]["sentences"] = [{**s0, "text": " ".join(["w"] * n)}]
        return fn
    assert _mutate(example, fill(limit)) == []
    assert any("result has" in e for e in _mutate(example, fill(limit + 1)))


# ---------------------------------------------------------------------------------------------
# Local only: every kept card from the V7 eval runs (gitignored outputs; skipped in CI).
# Prints counts only: the outputs hold paper text and generated cards.
# ---------------------------------------------------------------------------------------------
V7_RUNS = [config.ROOT / "eval" / "out" / n for n in ("v7_dev.json", "v7_held_out.json")]
BG_TITLE = re.compile(r"^BACKGROUND: (.+) \(Wikipedia: (.+)\)$")


@pytest.mark.skipif(not any(p.exists() for p in V7_RUNS), reason="V7 eval outputs not present (local only)")
def test_real_v7_cards_validate(capsys):
    cards, kept = [], 0
    for path in V7_RUNS:
        if not path.exists():
            continue
        for pid, r in json.loads(path.read_text(encoding="utf-8")).items():
            a = next((a for a in r.get("attempts", []) if (a.get("outcome") or {}).get("passed")), None)
            if not a:
                continue
            kept += 1
            inp = r["input"]
            titles = [d["title"] for d in inp["docs"]]
            concepts = [{"name": m.group(1), "wikipedia_title": m.group(2)}
                        for m in map(BG_TITLE.match, titles) if m]
            urls = [bundle.wikipedia_url(m.group(2)) if (m := BG_TITLE.match(t)) else "https://example.org/doc"
                    for t in titles]
            cards.append(bundle.build_card(
                parsed=a["parsed"], kinds=inp["kinds"], doc_urls=urls,
                paper={"title": "eval paper", "authors": [], "venue": "", "year": None,
                       "openalex_id": f"W{abs(hash((path.name, pid)))}", "url": "https://example.org/paper"},
                pick={"group": inp["tags"].get("field") or "AI and ML", "lane": "fresh", "why_kind": "expert",
                      "why_reason": "eval"},
                evidence_level=inp["tags"]["evidence"], concepts=concepts, statuses=inp.get("statuses", {}),
                stats=a.get("stats", {}), rewritten=a.get("rewrite_version", 0) > 0 and a is not r["attempts"][0],
                gate_model=CC["gate_model"], hook_model=CC["hook_model"], prompt_version="card_v7",
                created=date(2026, 12, 7)))
    errors = check(bundle.make_bundle(cards, date(2026, 12, 7)))
    with capsys.disabled():
        print(f"\n[local] V7 kept cards checked: {kept}; problems: {len(errors)}")
        for e in errors:                                 # check_bundle's messages are paths and rules only
            print("  ", e[:200])
    assert kept and errors == []
