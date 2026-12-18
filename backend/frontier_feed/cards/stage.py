"""The night's cards stage (#57): tonight's picks -> V7 cards -> the bundle, across runs.

On the night's stage machine (jobstate), after triage, the day-0 judge and the watch list:

start (in the run where the watch list finished):
  1. Carried work from earlier nights first: papers held back (#38 `held`), stopped by the budget
     or the deadline, with their paid answers cached; and batches the deadline cancelled
     (their spend is booked and their answers cached when they end).
  2. The pacer (`pacer.plan_night`) says how many cards tonight; papers started =
     cards / `cards.night.expected_keep_rate` (cost per kept card already counts dropped cards).
     Picks are taken carried first, then waiting, then tonight's, rotating over the groups by
     their shares. Picks not reached wait up to `cards.night.pick_wait_nights`.
  3. Metadata (OpenAlex, free single lookups) and full text (`fulltext.fetch`) within the run's time
     budget; a paper whose text and abstract can't be had is skipped and counted, never fatal.
  4. A pass over the papers (`pipeline.advance`) collects every unanswered call into one Message
     Batch (the round). The run then polls it within its time budget and keeps going round.
check (hourly collect runs): the round's results are read (keyed by custom_id), spend booked in the
  ledger, then the next pass and round. Done when every paper is final.

`finalize` (called by the final `publish` stage, also at the deadline): reads an ended round,
cancels a running one (carried, so its spend is booked later), runs a last pass with
`at_publish=True` (#38 decides `retry` -> `held`), returns the passed cards and carries the rest.

Idempotent submission, as in triage: the round is claimed in the state file before it is sent; a
run that finds a claim without a batch id adopts the batch of that size sent just after the claim.

Everything is in the private job bucket: `nights/<night>/cards.json` (the night's papers, inputs
and cached answers), `cards/carry.json`, `cards/carded.json`. Stage counts and logs are counts only;
built cards are registered with the run-log guard (`runlog.protect`).
"""

from __future__ import annotations

import math
import tempfile
import time
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from .. import bundle, pacer, runlog
from ..config import ROOT
from ..http import describe
from ..jobstate import WAIT, JobState, add_spend, iso, parse_iso
from ..storage import Storage
from ..triage import cost
from . import concept_state, documents, fulltext, pipeline
from .pipeline import EXTRACT, PASSED, TERMINAL, WORKING

# The run's clock and sleep (tests swap these module attributes).
MONO, SLEEP = time.monotonic, time.sleep
CARRY_KEY = "cards/carry.json"
EXAMPLE_PROFILE_ALERT = "Cards built with the example profile"
CARDED_KEY = "cards/carded.json"


def state_key(night: str) -> str:
    return f"nights/{night}/cards.json"


def _pid(key: str) -> str:
    import hashlib
    return hashlib.sha1(key.encode()).hexdigest()[:10]


# ---- inputs ---------------------------------------------------------------------------------
def reached_per_day(storage: Storage, cfg: dict) -> float | None:
    """Items the reader reached per day recently. None (cold start) until the phone syncs its
    gestures (M1b); then `pacer.reached_per_day` over `cards.reached_window_days`."""
    return None


def running_cost(ledger: dict, cfg: dict) -> float | None:
    """This month's measured cost per kept card (card spend / kept cards), once enough cards are
    kept to mean something (`cards.night.running_cost_min_kept`); else None (config estimate)."""
    kept = sum((ledger.get("cards_kept") or {}).values())
    if kept < int(cfg["cards"]["night"]["running_cost_min_kept"]):
        return None
    usd = sum(x["usd"] for x in (ledger.get("spend_items") or {}).values() if x.get("kind") == "cards")
    return usd / kept if usd > 0 else None


def papers_for(cards: int, keep_rate: float) -> int:
    """Papers to start for `cards` kept cards (the cost per kept card already pays for drops)."""
    return int(math.floor(cards / keep_rate + 1e-9)) if cards > 0 else 0


