"""Claims vs evidence and stated limitations (requirements §8 step 12, §11; #38).

With the full text in hand, the gate asks one more question per card: are the paper's headline
claims (abstract, introduction) in proportion to its own results? And it makes the limits slide
carry the limitations the paper itself states (DECISIONS 2026-12-06: v7 deletes what it can't
cite, so stated limitations went missing).

Flow for one card. In the night, `Check` runs it as the card stage's claims hook
(`pipeline.ClaimsCheck`) on a card that passed the gate; its model calls are Message Batches
requests through the paper's replay cache (`rounds.Calls`), like every other card call:
1. `build_request`: one request (`prompts/claims_v1.txt`, structured output) on the paper document
   the card was written from (abstract + key sections), the paper's limitations section when
   key_sections didn't pick it, and the card's limits slide. Abstract-only papers get no request:
   there are no results to judge (verdict unclear, kept).
2. `parse_answer` + `assess`: every quote the model gives is located verbatim in the paper text
   in code (`locate`); claims, notes and limitations whose quotes aren't found are discarded. The
   paper's verdict is its worst located claim's gap score against config thresholds:
   supported / overstated / clearly_overstated, or unclear when no claim could be scored.
3. `apply`: the note (overstated only) and the stated limitations the card lacks become the limits
   block (field "LIMITS"): its own block on the limits slide, below the writer's result text, with
   its own word cap (`claims.limits_block_words`; owner's decision on #38). Each sentence carries
   char-location citations built from its quotes. The writer's result text is never trimmed to
   make room (the trim only reads the RESULT field). Run after the span check and the uncited rule.
4. `span_check_added`: the checker model checks each added sentence against its own quotes, as for
   every other card sentence (in the night, one more batch round). A failing one is deleted, never
   shipped.
5. `decide`: keep / downgrade (note + ranking penalty) / drop / retry / held, and what the bundle records.

Structured outputs can't be combined with the Citations API, so citations here come from quotes
located in code: a quote that isn't in the paper verbatim never becomes a citation.
Counts only are logged; never paper or card text.
"""

from __future__ import annotations

import json
import unicodedata
from collections import Counter

from .. import bundle
from ..config import PROMPTS
from . import checks
from .rounds import RequestFailed, text_of

STR = {"type": "string"}
_obj = checks._obj
FIELD = "LIMITS"                       # added sentences; shown on the result ("limits") slide
ROLES = ("claims_note", "limitation")
VERDICTS = ("supported", "overstated", "clearly_overstated", "unclear")
MIN_QUOTE_WORDS = 5                    # shorter "quotes" match too easily to anchor a citation

SCHEMA = _obj({
    "claims": {"type": "array", "items": _obj({
        "claim": STR, "claim_quote": STR,
        "status": {"type": "string", "enum": ["scored", "unclear"]},
        "gap": {"type": "integer", "enum": [0, 1, 2, 3]},
        "missing_evidence": STR,
        "evidence_quotes": {"type": "array", "items": STR},
        # the note is per claim, so the note shown is always the worst claim's own (#38 review)
        "note": STR})},
    "limitations": {"type": "array", "items": _obj({
        "sentence": STR, "quotes": {"type": "array", "items": STR}, "on_card": {"type": "boolean"}})},
})


# ---- request -------------------------------------------------------------------------------
def system_prompt(cfg: dict) -> str:
    return (PROMPTS / cfg["claims"]["prompt"]).read_text(encoding="utf-8")


def result_sentences(parsed: dict) -> list[str]:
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
        "messages": [{"role": "user", "content": user_message(paper_text, limits_text, result_sentences(parsed))}]}}


def parse_answer(text: str) -> dict:
    d = json.loads(text)
    for c in d["claims"]:
        if c["status"] not in ("scored", "unclear") or c["gap"] not in (0, 1, 2, 3):
            raise ValueError("claim outside the schema")
        if not isinstance(c["note"], str) or not isinstance(c["evidence_quotes"], list):
            raise ValueError("claim outside the schema")
    for x in d["limitations"]:
        if not (isinstance(x["on_card"], bool) and isinstance(x["quotes"], list) and isinstance(x["sentence"], str)):
            raise ValueError("limitation outside the schema")
    return d


