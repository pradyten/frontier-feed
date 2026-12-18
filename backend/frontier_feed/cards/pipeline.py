"""One paper through the V7 card approach, in the nightly job (#57).

The same functions, in the same order, as `eval/v7_eval.py` (`prepare`, `check_attempt`,
`run_gates`, the rewrite loop):

1. context: `context.pick_concepts`, then `context.background_for` (Wikipedia leads, Haiku
   match), `documents.build`, `documents.system_prompt` with the concept statuses;
2. card: `documents.card_params` (Sonnet, Citations documents); `parse.parse`;
3. checks: `checks.span_check`, `checks.uncited_rule`;
4. trim: `checks.trim_slides`;
5. gate: `checks.gate` (Haiku "understood", Opus hook), `checks.outcome`;
6. claims: the #38 hook (`ClaimsCheck`; the night uses `claims.Check`: the claims request, then
   the added sentences' span check, each one more round);
7. a failing card gets `checks.rewrite_turns` and goes round again, up to `cards.max_rewrites`;
   then it is dropped.

Model calls go through `rounds.Calls` (replay over Message Batches); each numbered step is a
barrier: a step runs only once every call of the steps before it is answered. `advance` is one
pass: it moves the paper as far as the cache allows and leaves its unanswered calls in
`calls.new` for the night's next batch.

The paper's dict is stored in the job bucket between runs (private). Nothing here logs; counts go
to the paper's `counts`.
"""

from __future__ import annotations

import copy
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Protocol

from .. import bundle
from ..config import PROMPTS
from . import checks, concept_state, context, documents, evidence, parse
from .rounds import Calls, RequestFailed, text_of

# Paper statuses. Terminal ones are final for the night; CARRY ones go to the next night.
PASSED, DROPPED, FAILED, SKIPPED = "passed", "dropped", "failed", "skipped"
HELD, BUDGET_STOP = "held", "budget_stop"
TERMINAL = (PASSED, DROPPED, FAILED, SKIPPED, HELD, BUDGET_STOP)
EXTRACT, WORKING = "extract", "working"


# ---- the #38 hook ---------------------------------------------------------------------------
class Requests:
    """What a claims check gets for its model calls: the paper's batch-backed cache.
    `call(params)` -> message dict, {"error": kind}, or None (recorded for the next batch);
    `forget(params)` drops a stored answer so the next pass asks again (its `retry`);
    `ask(model, effort)` -> a V7-style structured `ask`; `pending`: a call was recorded this pass;
    `memo`: a small dict kept in the paper's state across passes, runs and nights (retry counts)."""

    def __init__(self, calls: Calls, memo: dict | None = None):
        self._calls = calls
        self.call, self.forget, self.ask = calls.call, calls.forget, calls.ask
        self.text_of = text_of
        self.memo = memo if memo is not None else {}

    @property
    def pending(self) -> bool:
        return self._calls.pending


class ClaimsCheck(Protocol):
    """The claims-vs-evidence check (#38; the night's is `claims.Check`).

    `check` runs on a card that passed the gate. It returns None while it waits on a call it made
    through `requests` (that call goes into the night's next batch), else a decision:
      {"action": "keep" | "downgrade" | "drop" | "retry" | "held",
       "claims_note": str | None,       # the card's `claims_note`
       "prior_penalty": float,          # subtracted from the card's prior score
       "card_fields": dict}             # extra card fields (the card's `claims` record), merged in
    It may change `parsed` (the limits block on the result slide) and `kinds`/`doc_urls` (the
    limitations-section document). `limits_text`: the paper's limitations section when the key
    sections don't hold it ("" otherwise, and for papers carried from before #38).
    `retry`: the stage forgets nothing itself; the check calls `requests.forget` for the request it
    wants sent again and returns "retry" (asked again in the next round). At publish (`at_publish=True`) it must decide: `claims.on_check_failure` turns
    retry into "held" (the paper is carried to the next night, its paid calls cached) or keep/drop.
    """

    name: str

    def check(self, requests: Requests, *, parsed: dict, kinds: list, doc_urls: list, paper: dict,
              key_text: str, stats: Counter, at_publish: bool, limits_text: str = "") -> dict | None: ...


