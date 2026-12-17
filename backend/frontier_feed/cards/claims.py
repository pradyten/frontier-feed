"""Claims vs evidence and stated limitations (requirements §8 step 12, §11; #38).

With the full text in hand, the gate asks one more question per card: are the paper's headline
claims (abstract, introduction) in proportion to its own results? And it makes the limits slide
carry the limitations the paper itself states (DECISIONS 2026-12-06: v7 deletes what it can't
cite, so stated limitations went missing).

Flow for one card (the card stage wires it; round 4 of the night, plan §1):
1. `build_request`: one Message Batches request (`prompts/claims_v1.txt`, structured output) on
   the paper document the card was written from (abstract + key sections), the paper's
   limitations section when key_sections didn't pick it, and the card's limits slide.
2. `parse_answer` + `assess`: every quote the model gives is located verbatim in the paper text
   in code (`locate`); claims, notes and limitations whose quotes aren't found are discarded. The
   paper's verdict is its worst located claim's gap score against config thresholds:
   supported / overstated / clearly_overstated, or unclear when no claim could be scored.
3. `apply`: the note (overstated only) and the stated limitations the card lacks become sentences
   of the limits slide (field "LIMITS"), each with char-location citations built from its quotes,
   within the word budget. Run after the span check and the uncited rule.
4. `span_items` / `apply_span` (batch) or `span_check_added` (sync): the checker model checks each
   added sentence against its own quotes, as for every other card sentence. A failing one is
   deleted, never shipped.
5. `decide`: keep / downgrade (note + ranking penalty) / drop, and what the bundle records.

Structured outputs can't be combined with the Citations API, so citations here come from quotes
located in code: a quote that isn't in the paper verbatim never becomes a citation.
Counts only are logged; never paper or card text.
"""

from __future__ import annotations

import json
from collections import Counter

from .. import triage
from ..config import PROMPTS
from . import checks

STR = {"type": "string"}
_obj = checks._obj
FIELD = "LIMITS"                       # added sentences; shown on the result ("limits") slide
ROLES = ("claims_note", "limitation")
VERDICTS = ("supported", "overstated", "clearly_overstated", "unclear")
MIN_QUOTE = 12                         # characters; shorter "quotes" match almost anywhere

SCHEMA = _obj({
    "claims": {"type": "array", "items": _obj({
        "claim": STR, "claim_quote": STR,
        "status": {"type": "string", "enum": ["scored", "unclear"]},
        "gap": {"type": "integer", "enum": [0, 1, 2, 3]},
        "missing_evidence": STR,
        "evidence_quotes": {"type": "array", "items": STR}})},
    "limitations": {"type": "array", "items": _obj({
        "sentence": STR, "quotes": {"type": "array", "items": STR}, "on_card": {"type": "boolean"}})},
    "note": STR,
})


# ---- request -------------------------------------------------------------------------------
def system_prompt(cfg: dict) -> str:
    return (PROMPTS / cfg["claims"]["prompt"]).read_text(encoding="utf-8")


def limits_slide(parsed: dict) -> list[str]:
    """The card's result slide as the writer left it (deleted sentences left out)."""
    return [s["text"] for s in parsed["sentences"] if s["field"] == "RESULT" and not s.get("deleted")]


def user_message(paper_text: str, limits_text: str, slide: list[str]) -> str:
    """No title or authors: the check judges the text, not the paper's reputation."""
    card = "\n".join(f"- {t}" for t in slide) or "(empty)"
    return (f"PAPER TEXT (abstract and key sections)\n{paper_text}\n\n"
            f"LIMITATIONS SECTION\n{limits_text or '(none found apart from the text above)'}\n\n"
            f"THE CARD'S LIMITS SLIDE (\"what it shows, and its limits\")\n{card}")


def build_request(custom_id: str, cfg: dict, paper_text: str, limits_text: str, parsed: dict) -> dict:
    c = cfg["claims"]
    return {"custom_id": custom_id, "params": {
        "model": c["model"], "max_tokens": c["max_tokens"], "system": system_prompt(cfg),
        "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": c["effort"]},
        "messages": [{"role": "user", "content": user_message(paper_text, limits_text, limits_slide(parsed))}]}}