# ---- quotes -> citations ----------------------------------------------------------------------
# Matching is case-sensitive and verbatim up to: Unicode compatibility forms (NFKC: ligatures,
# full-width and non-breaking characters), typographic quotes and dashes, invisible characters
# (soft hyphens, zero-width spaces), runs of whitespace, and words split by a hyphen at a line
# break ("compu-\ntation" = "computation"; PDF and LaTeX text has many).
_TRANS = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-",
          "\u2212": "-", "\u2010": "-", "\u2011": "-"}
_INVISIBLE = {"\u00ad", "\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"}


def _norm(text: str) -> tuple[str, list[int]]:
    """The normalised text, with the original index of every normalised character."""
    chars: list[str] = []
    idx: list[int] = []
    space = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in _INVISIBLE:
            i += 1
            continue
        # a hyphen that ends a line inside a word: drop it and the line break
        if ch in "-\u2010" and chars and chars[-1].isalpha():
            j = i + 1
            while j < n and text[j] in " \t\r":
                j += 1
            if j < n and text[j] == "\n":
                j += 1
                while j < n and text[j] in " \t\r":
                    j += 1
                if j < n and text[j].islower():
                    i = j
                    continue
        rep = unicodedata.normalize("NFKC", _TRANS.get(ch, ch))
        for r in _TRANS.get(rep, rep) if len(rep) == 1 else rep:
            if r.isspace():
                if space or not chars:
                    continue
                r, space = " ", True
            else:
                space = False
            chars.append(r)
            idx.append(i)
        i += 1
    while chars and chars[-1] == " ":
        chars.pop()
        idx.pop()
    return "".join(chars), idx


def locate(quote: str, texts: list[str]) -> tuple[int, int, int] | None:
    """(text number, start, end) of the quote in the original text, or None.

    None when the quote is shorter than MIN_QUOTE_WORDS words, isn't there verbatim (see the
    normalisation above; case counts), or is ambiguous. Ambiguity rule: a quote found more than
    once is kept only when every occurrence has the same original text (a claim repeated word for
    word in the abstract and the introduction); the first one is cited, so the passage the reader
    sees is the same whichever occurrence was meant. Otherwise it's rejected: which passage it
    rests on can't be told."""
    q, _ = _norm(quote.strip().strip("\"'\u201c\u201d\u2018\u2019").strip())
    if len(q.split()) < MIN_QUOTE_WORDS:
        return None
    hits = []
    for n, text in enumerate(texts):
        if not text:
            continue
        t, idx = _norm(text)
        pos = t.find(q)
        while pos >= 0:
            hits.append((n, idx[pos], idx[pos + len(q) - 1] + 1))
            pos = t.find(q, pos + 1)
    if not hits:
        return None
    first = texts[hits[0][0]][hits[0][1]:hits[0][2]]
    if any(texts[n][a:b] != first for n, a, b in hits[1:]):
        return None
    return hits[0]


LIMITS_DOC_LABEL = "PAPER LIMITATIONS SECTION: "   # bundle.doc_title shows "<title> (limitations section)"


class Located:
    """Turns quotes into Citations-API-shaped char_location citations (the shape `bundle` reads).

    The paper document is the card's document 0, and its offsets are the card's. The limitations
    section, when the card's documents don't hold it, becomes its own document after them (index
    n_docs), titled as the paper's limitations section: its start/end are offsets into that
    section's text, never into the paper document. On the phone only cited_text is shown."""

    def __init__(self, paper_text: str, limits_text: str, n_docs: int, title: str, stats: Counter):
        self.texts, self.n_docs, self.stats = [paper_text, limits_text], n_docs, stats
        self.titles = [f"PAPER: {title}".strip(), f"{LIMITS_DOC_LABEL}{title}".strip()]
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
                "document_index": 0 if n == 0 else self.n_docs, "document_title": self.titles[n],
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