class NoClaims:
    """No claims check (`claims.enabled: false`, and tests): every card that passed the gate is kept."""
    name = "none"

    def check(self, requests, *, parsed, kinds, doc_urls, paper, key_text, stats, at_publish, limits_text=""):
        return {"action": "keep", "claims_note": None, "prior_penalty": 0.0, "card_fields": {}}


# ---- context shared by every paper of a night ------------------------------------------------
class Ctx:
    """The night's fixed inputs: config, the reader profile and concept state, the claims hook."""

    def __init__(self, cfg: dict, profile: str, state: dict, claims: ClaimsCheck, wiki_cache: Path,
                 created: date):
        self.cfg, self.cc, self.cn = cfg, cfg["cards"], cfg["cards"]["night"]
        self.profile, self.state, self.claims = profile, state, claims
        self.wiki_cache, self.created = wiki_cache, created


def new_paper(pid: str, pick: dict, meta: dict) -> dict:
    return {"pid": pid, "key": pick["key"], "pick": pick, "meta": meta, "status": EXTRACT,
            "text": None, "input": None, "calls": {"results": {}}, "attempts": 0, "counts": {},
            "card": None, "reason": None}


def _field_name(group: str, cfg: dict) -> str:
    return ((cfg["fields"]["active"].get(group) or {}).get("name")) or group


def _doc_meta(meta: dict) -> dict:
    """The metadata document and paper context fields (documents.build, documents.paper_context)."""
    authors = meta.get("authors") or []
    return {"title": meta.get("title") or "", "abstract": meta.get("abstract") or "",
            "authors": ", ".join(authors[:8]) + (" et al." if len(authors) > 8 else ""),
            "published": meta.get("published") or "", "journal_ref": meta.get("journal_ref") or ""}


# ---- one pass -------------------------------------------------------------------------------
def advance(paper: dict, ctx: Ctx, *, at_publish: bool = False, may_write: bool = True) -> Calls:
    """Move one paper as far as the cache allows. Returns its Calls (`.new` = calls to send).
    may_write=False: the night's card budget is spent; a new card call isn't made and the paper
    stops with status budget_stop (carried to the next night)."""
    calls = Calls(paper["calls"], ctx.cn["max_tokens"])
    if paper["status"] in TERMINAL or paper["status"] == EXTRACT:
        return calls
    try:
        _advance(paper, ctx, calls, at_publish, may_write)
    except RequestFailed as e:
        calls.new.clear()
        paper.update(status=FAILED, reason=e.kind)
    except Exception as e:                       # noqa: BLE001 - one bad paper never stops the night
        calls.new.clear()
        paper.update(status=FAILED, reason=f"error_{type(e).__name__}")
    return calls


def _advance(paper: dict, ctx: Ctx, calls: Calls, at_publish: bool, may_write: bool) -> None:
    cc = ctx.cc
    if paper["input"] is None:
        if not _context(paper, ctx, calls):
            return
    inp = paper["input"]
    prev = None
    for n in range(1 + int(cc["max_rewrites"])):
        extra = checks.rewrite_turns(prev["text"], prev["outcome"]["reasons"], prev["outcome"]["hints"],
                                     cc["word_caps"]) if prev else None
        params = documents.card_params(cc["model"], cc["max_tokens"], cc["effort"], inp["system"], inp["docs"], extra)
        msg = calls.call(params)
        if msg is None:
            if not may_write:
                calls.new.clear()
                paper.update(status=BUDGET_STOP, reason="budget")
            return
        if "error" in msg:
            raise RequestFailed(f"card_{msg['error']}")
        paper["attempts"] = max(paper["attempts"], n + 1)
        a = check_attempt(calls, msg, inp, ctx)
        if a is None:
            return                                   # a check is still unanswered
        if a["outcome"]["passed"]:
            _claims(paper, ctx, calls, a, n > 0, at_publish)
            return
        prev = a
    paper.update(status=DROPPED, reason="gate")
    paper["counts"] = _counts(prev["stats"]) | {"reasons": _reason_kinds(prev["outcome"]["reasons"])}