def parse_answer(text: str) -> dict:
    d = json.loads(text)
    for c in d["claims"]:
        if c["status"] not in ("scored", "unclear") or c["gap"] not in (0, 1, 2, 3):
            raise ValueError("claim outside the schema")
    for x in d["limitations"]:
        bool(x["on_card"]), list(x["quotes"]), str(x["sentence"])
    str(d["note"])
    return d


def submit(client, requests: list[dict]) -> str:
    """Through the night's BatchOnlyClient: Message Batches only, never the regular API."""
    return triage.submit(client, requests)


def read_results(client, batch_id: str, cfg: dict) -> tuple[dict[str, dict | None], float, Counter]:
    """{custom_id: answer | None (errored or unparsable)}, the batch's cost, counts."""
    out, usd, st = {}, 0.0, Counter()
    for cid, text, usage, err in triage.stream_results(client, batch_id):
        usd += triage.cost(usage, cfg["claims"]["model"], cfg)
        ans = None
        if text and not err:
            try:
                ans = parse_answer(text)
            except (ValueError, KeyError, TypeError):
                st["claims_unparsable"] += 1
        else:
            st[f"claims_errored:{err or 'empty'}"] += 1
        out[cid] = ans
    return out, usd, st


# ---- quotes -> citations ----------------------------------------------------------------------
_TRANS = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-",
          "\u2212": "-", "\u00a0": " ", "\u2009": " ", "\u202f": " ", "\ufb01": "fi", "\ufb02": "fl"}


def _norm(text: str) -> tuple[str, list[int]]:
    """Whitespace collapsed, typographic quotes/dashes/ligatures made plain; with the original
    index of every normalised character."""
    chars, idx, space = [], [], False
    for i, ch in enumerate(text):
        rep = _TRANS.get(ch, ch)
        if rep.isspace():
            if space or not chars:
                continue
            rep, space = " ", True
        else:
            space = False
        for r in rep:
            chars.append(r)
            idx.append(i)
    return "".join(chars), idx


def locate(quote: str, texts: list[str]) -> tuple[int, int, int] | None:
    """(text number, start, end) of the quote in the original text, or None if it isn't there
    verbatim (up to whitespace and typography)."""
    q, _ = _norm(quote.strip().strip("\"'\u201c\u201d\u2018\u2019").strip())
    q = q.strip()
    if len(q) < MIN_QUOTE:
        return None
    for n, text in enumerate(texts):
        if not text:
            continue
        t, idx = _norm(text)
        pos = t.find(q)
        if pos >= 0:
            return n, idx[pos], idx[pos + len(q) - 1] + 1
    return None


class Located:
    """Turns quotes into Citations-API-shaped char_location citations (the shape `bundle` reads).
    The paper document is the card's document 0; the limitations section, when the card's
    documents don't hold it, becomes one extra paper document after them."""

    def __init__(self, paper_text: str, limits_text: str, n_docs: int, title: str, stats: Counter):
        self.texts, self.n_docs, self.stats = [paper_text, limits_text], n_docs, stats
        self.title = f"PAPER: {title}".strip()
        self.uses_limits_doc = False

    def cite(self, quote: str) -> dict | None:
        hit = locate(quote, self.texts)
        if hit is None:
            self.stats["claims_quote_missing"] += 1
            return None
        self.stats["claims_quote_found"] += 1
        n, start, end = hit
        if n == 1:
            self.uses_limits_doc = True
        return {"type": "char_location", "cited_text": self.texts[n][start:end],
                "document_index": 0 if n == 0 else self.n_docs, "document_title": self.title,
                "start_char_index": start, "end_char_index": end, "file_id": None}

    def cite_all(self, quotes: list[str]) -> list[dict]:
        out, seen = [], set()
        for q in quotes:
            c = self.cite(q)
            if c and (c["document_index"], c["start_char_index"], c["end_char_index"]) not in seen:
                seen.add((c["document_index"], c["start_char_index"], c["end_char_index"]))
                out.append(c)
        return out


# ---- verdict -------------------------------------------------------------------------------------
def _words(s: str) -> int:
    return len(s.split())


def unclear(reason: str) -> dict:
    """The result for a paper the check can't judge (no results found, or the call failed)."""
    return {"verdict": "unclear", "max_gap": None, "claims_scored": 0, "claims_unclear": 0,
            "note": None, "limitations": [], "uses_limits_doc": False, "reason": reason}