def unclear(reason: str, failed: bool = False) -> dict:
    """The result for a paper the check can't judge. failed=True: the check itself failed (batch
    error, unparsable answer); `claims.on_check_failure` decides what happens to the card."""
    return {"verdict": "unclear", "max_gap": None, "claims_scored": 0, "claims_unclear": 0,
            "note": None, "limitations": [], "uses_limits_doc": False, "reason": reason, "failed": failed}


def assess(answer: dict, paper_text: str, limits_text: str, n_docs: int, title: str, cfg: dict,
           stats: Counter) -> dict:
    """The verdict from the model's answer and the thresholds in config, with every note and
    limitation cited by located quotes. No model call.

    - A claim is scored only when its own quote is located. If an unlocated claim was scored at or
      above `overstated_at` and no located claim reaches it, the verdict is unclear, never supported.
    - Dropping needs located evidence: a claim at `drop_at` is "clearly overstated" only when at
      least one of its evidence quotes is located; otherwise it counts as overstated (downgrade).
    - The note shown is the worst claim's own note (the model writes one per claim)."""
    c = cfg["claims"]
    loc = Located(paper_text, limits_text, n_docs, title, stats)
    scored, unlocated_high = [], False
    for cl in answer.get("claims", []):
        if cl["status"] != "scored":
            stats["claims_claim_unclear"] += 1
            continue
        claim_cite = loc.cite(cl["claim_quote"])
        if claim_cite is None:                  # a claim the paper doesn't make verbatim isn't scored
            stats["claims_claim_unlocated"] += 1
            unlocated_high |= cl["gap"] >= c["overstated_at"]
            continue
        scored.append((cl["gap"], claim_cite, cl, loc.cite_all(cl.get("evidence_quotes") or [])))
    stats["claims_claim_scored"] += len(scored)
    n_claims = len(answer.get("claims", []))
    gap = max((x[0] for x in scored), default=None)
    if gap is None or (gap < c["overstated_at"] and unlocated_high):
        r = unclear("no claim could be scored" if gap is None else "an overstated claim couldn't be located")
        r["claims_scored"], r["claims_unclear"] = len(scored), n_claims - len(scored)
        if gap is not None:
            stats["claims_unclear_unlocated_overclaim"] += 1
    else:
        # the worst claim; among equals, one whose evidence was located
        gap, claim_cite, worst, evidence = max(scored, key=lambda x: (x[0], bool(x[3])))
        verdict = "supported"
        if gap >= c["drop_at"] and evidence:
            verdict = "clearly_overstated"
        elif gap >= c["overstated_at"]:
            verdict = "overstated"
            if gap >= c["drop_at"]:
                stats["claims_drop_without_evidence"] += 1     # downgraded instead of dropped
        r = {"verdict": verdict, "max_gap": gap, "claims_scored": len(scored),
             "claims_unclear": n_claims - len(scored), "note": None, "limitations": [], "reason": "",
             "failed": False}
        if verdict == "overstated":
            text = " ".join((worst.get("note") or "").split())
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
    """Fill the limits block: the note (first) and the stated limitations the card lacks (most
    important first), within the block's own word cap. The writer's result text is untouched.
    The added sentences' verdicts come from the span check that follows. Must run after the card's span check and uncited rule (they don't know the LIMITS field)."""
    if any("verdict" not in s for s in parsed["sentences"] if s["field"] != FIELD):
        raise ValueError("run the span check and the uncited rule before claims.apply")
    c = cfg["claims"]
    budget, added = c["limits_block_words"], []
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
    """The added sentences' span check through an `ask`: the eval's synchronous one, or in the
    night the replay `ask` of `rounds.Calls` (Message Batches; a placeholder while unanswered)."""
    items = span_items(parsed, kinds)
    got = checks._ask_items(ask, checks.SPAN_SYSTEM, checks.SPAN_SCHEMA, items, stats, "claims_span") if items else {}
    apply_span(parsed, items, got, stats)