def _context(paper: dict, ctx: Ctx, calls: Calls) -> bool:
    """Concepts and background (V7 `prepare`). True when the inputs are built."""
    cc, meta, text = ctx.cc, paper["meta"], paper["text"]
    ask = calls.ask(cc["checker_model"], ctx.cn["checker_effort"])
    intro = text["key_text"].split("\n\n[", 1)[0] if text["key_text"] else ""
    concepts = context.pick_concepts(ask, ctx.profile, meta["title"], meta.get("abstract") or "", intro,
                                     cc["max_concepts"])
    if calls.pending:
        return False
    bg, failed = [], 0
    for c in concepts:                         # one at a time, so every concept's match is in one round
        try:
            bg += context.background_for(ask, meta["title"], [c], ctx.wiki_cache)
        except RequestFailed:
            raise
        except Exception:                      # noqa: BLE001 - Wikipedia unreachable: no background
            failed += 1
            bg.append({"concept": c["name"], "why_needed": c["why_needed"], "source": None})
    if calls.pending:
        return False
    names = [b["concept"] for b in bg]
    dm = _doc_meta(meta)
    # No commentary document yet: a deviation from locked V7, open as #84 (needs-decision)
    docs, kinds = documents.build(dm, text["key_text"], None, bg)
    group = paper["pick"]["group"]
    field = _field_name(group, ctx.cfg)
    system = documents.system_prompt((PROMPTS / cc["prompt"]).read_text(encoding="utf-8"),
                                     ctx.profile, concept_state.field_summary(field, ctx.state),
                                     concept_state.status_block(names, ctx.state))
    paper_url = meta["url"]
    doc_urls = [paper_url, paper_url] + [b["source"]["url"] for b in bg if b.get("source")]
    paper["input"] = {
        "docs": docs, "kinds": kinds, "doc_urls": doc_urls, "system": system, "concepts": names,
        "wiki": {b["concept"]: b["source"]["title"] for b in bg if b.get("source")},
        "statuses": concept_state.statuses(names, ctx.state), "paper_ctx": documents.paper_context(dm),
        "tags": {"field": field, "year": (meta.get("published") or "")[:4],
                 "evidence": evidence.evidence_level(meta)}}
    paper["counts"] = {"concepts": len(names), "background_found": sum(bool(b.get("source")) for b in bg),
                       "background_unreachable": failed}
    return True


def check_attempt(calls: Calls, msg: dict, inp: dict, ctx: Ctx) -> dict | None:
    """V7's checks on one card version (`check_attempt` + `run_gates`), with a barrier before each
    step whose input depends on the one before. None while a call is unanswered."""
    cc = ctx.cc
    stats: Counter = Counter()
    parsed = parse.parse(msg["content"])
    ask = calls.ask(cc["checker_model"], ctx.cn["checker_effort"])
    checks.span_check(ask, parsed, inp["kinds"], stats)
    checks.uncited_rule(ask, parsed, inp["kinds"], stats)        # independent of the span verdicts
    if calls.pending:
        return None
    over = checks.trim_slides(ask, parsed, cc["word_caps"], cc["cap_tolerance"], inp["kinds"], stats)
    if calls.pending:
        return None
    card = parse.as_card(parsed, inp["tags"])
    shown = parse.shown(card)
    statuses = "\n".join(f"- {c}: {s}" for c, s in inp["statuses"].items()) or "(none)"
    g = checks.gate(calls.ask(cc["gate_model"], ctx.cn["gate_effort"]),
                    calls.ask(cc["hook_model"], cc["hook_effort"]), card, shown, ctx.profile, statuses, stats,
                    paper=inp["paper_ctx"])
    if calls.pending:
        return None
    return {"text": parsed["text"], "parsed": parsed, "outcome": checks.outcome(parsed, g, over), "stats": stats}