def rotate(picks: list[dict], shares: dict[str, float], n: int) -> tuple[list[dict], list[dict]]:
    """(chosen, rest): up to n picks, rotating over the groups so each gets about its share. Within
    a group, picks keep their order. Deterministic."""
    queues: dict[str, list[dict]] = {}
    for p in picks:
        queues.setdefault(p["group"], []).append(p)
    taken: Counter = Counter()
    chosen = []
    while len(chosen) < n and any(queues.values()):
        g = min((g for g, q in queues.items() if q),
                key=lambda g: ((taken[g] + 1) / max(shares.get(g, 0.0), 1e-6), g))
        chosen.append(queues[g].pop(0))
        taken[g] += 1
    rest = [p for q in queues.values() for p in q]
    return chosen, rest


def paper_meta(pick: dict, row: dict | None, survivor: dict | None) -> dict:
    """Metadata from the watch-list row and/or tonight's survivor record (paper data only)."""
    src = survivor or {}
    r = row or {}
    ids = r.get("ids") or {}
    arxiv = src.get("arxiv_id") or ids.get("arxiv")
    doi = src.get("doi") or ids.get("doi")
    oa = src.get("openalex_id") or ids.get("openalex")
    if arxiv:
        url = f"https://arxiv.org/abs/{arxiv}"
    elif doi:
        url = f"https://doi.org/{doi}"
    else:
        url = f"https://openalex.org/{oa}" if oa else None
    subs = src.get("topic_subfields") or []
    return {"title": src.get("title") or r.get("title") or "", "arxiv_id": arxiv, "doi": doi, "openalex_id": oa,
            "published": src.get("published") or r.get("published"), "venue": src.get("venue") or r.get("venue") or "",
            "venue_type": src.get("venue_type") or r.get("venue_type") or "", "abstract": src.get("abstract") or "",
            "topic_ids": src.get("topic_ids") or r.get("topic_ids") or [], "subfield": subs[0] if subs else None,
            "item_type": src.get("item_type") or r.get("item_type") or "frontier",
            "signals": list(r.get("signals") or src.get("signals") or []), "url": url, "authors": [],
            "journal_ref": ""}


def default_claims(cfg: dict) -> pipeline.ClaimsCheck:
    """The night's claims check (#38): `claims.Check` unless `claims.enabled` is false."""
    from . import claims
    return claims.Check(cfg) if cfg["claims"].get("enabled", True) else pipeline.NoClaims()