# ---- decision ----------------------------------------------------------------------------------------
ACTIONS = ("keep", "downgrade", "drop", "retry", "held")


def decide(parsed: dict, result: dict, cfg: dict, stats: Counter, at_publish: bool = False) -> dict:
    """What happens to the card, and what the bundle records (`bundle.build_card(claims=...)`).

    - clearly overstated (evidence located) -> drop.
    - overstated -> downgrade with the note. If the note didn't survive (unusable, or failed its
      span check): `on_note_failure` "downgrade" (default) keeps it downgraded with no note and the
      `unverified_claim` flag; "drop" drops it.
    - supported / unclear -> keep.
    - the check itself failed (batch error, truncated or unparsable answer): never shipped
      unchecked. "retry" until publish time (the card stage sends it again in its next collect);
      at publish (`at_publish=True`) `on_check_failure` decides: "hold" (default) keeps it back for
      the next night, "unclear" ships it as unclear, "drop" drops it.
    Only keep and downgrade are built into the bundle."""
    c = cfg["claims"]
    shown = {s.get("role"): s for s in parsed["sentences"] if s["field"] == FIELD and not s.get("deleted")}
    note = shown.get("claims_note")
    v = result["verdict"]
    unverified = False
    if result.get("failed"):
        action = "retry" if not at_publish else {"hold": "held", "unclear": "keep", "drop": "drop"}[c["on_check_failure"]]
    elif v == "clearly_overstated":
        action = "drop"
    elif v == "overstated":
        if note:
            action = "downgrade"
        elif c["on_note_failure"] == "downgrade":
            action, unverified = "downgrade", True
        else:
            action = "drop"
    else:
        action = "keep"
    lims = result.get("limitations", [])
    added_ok = sum(1 for s in parsed["sentences"] if s["field"] == FIELD and s.get("role") == "limitation"
                   and not s.get("deleted"))
    on_card = sum(1 for x in lims if x["on_card"])
    stats[f"claims_action:{action}"] += 1
    stats["claims_unverified_claim"] += unverified
    return {"action": action, "verdict": v, "downgrade": action == "downgrade", "unverified_claim": unverified,
            "note": note["text"] if note else None, "penalty": c["downgrade_penalty"] if action == "downgrade" else 0.0,
            "limitations_stated": len(lims), "limitations_on_card": on_card,
            "limitations_added": added_ok, "limitations_shown": on_card + added_ok}


def extend_docs(kinds: list[str], doc_urls: list, result: dict, paper_url: str | None) -> tuple[list, list]:
    """kinds / doc_urls for the bundle: plus the limitations document when a citation uses it."""
    if result.get("uses_limits_doc"):
        return kinds + ["paper"], doc_urls + [paper_url]
    return kinds, doc_urls