def _claims(paper: dict, ctx: Ctx, calls: Calls, a: dict, rewritten: bool, at_publish: bool) -> None:
    inp, stats = paper["input"], a["stats"]
    parsed, kinds, doc_urls = a["parsed"], list(inp["kinds"]), list(inp["doc_urls"])
    req = Requests(calls, paper.setdefault("claims_memo", {}))
    kw = dict(parsed=parsed, kinds=kinds, doc_urls=doc_urls, paper=paper["meta"],
              key_text=paper["text"]["key_text"], stats=stats, at_publish=at_publish,
              limits_text=paper["text"].get("limits_text") or "")
    d = ctx.claims.check(req, **kw)
    if d is not None and d["action"] == "retry" and not calls.pending:
        d = ctx.claims.check(req, **kw)          # the check forgot its failed call: record it again
    if at_publish and (d is None or d["action"] == "retry"):
        d = {"action": "held"}                   # still unchecked at publish: never shipped unchecked (#38)
    if d is None or d["action"] == "retry":
        return                                   # waiting on the check (or retrying it)
    paper["counts"] = _counts(stats) | {"claims": d["action"]}
    if d["action"] == "drop":
        paper.update(status=DROPPED, reason="claims")
        return
    if d["action"] == "held":
        calls.new.clear()
        paper["claims_memo"] = {}                # the next night's check starts with fresh retries
        paper.update(status=HELD, reason="claims_unchecked")
        return
    card = _build(paper, ctx, parsed, kinds, doc_urls, stats, rewritten, d)
    paper.update(status=PASSED, card=card, reason=None)


def _build(paper, ctx, parsed, kinds, doc_urls, stats, rewritten, d) -> dict:
    cc, meta, pick, inp = ctx.cc, paper["meta"], paper["pick"], paper["input"]
    why = pick.get("why_picked") or {}
    sigs = [s for s in meta.get("signals") or [] if (s.get("url") or "").startswith("https://")
            and int(s.get("tier") or 9) < 5]
    card = bundle.build_card(
        parsed=parsed, kinds=kinds, doc_urls=doc_urls,
        paper={"title": meta["title"], "authors": meta.get("authors") or [], "venue": meta.get("venue") or "",
               "year": int(meta["published"][:4]) if (meta.get("published") or "")[:4].isdigit() else None,
               "url": meta["url"], **{k: meta[k] for k in ("arxiv_id", "doi", "openalex_id") if meta.get(k)}},
        pick={"group": pick["group"], "subfield": meta.get("subfield"),
              "type": "review" if meta.get("item_type") == "review" else "paper", "lane": pick["lane"],
              "why_kind": why.get("kind") or "expert", "why_reason": why.get("reason") or "picked",
              "criticism": pick.get("criticism"),
              "prior_score": round(float(pick.get("score") or 0.0) - float(d.get("prior_penalty") or 0.0), 3),
              "topics": meta.get("topic_ids") or [], "abstract_only": paper["text"]["path"] == "abstract",
              "expert_coverage": [{"outlet": s["source"], "url": s["url"]} for s in sigs]},
        evidence_level=inp["tags"]["evidence"],
        concepts=[{"name": c, "wikipedia_title": inp["wiki"].get(c)} for c in inp["concepts"]],
        statuses=inp["statuses"], stats=stats, rewritten=rewritten, gate_model=cc["gate_model"],
        hook_model=cc["hook_model"], prompt_version=Path(cc["prompt"]).stem, created=ctx.created,
        retention_days=int(ctx.cn["retention_days"]), claims_note=d.get("claims_note"))
    card.update(copy.deepcopy(d.get("card_fields") or {}))
    return card


def _counts(stats: Counter) -> dict:
    return {k: int(v) for k, v in sorted(stats.items())}


def _reason_kinds(reasons: list[str]) -> dict:
    """Why a card failed, by kind (counts only; the reasons themselves quote the card)."""
    out: Counter = Counter()
    for r in reasons:
        if r.startswith("Missing"):
            out["missing_fields"] += 1
        elif "not_supported" in r or "not_checked" in r:
            out["unsupported"] += 1
        elif r.startswith("[hook]"):
            out["hook"] += 1
        elif r.startswith("[card]"):
            out["not_understood"] += 1
        elif "over the word cap" in r:
            out["over_cap"] += 1
        else:
            out["other"] += 1
    return dict(out)
