"""The example bundle for the phone (M1b) and the contract test: synthetic text only.

The papers, documents and card text below are invented for this fixture. No paper text and no
generated card is committed (CLAUDE.md, privacy). The cards still go through the real V7 path:
labelled-line text with Citations-API blocks → `parse.parse` → `checks.span_check` and
`checks.uncited_rule` (with scripted checker answers) → `bundle.build_card`.

Regenerate: python -m frontier_feed.bundle_example  (writes schemas/examples/bundle.example.json)
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date

from . import bundle
from .cards import checks, claims, parse
from .config import load as load_config
from .config import ROOT

OUT = ROOT / "schemas" / "examples" / "bundle.example.json"
RUN_DATE = date(2026, 12, 7)

# Synthetic source documents, one list per card: (kind, title, url, text).
DOCS_A = [
    ("paper", "PAPER: A synthetic example of faster sorting", "https://example.org/paper/sorting",
     "ABSTRACT\nThis synthetic paper sorts lists in fewer comparisons. A bound unchanged since 1984 is "
     "improved. The method splits each list into blocks that are merged in pairs. On large inputs the "
     "method runs twice as fast. Small inputs show no gain."),
    ("metadata", "PAPER METADATA", "https://example.org/paper/sorting",
     "Title: A synthetic example of faster sorting\nAuthors: A. Author, B. Author\nFirst posted: 2026-12-01"),
    ("background", "BACKGROUND: Sorting algorithm (Wikipedia: Sorting algorithm)",
     bundle.wikipedia_url("Sorting algorithm"),
     "A sorting algorithm puts the elements of a list into an order."),
]
CARD_A = [  # (text, [(doc index, cited text)])
    ("HEADLINE: ", []), ("Sorting gets a step faster.", [(0, "This synthetic paper sorts lists in fewer comparisons.")]),
    ("\nLINE: ", []), ("Large lists now finish in half the time.", [(0, "On large inputs the method runs twice as fast.")]),
    ("\nIDEA: ", []), ("A sorting algorithm puts a list in order.",
                       [(2, "A sorting algorithm puts the elements of a list into an order.")]),
    (" A limit on how fast that can go had stood since 1984.", [(0, "A bound unchanged since 1984 is improved.")]),
    (" That makes this a real change.", []),
    ("\nHOW: ", []), ("The list is cut into blocks, and blocks are merged two at a time.",
                      [(0, "The method splits each list into blocks that are merged in pairs.")]),
    ("\nRESULT: ", []), ("Large inputs run twice as fast.", [(0, "On large inputs the method runs twice as fast.")]),
    (" Small inputs gain nothing.", [(0, "Small inputs show no gain.")]),
    ("\nCONNECTS: merge sort ; lower bounds\nQUESTIONS: Is the new bound tight? | Does it help on GPUs?\n"
     "SOURCE: Synthetic example, 2026\nEXPLAINS: Sorting algorithm @ IDEA ; merging @ HOW", []),
]
SPAN_A = {"supported": [0, 1, 2, 3, 5, 6, 7]}
ATTACH_A = {4: True}                                  # "That makes this a real change." is framing

DOCS_B = [
    ("paper", "PAPER: A synthetic example of a quieter qubit", "https://example.org/paper/qubit",
     "ABSTRACT\nThis synthetic paper reports a qubit that keeps its state ten times longer. The qubit is "
     "shielded by a layer that absorbs stray heat. We conclude that the layer makes any qubit last ten times "
     "longer.\n\n[RESULTS]\nThe test used a single device. The layer was not tested above 20 millikelvin."),
    ("metadata", "PAPER METADATA", "https://example.org/paper/qubit",
     "Title: A synthetic example of a quieter qubit\nAuthors: C. Author, D. Author, E. Author, F. Author"
     "\nJournal reference: Synthetic Journal 1 (2026)"),
    ("commentary", "EXPERT COMMENTARY (Example Outlet)", "https://example.org/commentary/qubit",
     "Others will want to see the result repeated on more devices."),
]
CARD_B = [
    ("HEADLINE: ", []), ("A qubit that stays quiet ten times longer.",
                         [(0, "This synthetic paper reports a qubit that keeps its state ten times longer.")]),
    ("\nLINE: ", []), ("Longer-lived qubits mean longer calculations before errors creep in.",
                       [(0, "This synthetic paper reports a qubit that keeps its state ten times longer.")]),
    ("\nIDEA: ", []), ("Qubits lose their state when stray heat reaches them.",
                       [(0, "The qubit is shielded by a layer that absorbs stray heat.")]),
    ("\nHOW: ", []), ("A shielding layer soaks up the heat before it arrives.",
                      [(0, "The qubit is shielded by a layer that absorbs stray heat.")]),
    ("\nRESULT: ", []), ("The qubit kept its state ten times longer.",
                         [(0, "This synthetic paper reports a qubit that keeps its state ten times longer.")]),
    (" It was one device, and others want to see it repeated.",
     [(0, "The test used a single device."), (2, "Others will want to see the result repeated on more devices.")]),
    ("\nCONNECTS: quantum error correction\nQUESTIONS: Does it hold for many qubits?\n"
     "SOURCE: Synthetic Journal, 2026\nEXPLAINS: qubit @ IDEA", []),
]
SPAN_B = {"supported": [0, 1, 2, 3, 4], "partial": [5]}
ATTACH_B: dict[int, bool] = {}
# The claims check's answer for card B (#38), scripted: the conclusion generalises from one device
# (gap 2: overstated), and the paper states two limitations, one already on the card.
CLAIMS_B = {
    "claims": [{"claim": "The layer makes any qubit last longer.",
                "claim_quote": "We conclude that the layer makes any qubit last ten times longer.",
                "status": "scored", "gap": 2, "missing_evidence": "Tests on more than one device.",
                "evidence_quotes": ["The test used a single device."],
                "note": "The paper says the layer helps any qubit, but it was tested on one device."}],
    "limitations": [
        {"sentence": "Only one device was tested.", "quotes": ["The test used a single device."], "on_card": True},
        {"sentence": "The layer wasn't tried at warmer temperatures.",
         "quotes": ["The layer was not tested above 20 millikelvin."], "on_card": False}],
}
SPAN_CLAIMS_B = {"supported": [6, 7]}               # the added note and limitation


def _blocks(docs: list, parts: list) -> list[dict]:
    """Citations-API text blocks with char_location citations into the synthetic documents."""
    out = []
    for text, cites in parts:
        cs = []
        for i, cited in cites:
            body = docs[i][3]
            start = body.index(cited)
            cs.append({"type": "char_location", "cited_text": cited, "document_index": i,
                       "document_title": docs[i][1], "start_char_index": start,
                       "end_char_index": start + len(cited), "file_id": None})
        out.append({"type": "text", "text": text, "citations": cs})
    return out


def _scripted(span: dict, attach: dict):
    """A checker that answers from the script: the span check, then the uncited-sentence rule."""
    def ask(system, body, schema):
        idx = [int(line.split()[1]) for line in body.splitlines() if line.startswith("ITEM ")]
        if system == checks.SPAN_SYSTEM:
            verdict = {i: v for v, ids in span.items() for i in ids}
            return {"items": [{"index": i, "reason": "scripted", "verdict": verdict[i]} for i in idx]}
        return {"items": [{"index": i, "reason": "scripted", "supported": attach.get(i, False)} for i in idx]}
    return ask


def checked(docs: list, parts: list, span: dict, attach: dict) -> tuple[dict, Counter]:
    """parse + span check + uncited rule, as the card stage runs them."""
    parsed = parse.parse(_blocks(docs, parts))
    stats: Counter = Counter()
    ask = _scripted(span, attach)
    kinds = [d[0] for d in docs]
    checks.span_check(ask, parsed, kinds, stats)
    checks.uncited_rule(ask, parsed, kinds, stats)
    return parsed, stats


def claims_checked(parsed: dict, stats: Counter, docs: list, answer: dict, span: dict):
    """The claims check (#38) as the card stage runs it, with scripted model answers."""
    cfg = load_config()
    result = claims.assess(answer, docs[0][3], "", len(docs), docs[0][1].removeprefix("PAPER: "), cfg, stats)
    claims.apply(parsed, result, cfg, stats)
    kinds, urls = claims.extend_docs([d[0] for d in docs], [d[2] for d in docs], result, docs[0][2])
    claims.span_check_added(_scripted(span, {}), parsed, kinds, stats)
    return claims.decide(parsed, result, cfg, stats), kinds, urls


def example_bundle() -> dict:
    cfg_models = {"gate_model": "claude-haiku-5-5", "hook_model": "claude-opus-5-5"}
    pa, sa = checked(DOCS_A, CARD_A, SPAN_A, ATTACH_A)
    card_a = bundle.build_card(
        parsed=pa, kinds=[d[0] for d in DOCS_A], doc_urls=[d[2] for d in DOCS_A],
        paper={"title": "A synthetic example of faster sorting", "authors": ["A. Author", "B. Author"],
               "venue": "arXiv", "year": 2026, "arxiv_id": "2612.00001", "url": "https://example.org/paper/sorting"},
        pick={"group": "AI and ML", "subfield": "1703", "type": "paper", "lane": "fresh", "why_kind": "expert",
              "why_reason": "Covered by an example outlet", "criticism": None, "prior_score": 3.4,
              "topics": ["T00000"], "abstract_only": True,
              "expert_coverage": [{"outlet": "Example Outlet", "url": "https://example.org/commentary/sorting"}]},
        evidence_level="preprint", concepts=[{"name": "Sorting algorithm", "wikipedia_title": "Sorting algorithm"}],
        statuses={"Sorting algorithm": "full", "merging": "reminder"}, stats=sa, rewritten=False,
        prompt_version="card_v7", created=RUN_DATE, **cfg_models)
    pb, sb = checked(DOCS_B, CARD_B, SPAN_B, ATTACH_B)
    decision_b, kinds_b, urls_b = claims_checked(pb, sb, DOCS_B, CLAIMS_B, SPAN_CLAIMS_B)
    card_b = bundle.build_card(
        parsed=pb, kinds=kinds_b, doc_urls=urls_b,
        paper={"title": "A synthetic example of a quieter qubit",
               "authors": ["C. Author", "D. Author", "E. Author", "F. Author"], "venue": "Synthetic Journal",
               "year": 2026, "doi": "10.0000/synthetic.0001", "url": "https://example.org/paper/qubit"},
        pick={"group": "Quantum", "subfield": "3107", "type": "paper", "lane": "proven", "why_kind": "proven",
              "why_reason": "Cited widely in its first months", "criticism": "caveat", "prior_score": 4.1,
              "topics": ["T10682"], "abstract_only": False, "expert_coverage": []},
        evidence_level="peer-reviewed", concepts=[{"name": "qubit", "wikipedia_title": None}],
        statuses={"qubit": "skip"}, stats=sb, rewritten=True, prompt_version="card_v7", created=RUN_DATE,
        figure={"url": "https://example.org/figures/qubit.png", "caption": "A synthetic figure caption."},
        claims=decision_b, **cfg_models)
    return bundle.make_bundle([card_a, card_b], RUN_DATE)


def render() -> str:
    return json.dumps(example_bundle(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")
