"""Faithfulness check, uncited-sentence rule and quality gate (requirements §8 step 12, §12).

Order for one card:
1. Span check: each cited sentence against its own cited passages.
2. Uncited-sentence rule: checked against its slide's citations; takes them if they support it,
   else deleted (DECISIONS 2026-12-05, alignment review).
3. Quality gate: hook readable before the card; no undefined term or notation, the headline
   especially (DECISIONS 2026-12-04).
A failing card gets one rewrite with the reasons, then is dropped (the caller runs the rewrite).

Model calls go through `ask(system, body, schema) -> dict`, so the caller picks the model and
counts tokens, and tests can fake it. Items missing from a checker's answer are asked once more.
Counts only are logged; never card text.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Callable

from .parse import CHECKED, SLIDE

log = logging.getLogger(__name__)
Ask = Callable[[str, str, dict], dict]

STR = {"type": "string"}


def _obj(props: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


SPAN_SYSTEM = """You check sentences of a science card against the passages each one cites. For \
every item: "supported" if everything the sentence states is in its passages or follows directly \
from them; "partial" if part is supported and part is not; "not_supported" if its main claim is \
not in the passages. Judge only against the passages given for that sentence. Answer for every \
item, by its index."""
SPAN_SCHEMA = _obj({"items": {"type": "array", "items": _obj(
    {"index": {"type": "integer"}, "reason": STR,
     "verdict": {"type": "string", "enum": ["supported", "partial", "not_supported"]}})}})

ATTACH_SYSTEM = """A sentence of a science card has no citation of its own. You get the passages \
cited elsewhere on the same slide. supported = true if everything the sentence states is in those \
passages or follows directly from them (framing that adds no claim of its own counts as \
supported when the passages carry what it frames). Answer for every item, by its index."""
ATTACH_SCHEMA = _obj({"items": {"type": "array", "items": _obj(
    {"index": {"type": "integer"}, "reason": STR, "supported": {"type": "boolean"}})}})

GATE_SYSTEM = """You are the quality gate for cards in a personal science feed. Each card \
explains one paper in five short slides that the reader swipes through on a phone: a hook \
(headline and one line), the idea, how it works, what it shows and its limits, and where it leads.

THE READER
{profile}

CONCEPT STATUS (full = explained in full on first use; reminder = a one-clause reminder is \
enough; skip = the reader knows it)
{statuses}