def assess(answer: dict, paper_text: str, limits_text: str, n_docs: int, title: str, cfg: dict,
           stats: Counter) -> dict:
    """The verdict from the model's answer and the thresholds in config, with every note and
    limitation cited by located quotes. No model call."""
    c = cfg["claims"]
    loc = Located(paper_text, limits_text, n_docs, title, stats)
    scored = []
    for cl in answer.get("claims", []):
        if cl["status"] != "scored":
            stats["claims_claim_unclear"] += 1
            continue
        claim_cite = loc.cite(cl["claim_quote"])
        if claim_cite is None:                  # a claim the paper doesn't make verbatim isn't scored
            stats["claims_claim_unlocated"] += 1
            continue
        scored.append((cl["gap"], claim_cite, cl))
    stats["claims_claim_scored"] += len(scored)
    if not scored:
        r = unclear("no claim could be scored")
        r["claims_unclear"] = len(answer.get("claims", []))
    else:
        gap, claim_cite, worst = max(scored, key=lambda x: x[0])
        verdict = ("clearly_overstated" if gap >= c["drop_at"] else
                   "overstated" if gap >= c["overstated_at"] else "supported")
        r = {"verdict": verdict, "max_gap": gap, "claims_scored": len(scored),
             "claims_unclear": len(answer.get("claims", [])) - len(scored), "note": None,
             "limitations": [], "reason": ""}
        if verdict == "overstated":
            text = " ".join((answer.get("note") or "").split())
            evidence = loc.cite_all(worst.get("evidence_quotes") or [])
            if not text:
                r["reason"] = "no note written"
            elif _words(text) > c["note_max_words"]:
                r["reason"] = "note over its word cap"
            elif not evidence:
                r["reason"] = "no evidence quote found in the paper"
            else:
                r["note"] = {"text": text, "citations": [claim_cite] + evidence}
            stats["claims_note_ok" if r["note"] else "claims_note_unusable"] += 1
    lims = []
    for x in answer.get("limitations", []):
        cites = loc.cite_all(x.get("quotes") or [])
        text = " ".join((x.get("sentence") or "").split())
        if not cites or not text:
            stats["claims_limitation_unlocated"] += 1
            continue
        lims.append({"text": text, "citations": cites, "on_card": bool(x["on_card"])})
    r["limitations"] = lims
    r["uses_limits_doc"] = loc.uses_limits_doc
    stats[f"claims_verdict:{r['verdict']}"] += 1
    stats["claims_limitations_stated"] += len(lims)
    return r


# ---- the limits slide ------------------------------------------------------------------------------
def apply(parsed: dict, result: dict, cfg: dict, stats: Counter) -> None:
    """Add the note (first) and the stated limitations the card lacks (most important first) to
    the limits slide, within the word budget. Their verdicts come from the span check that follows.
    Must run after the card's span check and uncited rule (they don't know the LIMITS field)."""
    if any("verdict" not in s for s in parsed["sentences"] if s["field"] != FIELD):
        raise ValueError("run the span check and the uncited rule before claims.apply")
    c = cfg["claims"]
    budget, added = c["added_words_max"], []
    if result.get("note"):
        added.append(("claims_note", result["note"]))
        budget -= _words(result["note"]["text"])
    n = 0
    for lim in result.get("limitations", []):
        if lim["on_card"] or n >= c["max_limitations"]:
            continue
        w = _words(lim["text"])
        if w > c["limitation_max_words"] or w > budget:
            stats["claims_limitation_no_room"] += 1
            continue
        added.append(("limitation", lim))
        budget -= w
        n += 1
    for role, item in added:
        parsed["sentences"].append({"field": FIELD, "text": item["text"], "citations": item["citations"],
                                    "role": role, "added_by": "claims"})
    stats["claims_sentences_added"] += len(added)


def _added(parsed: dict) -> dict[int, dict]:
    return {i: s for i, s in enumerate(parsed["sentences"]) if s["field"] == FIELD and not s.get("deleted")}


def span_items(parsed: dict, kinds: list[str]) -> dict[int, str]:
    """The span-check items for the added sentences, in the checks module's format. kinds: the
    card's document kinds after `extend_docs` (a limitations citation points past the card's docs)."""
    return {i: f"ITEM {i}\nSENTENCE: {s['text']}\nPASSAGES:\n{checks._passages(s['citations'], kinds)}"
            for i, s in _added(parsed).items() if "verdict" not in s}