# ---- the stage ------------------------------------------------------------------------------
class Cards:
    name, final = "cards", False

    def __init__(self, storage: Storage, cfg: dict, client_factory=None, http_factory=None, details_fn=None,
                 fetch_fn=None, claims: pipeline.ClaimsCheck | None = None, mono=None, sleep=None, clock=None):
        from ..night import anthropic_client
        self.s, self.cfg, self.cn = storage, cfg, cfg["cards"]["night"]
        self.client_factory = client_factory or anthropic_client     # BatchOnlyClient: batches only
        self.http_factory = http_factory or self._http
        self.details_fn = details_fn or _details
        self.fetch_fn = fetch_fn or fulltext.fetch
        self.claims = claims or default_claims(cfg)
        self.mono, self.sleep = mono or MONO, sleep or SLEEP
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.t0 = self.mono()                       # this run's time budget starts here
        self._client = None

    # -- helpers
    def client(self):
        if self._client is None:
            self._client = self.client_factory()
        return self._client

    def _http(self):
        from ..http import Http
        return Http(min_interval={k: float(v) for k, v in self.cn["min_interval_s"].items()}, clock=self.mono)

    def budget_left(self) -> float:
        return self.t0 + 60 * float(self.cn["run_budget_minutes"]) - self.mono()

    def load(self, night: str) -> dict | None:
        st = self.s.get_json("job", state_key(night))[0]
        if st:
            for p in st["papers"].values():      # content read back into this run: never to the log
                runlog.protect({"t": p["meta"].get("title"), "c": p.get("card")})
        return st

    def save(self, night: str, st: dict) -> None:
        self.s.put_json("job", state_key(night), st)

    def ctx(self, night: str) -> pipeline.Ctx:
        local, example = ROOT / "config" / "reader_profile.local.yaml", ROOT / "config" / "reader_profile.example.yaml"
        profile, self.profile_source = documents.reader_profile_text(local, example)
        if not hasattr(self, "_wiki"):
            self._wiki = Path(tempfile.mkdtemp(prefix="ff-wiki-"))
        return pipeline.Ctx(self.cfg, profile, concept_state.load(), self.claims, self._wiki,
                            date.fromisoformat(night))

    # -- stage machine
    def start(self, night, stage, now):
        st = self.load(night["night"]) or self.plan(night, stage, now)
        bid, done = self.run(night, stage, st)
        if done:
            return None
        return bid or WAIT

    def check(self, night, stage, now):
        st = self.load(night["night"])
        if st is None:
            raise RuntimeError("cards stage submitted but the night has no cards state")
        bid, done = self.run(night, stage, st)
        if bid:
            stage["batch"] = bid
        return done

    # -- planning
    def plan(self, night: dict, stage: dict, now: datetime) -> dict:
        n = night["night"]
        nd = date.fromisoformat(n)
        cn = self.cn
        ledger = self.s.get_json("job", f"ledger/{nd:%Y-%m}.json")[0] or {}
        plan = pacer.plan_night(nd, float(ledger.get("spend_usd") or 0.0), self.cfg,
                                reached=reached_per_day(self.s, self.cfg),
                                cost_per_card_usd=running_cost(ledger, self.cfg),
                                fixed_per_night_usd=pacer.fixed_per_night(ledger, self.cfg))
        pacer.record(stage, plan)
        want = papers_for(plan.cards, float(cn["expected_keep_rate"]))
        counts: Counter = Counter()
        carry = self.s.get_json("job", CARRY_KEY)[0] or {"papers": {}, "waiting": {}, "orphans": []}
        carded = self.s.get_json("job", CARDED_KEY)[0] or {}
        self._orphans(carry, counts)
        # carried papers (oldest first): expired after carry_max_nights; dropped if already carded
        # (a run that died between saving a night and rewriting the carry); kept back while a
        # cancelled batch with their requests hasn't ended (its answers would be lost otherwise)
        waiting_on_batch = {m[0] for o in carry.get("orphans") or [] for m in o["requests"].values()}
        papers: dict[str, dict] = {}
        left_carry: dict[str, dict] = {}
        for pid, c in sorted(carry["papers"].items(), key=lambda kv: kv[1]["since"]):
            if (nd - date.fromisoformat(c["since"])).days >= int(cn["carry_max_nights"]):
                counts["carried_expired"] += 1
            elif c["paper"]["key"] in carded:
                counts["carried_already_carded"] += 1
            elif pid in waiting_on_batch:
                counts["carried_waiting_on_batch"] += 1
                left_carry[pid] = c
            elif len(papers) >= want:
                left_carry[pid] = c
            else:
                p = c["paper"]
                p.update(status=EXTRACT if p["text"] is None else WORKING, reason=None, card=None)
                papers[pid] = p
                counts["carried_resumed"] += 1
        # picks: waiting from earlier nights, then tonight's
        picks_tonight = self.s.get_json("job", f"nights/{n}/picks.json")[0] or {}
        taken = {p["key"] for p in papers.values()} | {c["paper"]["key"] for c in left_carry.values()} | set(carded)
        queue = []
        for key, w in sorted(carry["waiting"].items(), key=lambda kv: kv[1]["since"]):
            if (nd - date.fromisoformat(w["since"])).days >= int(cn["pick_wait_nights"]):
                counts["waiting_expired"] += 1
            elif key not in taken:
                queue.append({**w["pick"], "_since": w["since"]})
                taken.add(key)
        fresh = sorted((p for k, p in picks_tonight.items() if k not in taken),
                       key=lambda p: (p.get("lane") != "fresh", -(p.get("score") or 0), p["key"]))
        queue += [{**p, "_since": n} for p in fresh]
        shares = {g: float(v.get("share") or 0) for g, v in self.cfg["fields"]["active"].items()}
        chosen, rest = rotate(queue, shares, max(0, want - len(papers)))
        survivors = self.s.get_json("job", f"nights/{n}/survivors.json")[0] or {}
        by_key = {d["key"]: d for d in survivors.values()}
        for pick in chosen:
            row = self._row(pick)
            pick = {k: v for k, v in pick.items() if k != "_since"}
            papers[_pid(pick["key"])] = pipeline.new_paper(_pid(pick["key"]), pick,
                                                           paper_meta(pick, row, by_key.get(pick["key"])))
        counts["picks_tonight"] = len(picks_tonight)
        counts["picks_started"] = len(chosen)
        counts["picks_waiting"] = len(rest)
        carry = {"papers": left_carry, "orphans": carry["orphans"],
                 "waiting": {p["key"]: {"pick": {k: v for k, v in p.items() if k != "_since"}, "since": p["_since"]}
                             for p in rest}}
        st = {"night": n, "plan": plan.as_log(), "papers": papers, "round": None, "rounds": 0, "spend_usd": 0.0,
              "tokens": {"input": 0, "output": 0}, "counts": dict(counts), "final": None}
        self.save(n, st)                     # the night's papers first, then the carry without them,
        self.s.put_json("job", CARRY_KEY, carry)    # so a run that dies in between loses nothing
        return st

    def _row(self, pick: dict) -> dict | None:
        if not pick.get("shard"):
            return None
        shard = self.s.get_json("job", f"watchlist/{pick['shard']}.json")[0] or {}
        return shard.get(pick["key"])

    def _orphans(self, carry: dict, counts: Counter) -> None:
        """Batches the deadline cancelled: once ended, book their spend and cache their answers
        in the carried papers."""
        keep = []
        for o in carry.get("orphans") or []:
            if o["batch"] is None:                   # a claim that was young at publish (finalize)
                from ..night import CLAIM_GRACE, find_batch
                since = parse_iso(o["claimed_at"])
                o["batch"] = find_batch(self.client(), since, o["size"])
                if o["batch"] is None:
                    if self.clock() - since >= CLAIM_GRACE:
                        counts["round_never_sent"] += 1      # nothing was sent: nothing to wait for
                    else:
                        keep.append(o)
                    continue
                self.client().messages.batches.cancel(o["batch"])   # its night is closed
                counts["orphan_adopted"] += 1
            try:
                b = self.client().messages.batches.retrieve(o["batch"])
            except Exception as e:                   # noqa: BLE001 - try again next night
                counts[f"orphan_error:{describe(e)}"] += 1
                o["failures"] = o.get("failures", 0) + 1
                if o["failures"] >= int(self.cn["orphan_max_failures"]):
                    counts["orphan_dropped"] += 1    # its spend stays unbooked: the Console check shows it
                else:
                    keep.append(o)
                continue
            if b.processing_status != "ended":
                keep.append(o)
                continue
            papers = {pid: c["paper"] for pid, c in carry["papers"].items()}
            self._ingest(o["night"], o["batch"], o["requests"], papers, {"spend_usd": 0.0,
                                                                          "tokens": {"input": 0, "output": 0}})
            counts["orphans_collected"] += 1
        carry["orphans"] = keep

    # -- rounds
    def run(self, night: dict, stage: dict, st: dict) -> tuple[str | None, bool]:
        """Advance as far as this run's time budget allows. (batch id to wait for, done)."""
        n = night["night"]
        ctx = self.ctx(n)
        try:
            self._profile_check(n, st)
            while True:
                r = st["round"]
                if r and not r["processed"]:
                    if r["batch"] is None:
                        from ..night import CLAIM_GRACE, find_batch
                        since = parse_iso(r["claimed_at"])
                        r["batch"] = find_batch(self.client(), since, r["size"])
                        if r["batch"] is None:
                            if self.clock() - since < CLAIM_GRACE:
                                return None, False   # another run may still be sending it
                            st["round"] = None       # never sent: send again
                            continue
                    if not self._ended(r, st):
                        return r["batch"], False
                    self._ingest(n, r["batch"], r["requests"], st["papers"], st)
                    r["processed"] = True
                    self.save(n, st)
                self._extract(st)
                reqs, req_map = self._pass(st, ctx)
                if reqs and st["rounds"] >= int(self.cn["max_rounds"]):
                    st["counts"]["max_rounds_reached"] = 1   # publish now; the unfinished are carried
                    reqs = []
                if reqs:
                    self._submit(n, st, reqs, req_map)
                    continue
                self.save(n, st)
                if not st["counts"].get("max_rounds_reached") and any(
                        p["status"] == EXTRACT for p in st["papers"].values()):
                    return None, False               # text still to fetch: next run
                return None, True
        finally:
            stage["counts"] = {**(stage.get("counts") or {}), **self._counts(st)}

    def _profile_check(self, n: str, st: dict) -> None:
        """The writer and the gate read the reader profile. Without the private local file a real
        night writes cards for the generic example reader: counted, and alerted once a night when
        `cards.night.alert_on_example_profile` is on. The night still runs."""
        src = self.profile_source
        st["counts"][f"profile:{src}"] = 1
        if src == "example" and self.cn["alert_on_example_profile"] and st["papers"] \
                and not st["counts"].get("profile_alerted"):
            from .. import alerts
            alerts.open_issue(f"{EXAMPLE_PROFILE_ALERT} ({n})",
                              f"Night {n}: config/reader_profile.local.yaml isn't in the job's checkout, so its "
                              "cards were written and gated for the generic example reader. Add the profile to the "
                              "private job repo's secrets or files; the night still publishes.", labels=("bug",))
            st["counts"]["profile_alerted"] = 1

    def _ended(self, r: dict, st: dict) -> bool:
        """Whether the round's batch has ended, polling in-process while it's worth it: within the
        run's budget, and only if the batch can be expected to end inside it. The expectation is
        the median round time measured tonight (rounds seen ending in-run), else config
        `round_minutes_estimate`. A run doesn't burn minutes on a batch that won't end in time."""
        poll = float(self.cn["poll_interval_s"])
        measured = sorted(st.get("round_seconds") or [])
        expect = measured[len(measured) // 2] if measured else 60 * float(self.cn["round_minutes_estimate"])
        since = parse_iso(r["claimed_at"])
        polled = False
        while True:
            if self.client().messages.batches.retrieve(r["batch"]).processing_status == "ended":
                if polled:                           # seen ending while we waited: a fair measurement
                    st.setdefault("round_seconds", []).append(round((self.clock() - since).total_seconds()))
                return True
            left = self.budget_left()
            if left < poll or (self.clock() - since).total_seconds() + left < expect:
                return False
            self.sleep(poll)
            polled = True

    def _submit(self, n: str, st: dict, reqs: list[dict], req_map: dict) -> None:
        st["rounds"] += 1
        st["round"] = {"n": st["rounds"], "claimed_at": iso(self.clock()), "size": len(reqs), "batch": None,
                       "requests": req_map, "processed": False}
        self.save(n, st)                             # the claim, before sending
        st["round"]["batch"] = self.client().messages.batches.create(requests=reqs).id
        self.save(n, st)

    def _pass(self, st: dict, ctx: pipeline.Ctx) -> tuple[list[dict], dict]:
        # tonight's card budget: the cards the pacer planned at its cost per kept card (the
        # allowance is the ceiling, ~3x larger at cold start; spending it all would overshoot)
        may_write = st["spend_usd"] < float(st["plan"]["cards"]) * float(st["plan"]["cost_per_card_usd"])
        reqs, req_map = [], {}
        for pid, p in st["papers"].items():
            calls = pipeline.advance(p, ctx, may_write=may_write)
            if p["status"] == PASSED and p.get("card"):
                runlog.protect(p["card"])
            for k, params in calls.new.items():
                cid = f"k{pid}{k}"
                if cid not in req_map:
                    reqs.append({"custom_id": cid, "params": params})
                    req_map[cid] = [pid, k, params["model"]]
        return reqs, req_map

    def _ingest(self, n: str, bid: str, req_map: dict, papers: dict, st: dict) -> None:
        """Read a round's results into the papers' caches; book its spend in the ledger."""
        usd, tin, tout = 0.0, 0, 0
        seen = set()
        retries = int(self.cn["request_retries"])
        for r in self.client().messages.batches.results(bid):
            m = req_map.get(r.custom_id)
            if not m:
                continue                             # not ours (custom_ids are all in the map)
            pid, k, model = m
            seen.add(r.custom_id)
            res = r.result
            if res.type == "succeeded":
                # spend is booked for every answer, whether or not its paper is still here
                msg = _message(res.message)
                usd += cost(msg["usage"], model, self.cfg)
                tin += msg["usage"]["input_tokens"]
                tout += msg["usage"]["output_tokens"]
                if pid in papers:
                    papers[pid]["calls"]["results"][k] = msg
            elif pid in papers:
                calls = papers[pid]["calls"]
                errs = calls.setdefault("errors", {})
                errs[k] = errs.get(k, 0) + 1
                if errs[k] > retries:
                    calls["results"][k] = {"error": res.type}
        for cid, (pid, k, _model) in req_map.items():   # missing from the results: like an error
            if cid not in seen and pid in papers:
                calls = papers[pid]["calls"]
                errs = calls.setdefault("errors", {})
                errs[k] = errs.get(k, 0) + 1
                if errs[k] > retries:
                    calls["results"][k] = {"error": "missing"}
        st["spend_usd"] = round(st["spend_usd"] + usd, 6)
        st["tokens"]["input"] += tin
        st["tokens"]["output"] += tout
        JobState(self.s).update_ledger(date.fromisoformat(n), lambda led: add_spend(
            led, f"{n}:cards:{bid}", usd, "cards", n))

    def _extract(self, st: dict) -> None:
        todo = [p for p in st["papers"].values() if p["status"] == EXTRACT]
        if not todo:
            return
        http = self.http_factory()
        counts = Counter(st["counts"])
        reserve = 60 * float(self.cn["extract_reserve_minutes"])
        for i, p in enumerate(todo):
            if i and self.budget_left() < reserve:      # at least one paper per run, so it always moves
                break
            meta = p["meta"]
            try:
                d = self.details_fn(http, meta)
            except Exception as e:                   # noqa: BLE001 - metadata is best effort
                counts[f"details_error:{describe(e)}"] += 1
                d = None
            if d:
                meta["authors"] = d.get("authors") or meta["authors"]
                meta["abstract"] = meta["abstract"] or d.get("abstract") or ""
                meta["title"] = meta["title"] or d.get("title") or ""
                meta["openalex_id"] = meta["openalex_id"] or d.get("openalex_id")
                meta["pmcid"], meta["oa_pdf_url"] = d.get("pmcid"), d.get("oa_pdf_url")
                if d.get("journal") and not (meta.get("doi") or "").lower().startswith("10.48550/"):
                    meta["journal_ref"] = d["journal"]
                if not meta["url"] and meta["openalex_id"]:
                    meta["url"] = f"https://openalex.org/{meta['openalex_id']}"
            text = self.fetch_fn(http, meta, counts, give_up_at=self.mono() + max(60.0, self.budget_left()),
                                 limits=self.cn["fetch_limits"], clock=self.mono)
            if text is None or not meta["title"] or not meta["url"]:
                p.update(status=pipeline.SKIPPED, reason="extract_failed")
                counts["skipped:extract_failed"] += 1
                continue
            meta["abstract"] = meta["abstract"] or text.abstract
            if not meta["abstract"] and text.abstract_only:
                p.update(status=pipeline.SKIPPED, reason="no_text_no_abstract")
                counts["skipped:no_text_no_abstract"] += 1
                continue
            p["text"] = {"key_text": text.key_text, "path": text.path, "how": text.how,
                         "limits_text": getattr(text, "limits_text", "") or ""}
            p["status"] = WORKING
            runlog.protect({"t": meta["title"]})
        st["counts"] = dict(counts)

    def _counts(self, st: dict) -> dict:
        papers = list(st["papers"].values())
        out = dict(st["counts"])
        out.update({f"papers:{k}": v for k, v in Counter(p["status"] for p in papers).items()})
        out.update({f"text:{k}": v for k, v in Counter((p["text"] or {}).get("path") for p in papers
                                                         if p["text"]).items()})
        out.update({f"failed:{k}": v for k, v in Counter(p["reason"] for p in papers
                                                           if p["status"] == pipeline.FAILED).items()})
        out.update({f"claims:{k}": v for k, v in Counter((p.get("counts") or {}).get("claims") for p in papers
                                                           if (p.get("counts") or {}).get("claims")).items()})
        out["pacer"] = st["plan"]
        out.update({"papers": len(papers), "rounds": st["rounds"], "rewritten": sum(p["attempts"] > 1 for p in papers),
                    "usd": round(st["spend_usd"], 4), "input_tokens": st["tokens"]["input"],
                    "output_tokens": st["tokens"]["output"]})
        return out


def _message(m) -> dict:
    """A batch result's message as stored: text blocks (with citations), usage, stop reason.
    Thinking blocks are left out (the card code reads text only)."""
    d = m.model_dump() if hasattr(m, "model_dump") else m
    blocks = []
    for b in d.get("content") or []:
        if b.get("type") == "text":
            blocks.append({"type": "text", "text": b["text"], "citations": b.get("citations") or []})
    u = d.get("usage") or {}
    return {"content": blocks, "stop_reason": d.get("stop_reason"),
            "usage": {"input_tokens": int(u.get("input_tokens") or 0), "output_tokens": int(u.get("output_tokens") or 0)}}


def _details(http, meta: dict) -> dict | None:
    from ..ingest.openalex import OpenAlex, details
    return details(OpenAlex(http), doi=None if (meta.get("doi") or "").lower().startswith("10.48550/") else meta.get("doi"),
                   arxiv_id=meta.get("arxiv_id"), openalex_id=meta.get("openalex_id"))


# ---- publish --------------------------------------------------------------------------------
def finalize(stage_obj: Cards, night: dict, now: datetime) -> tuple[list[dict], dict]:
    """The night's passed cards for the bundle, and counts. Carries what isn't finished.
    Safe to call twice (the result is kept in the state file)."""
    s, cfg = stage_obj.s, stage_obj.cfg
    n = night["night"]
    st = stage_obj.load(n)
    if st is None:
        # the stage never started (an earlier stage ran into the deadline): tonight's picks, made
        # once by the watch list, wait for the next night instead of being lost
        picks = s.get_json("job", f"nights/{n}/picks.json")[0] or {}
        if picks:
            def wait(carry):
                carry.setdefault("papers", {}), carry.setdefault("orphans", [])
                w = carry.setdefault("waiting", {})
                for k, p in picks.items():
                    w.setdefault(k, {"pick": p, "since": n})
            JobState(s).update_json(CARRY_KEY, wait, dict)
        return [], {"cards": 0, "picks_waiting": len(picks)}
    if st.get("final"):
        return bundle_order([p["card"] for p in st["papers"].values() if p.get("published")]), dict(st["final"])
    counts: Counter = Counter()
    carry = s.get_json("job", CARRY_KEY)[0] or {"papers": {}, "waiting": {}, "orphans": []}
    r = st["round"]
    if r and not r["processed"]:
        if r["batch"] is None:                   # claimed; a run may have sent it and died before saving
            from ..night import find_batch
            from ..night import CLAIM_GRACE
            since = parse_iso(r["claimed_at"])
            r["batch"] = find_batch(stage_obj.client(), since, r["size"])
            if r["batch"] is None and stage_obj.clock() - since < CLAIM_GRACE:
                # a young claim: a run may still be sending it. Keep it as an orphan; the next
                # night adopts it by size and time (or finds nothing) before resuming its papers
                carry.setdefault("orphans", []).append({"night": n, "batch": None, "requests": r["requests"],
                                                        "claimed_at": r["claimed_at"], "size": r["size"]})
                counts["round_claim_pending"] += 1
            elif r["batch"] is None:
                counts["round_never_sent"] += 1
        if r["batch"]:
            b = stage_obj.client().messages.batches.retrieve(r["batch"])
            if b.processing_status == "ended":
                stage_obj._ingest(n, r["batch"], r["requests"], st["papers"], st)
            else:
                stage_obj.client().messages.batches.cancel(r["batch"])
                carry.setdefault("orphans", []).append({"night": n, "batch": r["batch"], "requests": r["requests"]})
                counts["round_cancelled"] += 1
        r["processed"] = True
    ctx = stage_obj.ctx(n)
    unfinished = {pid for pid, p in st["papers"].items() if p["status"] not in TERMINAL}
    for p in st["papers"].values():
        pipeline.advance(p, ctx, at_publish=True, may_write=False)
    caps, tol = cfg["cards"]["word_caps"], cfg["cards"]["cap_tolerance"]
    cards = []
    for p in st["papers"].values():
        if p["status"] != PASSED:
            continue
        runlog.protect(p["card"])
        if bundle.check_bundle(bundle.make_bundle([p["card"]], date.fromisoformat(n)), caps, tol):
            counts["invalid_card"] += 1          # never ships; the rest of the night does
            p.update(status=pipeline.FAILED, reason="invalid_card")
            continue
        p["published"] = True
        cards.append(p["card"])
    for pid, p in st["papers"].items():
        if p["status"] in (PASSED, pipeline.DROPPED, pipeline.FAILED, pipeline.SKIPPED):
            continue
        # held: #38 couldn't check it by publish time; budget_stop: tonight's card budget was spent
        # before its card was written; deadline: still in progress when the night closed
        if p["status"] == pipeline.HELD:
            reason = "held"
        elif p["status"] == pipeline.BUDGET_STOP and pid not in unfinished:
            reason = "budget_stop"
        else:
            reason = "deadline"
        p.update(status=reason)
        p["carried_since"] = p.get("carried_since") or n          # expiry counts from the first carry
        carry["papers"][pid] = {"paper": p, "since": p["carried_since"], "reason": reason}
        counts[f"carried:{reason}"] += 1
    s.put_json("job", CARRY_KEY, carry)
    counts["cards"] = len(cards)
    st["final"] = dict(counts)
    stage_obj.save(n, st)
    return bundle_order(cards), dict(counts)


def bundle_order(cards: list[dict]) -> list[dict]:
    """The bundle's order: prior score, highest first (stable). The phone ranks a group's cards by
    the bundle's order before the prior score (FeedRanker), so this is where a lower prior (the
    claims check's downgrade, #38; the abstract-only penalty) actually ranks a card lower."""
    return sorted(cards, key=lambda c: -float(c.get("prior_score") or 0.0))


def mark_published(stage_obj: Cards, night: dict, cards: list[dict]) -> None:
    """After the bundle is written (job.Publish): the published papers never get a second card
    (`cards/carded.json`), and the ledger records tonight's kept cards for the running cost.
    Not done in `finalize`, so a bundle that failed to publish doesn't mark its papers carded."""
    s, n = stage_obj.s, night["night"]
    nd = date.fromisoformat(n)
    keep_days = int(stage_obj.cn["carded_keep_days"])
    st = stage_obj.load(n) or {"papers": {}}
    keys = {p["key"] for p in st["papers"].values() if p.get("published")}

    def mark(carded):
        for k in [k for k, v in carded.items() if (nd - date.fromisoformat(v)).days > keep_days]:
            del carded[k]
        carded.update({k: n for k in keys})
    JobState(s).update_json(CARDED_KEY, mark, dict)
    JobState(s).update_ledger(nd, lambda led: led.setdefault("cards_kept", {}).__setitem__(n, len(cards)))