Two checks, for this reader:
hook_readable: can the reader follow the hook (headline and line) before reading the rest of \
the card: no symbols, units or terms they would need defined?
undefined_terms: every technical term or notation the card uses that this reader would need \
defined and that the card does not define where it first appears (concepts marked skip need no \
definition; reminder concepts need a clause). List each with the slide it appears on; the \
headline matters most. An empty list means the card passes."""
GATE_SCHEMA = _obj({
    "hook_readable": _obj({"reason": STR, "verdict": {"type": "string", "enum": ["yes", "no"]}}),
    "undefined_terms": {"type": "array", "items": _obj(
        {"term": STR, "slide": {"type": "string", "enum": ["headline", "line", "idea", "how", "result", "doors"]},
         "reason": STR})}})


def _ask_items(ask: Ask, system: str, schema: dict, items: dict[int, str], stats: Counter,
               key: str) -> dict[int, dict]:
    """Ask about every item; re-ask once for items missing from the answer."""
    got: dict[int, dict] = {}
    for attempt in range(2):
        todo = {i: t for i, t in items.items() if i not in got}
        if not todo:
            break
        if attempt:
            stats[f"{key}_retried_items"] += len(todo)
        body = "\n\n".join(t for _, t in sorted(todo.items()))
        for v in ask(system, body, schema).get("items", []):
            if v.get("index") in todo:
                got[v["index"]] = v
    stats[f"{key}_missing_after_retry"] += len(set(items) - set(got))
    return got


def _passages(cites: list, kinds: list) -> str:
    return "\n".join(f"- ({kinds[c['document_index']]}) {c['cited_text'].strip()}" for c in cites)


def span_check(ask: Ask, parsed: dict, kinds: list, stats: Counter) -> None:
    sents = parsed["sentences"]
    items = {i: f"ITEM {i}\nSENTENCE: {s['text']}\nPASSAGES:\n{_passages(s['citations'], kinds)}"
             for i, s in enumerate(sents) if s["citations"]}
    got = _ask_items(ask, SPAN_SYSTEM, SPAN_SCHEMA, items, stats, "span") if items else {}
    for i in items:
        v = got.get(i, {"verdict": "not_checked", "reason": "missing from the checker's answer twice"})
        sents[i]["verdict"], sents[i]["reason"] = v["verdict"], v["reason"]
        stats[f"span_{v['verdict']}"] += 1


def uncited_rule(ask: Ask, parsed: dict, kinds: list, stats: Counter) -> None:
    sents = parsed["sentences"]
    by_slide: dict[str, list] = {}
    for s in sents:
        if s["citations"]:
            seen = {c["cited_text"] for c in by_slide.get(SLIDE[s["field"]], [])}
            by_slide.setdefault(SLIDE[s["field"]], []).extend(
                c for c in s["citations"] if c["cited_text"] not in seen)
    uncited = {i: s for i, s in enumerate(sents) if not s["citations"]}
    stats["uncited"] += len(uncited)
    items = {}
    for i, s in uncited.items():
        slide_cites = by_slide.get(SLIDE[s["field"]], [])
        if not slide_cites:
            s.update(deleted=True, verdict="deleted", reason="no citations on its slide")
            stats["uncited_deleted"] += 1
            continue
        items[i] = f"ITEM {i}\nSENTENCE: {s['text']}\nPASSAGES ON THE SLIDE:\n{_passages(slide_cites, kinds)}"
    got = _ask_items(ask, ATTACH_SYSTEM, ATTACH_SCHEMA, items, stats, "uncited") if items else {}
    for i in items:
        s, v = sents[i], got.get(i)
        if v and v["supported"]:
            s.update(citations=list(by_slide[SLIDE[s["field"]]]), inherited=True,
                     verdict="supported", reason=v["reason"])
            stats["uncited_attached"] += 1
        else:
            s.update(deleted=True, verdict="deleted",
                     reason=v["reason"] if v else "missing from the checker's answer twice")
            stats["uncited_deleted"] += 1
    # a checked field left with no sentence is missing (e.g. a deleted headline)
    for f in CHECKED:
        if parsed["fields"].get(f) and not any(s["field"] == f and not s.get("deleted") for s in sents):
            if f not in parsed["missing"]:
                parsed["missing"].append(f)
                stats["field_emptied_by_rule"] += 1


def gate(ask: Ask, shown_card: str, profile: str, statuses: str, stats: Counter) -> dict:
    r = ask(GATE_SYSTEM.format(profile=profile, statuses=statuses), f"CARD\n{shown_card}", GATE_SCHEMA)
    hook_ok = r["hook_readable"]["verdict"] == "yes"
    terms = r.get("undefined_terms") or []
    stats["gate_hook_fail"] += not hook_ok
    stats["gate_jargon_fail"] += bool(terms)
    stats["gate_headline_terms"] += sum(t["slide"] == "headline" for t in terms)
    return {"hook_readable": hook_ok, "hook_reason": r["hook_readable"]["reason"],
            "undefined_terms": terms, "passed": hook_ok and not terms}


def faithfulness_problems(parsed: dict) -> list[dict]:
    """Sentences that fail the card: not supported, or not checked twice. Partial passes (T2)."""
    return [s for s in parsed["sentences"] if not s.get("deleted")
            and s.get("verdict") in ("not_supported", "not_checked")]


def outcome(parsed: dict, gate_result: dict | None) -> dict:
    problems = faithfulness_problems(parsed)
    reasons = [f"Missing or emptied fields: {', '.join(parsed['missing'])}."] if parsed["missing"] else []
    reasons += [f"[{s['field']}] \"{s['text']}\": {s['verdict']} ({s['reason']})" for s in problems]
    if gate_result and not gate_result["hook_readable"]:
        reasons.append(f"[hook] not readable before the card: {gate_result['hook_reason']}")
    for t in (gate_result or {}).get("undefined_terms", []):
        reasons.append(f"[{t['slide']}] undefined term or notation \"{t['term']}\": {t['reason']}")
    faithful = not parsed["missing"] and not problems
    return {"faithful": faithful, "gate_passed": bool(gate_result and gate_result["passed"]),
            "passed": faithful and bool(gate_result and gate_result["passed"]), "reasons": reasons}


def rewrite_turns(original_text: str, reasons: list[str]) -> list[dict]:
    return [{"role": "assistant", "content": original_text},
            {"role": "user", "content": "The card failed these checks:\n" + "\n".join(f"- {r}" for r in reasons) +
             "\n\nRewrite the whole card in the same labelled-line format. Every sentence must be "
             "supported by the documents and cited; define every term the reader needs where it "
             "first appears, and keep the hook readable before the card."}]