# ---- the night: the card stage's claims hook (pipeline.ClaimsCheck) ---------------------------------
class Check:
    """The claims check in the night's card rounds (`pipeline.ClaimsCheck`).

    Called on every pass for a card that passed the gate (the pass replays from the paper's cache,
    so it must give the same result for the same answers; it rebuilds the limits block each time).
    Rounds: the claims request (one round), then the added sentences' span check (one more round,
    only when something was added). Returns None while one of them is unanswered.

    A failed check (the request errored or expired after the stage's own `request_retries`, or the
    answer was truncated or unparsable) is never shipped unchecked (owner's decision on #38): the
    stored answer is forgotten and the request is sent again in the next round, up to
    `claims.max_retries` times a night; then, or at publish, `claims.on_check_failure` decides
    ("hold": the card waits for the next night with its paid card cached, and the check is asked
    afresh there). The retry count is kept in the paper's state (`requests.memo`).

    Added sentences whose span check isn't answered by publish are deleted (never shipped
    unverified): an overstated card then ships downgraded with `unverified_claim`, as when its note
    fails the check. A span-check request that fails is treated the same way.
    """

    name = "claims_v1"

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def check(self, requests, *, parsed: dict, kinds: list, doc_urls: list, paper: dict, key_text: str,
              stats: Counter, at_publish: bool, limits_text: str = "") -> dict | None:
        cfg, c = self.cfg, self.cfg["claims"]
        # a pass may call this twice on the same card (after a retry): start from the writer's card
        parsed["sentences"] = [s for s in parsed["sentences"] if s["field"] != FIELD]
        limits_text = (limits_text or "")[:int(c["limitations_max_chars"])]
        if not (key_text or "").strip():
            stats["claims_abstract_only"] += 1
            return self._outcome(decide(parsed, unclear("abstract only: no results to judge"), cfg, stats),
                                 kinds, doc_urls, None, paper)
        params = build_request("", cfg, key_text, limits_text, parsed)["params"]
        msg = requests.call(params)
        if msg is None:
            return None                                   # asked in the next round
        answer = self._answer(msg, stats)
        if answer is None:                                # the check itself failed
            requests.forget(params)
            memo = requests.memo
            memo["failures"] = int(memo.get("failures") or 0) + 1
            final = at_publish or memo["failures"] > int(c["max_retries"])
            d = decide(parsed, unclear("check failed", failed=True), cfg, stats, at_publish=final)
            if d["action"] == "retry":
                stats["claims_retried"] += 1
                return {"action": "retry"}
            memo["failures"] = 0                          # a held card starts afresh next night
            if d["action"] == "keep":                     # on_check_failure: unclear
                return self._outcome(d, kinds, doc_urls, None, paper)
            return {"action": d["action"]}
        result = assess(answer, key_text, limits_text, len(kinds), paper.get("title") or "", cfg, stats)
        apply(parsed, result, cfg, stats)
        kinds2, urls2 = extend_docs(list(kinds), list(doc_urls), result, paper.get("url"))
        if span_items(parsed, kinds2):
            try:
                span_check_added(requests.ask(cfg["cards"]["checker_model"], cfg["cards"]["night"]["checker_effort"]),
                                 parsed, kinds2, stats)
            except RequestFailed:
                stats["claims_span_request_failed"] += 1
                self._delete_unverified(parsed, stats)
            if requests.pending:
                if not at_publish:
                    return None                           # the span check goes in the next round
                stats["claims_span_unanswered_at_publish"] += 1
                self._delete_unverified(parsed, stats)
        d = decide(parsed, result, cfg, stats, at_publish=at_publish)
        if d["action"] not in ("keep", "downgrade"):
            return {"action": d["action"]}
        return self._outcome(d, kinds, doc_urls, (kinds2, urls2), paper)

    def _answer(self, msg: dict, stats: Counter) -> dict | None:
        if "error" in msg:
            stats[f"claims_check_failed:{msg['error']}"] += 1
            return None
        if msg.get("stop_reason") != "end_turn":
            stats[f"claims_check_failed:stop_{msg.get('stop_reason')}"] += 1
            return None
        try:
            return parse_answer(text_of(msg))
        except (ValueError, KeyError, TypeError):
            stats["claims_check_failed:unparsable"] += 1
            return None

    @staticmethod
    def _delete_unverified(parsed: dict, stats: Counter) -> None:
        for s in parsed["sentences"]:
            if s["field"] == FIELD and not s.get("deleted") and "verdict" not in s:
                s.update(deleted=True, verdict="not_checked", reason="span check unanswered")
                stats["claims_span_failed"] += 1

    @staticmethod
    def _outcome(d: dict, kinds: list, doc_urls: list, extended, paper: dict) -> dict:
        """The hook's decision for a card that ships (keep / downgrade). kinds / doc_urls are the
        stage's lists for this card: extended in place when a citation uses the limitations document."""
        if extended is not None:
            kinds[:], doc_urls[:] = extended
        return {"action": d["action"], "claims_note": d["note"], "prior_penalty": float(d["penalty"]),
                "card_fields": {"claims": bundle.claims_record(d)}}