def span_request(custom_id: str, items: dict[int, str], cfg: dict) -> dict:
    """The added sentences' span check as one Message Batches request (checker model)."""
    return {"custom_id": custom_id, "params": {
        "model": cfg["cards"]["checker_model"], "max_tokens": 8000, "system": checks.SPAN_SYSTEM,
        "output_config": {"format": {"type": "json_schema", "schema": checks.SPAN_SCHEMA}, "effort": "low"},
        "messages": [{"role": "user", "content": "\n\n".join(t for _, t in sorted(items.items()))}]}}


def span_answer(text: str) -> dict[int, dict]:
    return {v["index"]: v for v in json.loads(text).get("items", [])}


def apply_span(parsed: dict, items: dict[int, str], got: dict[int, dict], stats: Counter) -> None:
    """Supported or partial: kept with its verdict. Not supported or unchecked: deleted."""
    for i in items:
        s, v = parsed["sentences"][i], got.get(i)
        if v and v.get("verdict") in ("supported", "partial"):
            s["verdict"], s["reason"] = v["verdict"], v.get("reason", "")
            stats[f"claims_span_{v['verdict']}"] += 1
        else:
            s.update(deleted=True, verdict=(v or {}).get("verdict", "not_checked"),
                     reason=(v or {}).get("reason", "missing from the checker's answer"))
            stats["claims_span_failed"] += 1


def span_check_added(ask: checks.Ask, parsed: dict, kinds: list[str], stats: Counter) -> None:
    """The sync form (eval, or a near-deadline run): the same checker prompt as the span check."""
    items = span_items(parsed, kinds)
    got = checks._ask_items(ask, checks.SPAN_SYSTEM, checks.SPAN_SCHEMA, items, stats, "claims_span") if items else {}
    apply_span(parsed, items, got, stats)


# ---- decision ----------------------------------------------------------------------------------------
def decide(parsed: dict, result: dict, cfg: dict, stats: Counter) -> dict:
    """keep / downgrade / drop, and what the bundle records (`bundle.build_card(claims=...)`).

    clearly overstated -> drop. overstated -> downgrade with the note; if the note didn't survive
    (unusable, or failed its span check) -> `on_note_failure` (drop, or downgrade without a note).
    supported / unclear -> keep."""
    c = cfg["claims"]
    shown = {s.get("role"): s for s in parsed["sentences"] if s["field"] == FIELD and not s.get("deleted")}
    note = shown.get("claims_note")
    v = result["verdict"]
    if v == "clearly_overstated":
        action = "drop"
    elif v == "overstated":
        action = "downgrade" if note or c["on_note_failure"] == "downgrade" else "drop"
    else:
        action = "keep"
    lims = result.get("limitations", [])
    added_ok = sum(1 for s in parsed["sentences"] if s["field"] == FIELD and s.get("role") == "limitation"
                   and not s.get("deleted"))
    on_card = sum(1 for x in lims if x["on_card"])
    stats[f"claims_action:{action}"] += 1
    return {"action": action, "verdict": v, "downgrade": action == "downgrade",
            "note": note["text"] if note else None, "penalty": c["downgrade_penalty"] if action == "downgrade" else 0.0,
            "limitations_stated": len(lims), "limitations_on_card": on_card,
            "limitations_added": added_ok, "limitations_shown": on_card + added_ok}


def result_caps(caps: dict, parsed: dict, cfg: dict) -> dict:
    """Word caps for the trim once sentences were added: the writer's result text gets the result
    cap minus the added words (never below `min_result_words`), so the whole slide still fits.
    The trim (`checks.trim_slides`) only shortens the writer's sentences, never the added ones."""
    added = sum(_words(s["text"]) for s in parsed["sentences"] if s["field"] == FIELD and not s.get("deleted"))
    return {**caps, "result": max(cfg["claims"]["min_result_words"], caps["result"] - added)}


def extend_docs(kinds: list[str], doc_urls: list, result: dict, paper_url: str | None) -> tuple[list, list]:
    """kinds / doc_urls for the bundle: plus the limitations document when a citation uses it."""
    if result.get("uses_limits_doc"):
        return kinds + ["paper"], doc_urls + [paper_url]
    return kinds, doc_urls
