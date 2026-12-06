"""Faithfulness check, uncited-sentence rule and quality gate (requirements §8 step 12, §12).

Order for one card:
1. Span check: each cited sentence against its own cited passages.
2. Uncited-sentence rule: checked against its slide's citations; takes them if they support it,
   else deleted (DECISIONS 2026-12-05, alignment review).
3. Quality gate (#40): hard-fails only on what blocks understanding: (a) the hook isn't readable
   before the card, including any undefined term or notation in the headline or line; (b) the card
   doesn't convey what was found and why it matters. Word caps are hard (checked in code). Other
   undefined terms in the body are rewrite hints: the rewrite cuts or replaces them with plain
   words, and only the concepts the result needs are explained. Their count is logged.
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

You get the paper's metadata and abstract, so you know what it found, and the card. For this reader:
hook_readable: can the reader follow the hook (headline and line) before reading the rest of \
the card: no symbols, units or terms they would need defined?
understood: after reading only this card, would the reader get what the paper found and why it \
matters? A correct card the reader can't follow is a no.
undefined_terms: every technical term or notation in the card that this reader would need \
defined and that the card does not define where it first appears (concepts marked skip need no \
definition; reminder concepts need a clause), with the slide it appears on. These are hints for \
a rewrite, not verdicts."""
_VERDICT = _obj({"reason": STR, "verdict": {"type": "string", "enum": ["yes", "no"]}})
GATE_SCHEMA = _obj({
    "hook_readable": _VERDICT,
    "understood": _VERDICT,
    "undefined_terms": {"type": "array", "items": _obj(
        {"term": STR, "slide": {"type": "string", "enum": ["headline", "line", "idea", "how", "result", "doors"]},
         "reason": STR})}})
HOOK_SLIDES = ("headline", "line")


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


def gate(ask: Ask, shown_card: str, profile: str, statuses: str, stats: Counter, paper: str = "") -> dict:
    """paper: the paper's metadata and abstract, so the gate knows what was found (check b)."""
    r = ask(GATE_SYSTEM.format(profile=profile, statuses=statuses),
            (f"{paper}\n\n" if paper else "") + f"CARD\n{shown_card}", GATE_SCHEMA)
    terms = r.get("undefined_terms") or []
    hook_terms = [t for t in terms if t["slide"] in HOOK_SLIDES]
    hook_ok = r["hook_readable"]["verdict"] == "yes" and not hook_terms      # (a)
    understood = r["understood"]["verdict"] == "yes"                         # (b)
    stats["gate_hook_fail"] += not hook_ok
    stats["gate_understood_fail"] += not understood
    stats["gate_hook_terms"] += len(hook_terms)
    stats["gate_body_terms"] += len(terms) - len(hook_terms)
    return {"hook_readable": hook_ok, "hook_reason": r["hook_readable"]["reason"],
            "hook_verdict": r["hook_readable"]["verdict"], "understood": understood,
            "understood_reason": r["understood"]["reason"], "undefined_terms": terms,
            "body_terms": len(terms) - len(hook_terms), "passed": hook_ok and understood}


def cap_overflows(card: dict, caps: dict) -> list[str]:
    """Word caps are hard (#40): a slide over its cap fails the gate. caps: {slide: words}."""
    text = {"headline": card["hook"]["headline"], "line": card["hook"]["line"],
            "idea": card["idea"], "how": card["how"], "result": card["result"]}
    return [f"{k} {len(text[k].split())}/{cap} words" for k, cap in caps.items()
            if len(text[k].split()) > cap]


def faithfulness_problems(parsed: dict) -> list[dict]:
    """Sentences that fail the card: not supported, or not checked twice. Partial passes (T2)."""
    return [s for s in parsed["sentences"] if not s.get("deleted")
            and s.get("verdict") in ("not_supported", "not_checked")]


def outcome(parsed: dict, gate_result: dict | None, overflows: list[str] | None = None) -> dict:
    """reasons: what failed the card. hints: body terms to cut or replace (never fail the card)."""
    problems = faithfulness_problems(parsed)
    overflows = overflows or []
    reasons = [f"Missing or emptied fields: {', '.join(parsed['missing'])}."] if parsed["missing"] else []
    reasons += [f"[{s['field']}] \"{s['text']}\": {s['verdict']} ({s['reason']})" for s in problems]
    g = gate_result or {}
    if gate_result and not g["hook_readable"]:
        reasons.append(f"[hook] not readable before the card: {g['hook_reason']}")
    for t in g.get("undefined_terms", []):
        if t["slide"] in HOOK_SLIDES:
            reasons.append(f"[{t['slide']}] undefined term or notation in the hook \"{t['term']}\": {t['reason']}")
    if gate_result and not g["understood"]:
        reasons.append(f"[card] the reader wouldn't get what was found and why: {g['understood_reason']}")
    reasons += [f"[{o.split(' ')[0]}] over the word cap: {o}" for o in overflows]
    hints = [f"[{t['slide']}] \"{t['term']}\": {t['reason']}" for t in g.get("undefined_terms", [])
             if t["slide"] not in HOOK_SLIDES]
    faithful = not parsed["missing"] and not problems
    gate_passed = bool(gate_result and g["passed"]) and not overflows
    return {"faithful": faithful, "gate_passed": gate_passed, "overflows": overflows,
            "passed": faithful and gate_passed, "reasons": reasons, "hints": hints}


def rewrite_turns(original_text: str, reasons: list[str], hints: list[str] | None = None,
                  caps: dict | None = None) -> list[dict]:
    """The rewrite request (#40): fix the failures; cut or replace unneeded terms with plain words;
    explain only the concepts the result needs, within the word caps."""
    msg = "The card failed these checks:\n" + "\n".join(f"- {r}" for r in reasons)
    if hints:
        msg += ("\n\nTerms the reader would need defined:\n" + "\n".join(f"- {h}" for h in hints) +
                "\nDon't explain these: cut each one the result doesn't need, or replace it with plain "
                "words (names of baselines and models, notation, quantities the result doesn't need; "
                "for example \"a model that predicts the correction\", not its name). Explain only the "
                "concepts the result needs, usually 2-3, on their slides.")
    if caps:
        msg += "\n\nWord caps are hard: " + ", ".join(f"{k} {v}" for k, v in caps.items()) + " words."
    msg += ("\n\nRewrite the whole card in the same labelled-line format. Every sentence must be "
            "supported by the documents and cited, and the hook must be readable before the card.")
    return [{"role": "assistant", "content": original_text}, {"role": "user", "content": msg}]
