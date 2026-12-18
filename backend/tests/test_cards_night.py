"""The cards stage in the nightly job (#57): picks -> V7 cards -> a published bundle, across runs.

Only the network edges are fakes: the Anthropic batch API (behind the real BatchOnlyClient), full
text, OpenAlex metadata and Wikipedia. The stage machine, storage, pacer, ledger, run log and the
V7 card code are the real ones. A fake model answers each request by its kind (its system prompt).
"""

import copy
import json
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from frontier_feed import alerts, bundle, config, job, night, runlog, watchlist
from frontier_feed.cards import checks, concept_state, context, documents, fulltext, parse, pipeline, stage
from frontier_feed.cards.rounds import Calls, request_key, stub
from frontier_feed.models import Candidate, Signal
from frontier_feed.storage import MemoryStorage

REAL_FETCH = fulltext.fetch            # conftest swaps it for a no-network stub in every test

T0 = datetime(2026, 12, 8, 2, 50, tzinfo=timezone.utc)
NIGHT = "2026-12-08"
KEEP = {"item_type": "frontier", "in_scope": True, "junk_reason": "none", "hype": False}
# Words that appear only in card text and titles: they must never reach a log.
SECRET_WORDS = ["zephyrine", "quokkalith", "Marmalade Lattice"]
PAPER_TEXT = ("[INTRODUCTION]\nThe zephyrine lattice stores heat in a new way that nobody had measured before now. "
              "It matters because cheap storage changes how grids are run.\n\n[RESULTS]\n"
              "The lattice kept ninety percent of its heat for a full week in the tests reported here.")
WIKI = {"title": "Heat storage", "text": "Heat storage keeps thermal energy for later use. It is common in grids.",
        "url": "https://en.wikipedia.org/wiki/Heat_storage"}


# ---- the fake model ---------------------------------------------------------------------------
def _cite(doc: str, n: int = 60) -> dict:
    return {"type": "char_location", "cited_text": doc[:n], "document_index": 0, "document_title": "PAPER",
            "start_char_index": 0, "end_char_index": n}


def card_blocks(doc: str, long_idea: bool = False, unreadable_hook: bool = False) -> list[dict]:
    """A labelled-line card whose sentences each carry a citation into the paper document."""
    idea = "The quokkalith lattice stores heat for days without loss."
    if long_idea:
        idea = " ".join(["The quokkalith lattice stores heat for days without loss in many tests."] * 9)
    head = "A zephyrine crystal that keeps heat for a week." if not unreadable_hook else "A ΔG-tuned Z3 crystal."
    parts = [("HEADLINE: ", None), (head, _cite(doc)), ("\nLINE: ", None),
             ("Cheap heat storage could change how power grids run.", _cite(doc)),
             ("\nIDEA: ", None), (idea, _cite(doc)), ("\nHOW: ", None),
             ("They built the lattice and measured its heat over time.", _cite(doc)),
             ("\nRESULT: ", None), ("It kept ninety percent of its heat for a week.", _cite(doc)),
             ("\nCONNECTS: grids; batteries\nQUESTIONS: Does it scale? | What does it cost?\n"
              "SOURCE: Marmalade Lattice preprint\nEXPLAINS: Heat storage @ IDEA\n", None)]
    return [{"type": "text", "text": t, "citations": [c] if c else []} for t, c in parts]


class Model:
    """Answers a request by its kind. Settings change answers per test."""

    def __init__(self):
        self.hook_fail_first = False
        self.long_idea = False
        self.claims_fail = False             # the claims check's answer is truncated ("Case fail" papers)
        self.seen = Counter()

    def answer(self, params: dict) -> dict:
        system = params.get("system") or ""
        content = params["messages"][0]["content"]
        if isinstance(content, list):                                    # the card writer
            self.seen["card"] += 1
            doc = content[0]["source"]["data"]
            rewrite = len(params["messages"]) > 1
            blocks = card_blocks(doc, long_idea=self.long_idea and not rewrite,
                                 unreadable_hook=self.hook_fail_first and not rewrite)
            return {"content": blocks, "usage": {"input_tokens": 9000, "output_tokens": 3000}, "stop_reason": "end_turn"}
        body = content
        if system.startswith("You prepare background"):
            self.seen["concepts"] += 1
            out = {"concepts": [{"name": "Heat storage", "why_needed": "the result", "wikipedia_title": "Heat storage",
                                 "parent": "Energy", "parent_wikipedia_title": "Energy"}]}
        elif system.startswith("Decide whether an encyclopedia"):
            self.seen["match"] += 1
            out = {"reason": "about it", "match": True}
        elif system.startswith("You check sentences"):
            self.seen["span"] += 1
            # a sentence with "overreaches" isn't supported by its passage (the note-failure case)
            out = {"items": [{"index": int(x.split()[0]), "reason": "in the passage",
                              "verdict": "not_supported" if "overreaches" in x else "supported"}
                             for x in body.split("ITEM ")[1:]]}
        elif system.startswith("A sentence of a science card"):
            out = {"items": [{"index": int(x.split()[0]), "reason": "ok", "supported": True}
                             for x in body.split("ITEM ")[1:]]}
        elif system.startswith("You shorten one slide"):
            self.seen["trim"] += 1
            out = {"sentences": [{"source": 0, "text": "The quokkalith lattice stores heat for days."}]}
        elif system.startswith("You are the quality gate"):
            self.seen["gate"] += 1
            out = {"understood": {"reason": "clear", "verdict": "yes"}, "undefined_terms": []}
        elif system.startswith("You check the hook"):
            self.seen["hook"] += 1
            bad = "ΔG" in body
            out = {"hook_readable": {"reason": "notation" if bad else "plain", "verdict": "no" if bad else "yes"},
                   "terms": ["ΔG"] if bad else []}
        elif system.startswith("You check one research paper"):          # the claims check (#38)
            self.seen["claims"] += 1
            case = (re.search(r"Case (\w+)\.", body) or [None, "plain"])[1]
            if case == "fail" and self.claims_fail:
                return {"content": [{"type": "text", "text": '{"claims": [', "citations": []}],
                        "usage": {"input_tokens": 7000, "output_tokens": 16000}, "stop_reason": "max_tokens"}
            out = claims_answer(case)
        elif system == "claims check":                                   # FlakyClaims' own request
            out = {"ok": True}
        else:
            raise AssertionError("unexpected request kind")
        return {"content": [{"type": "text", "text": json.dumps(out), "citations": []}],
                "usage": {"input_tokens": 1500, "output_tokens": 200}, "stop_reason": "end_turn"}


CLAIM = "The zephyrine lattice stores heat in a new way that nobody had measured before now."
EVIDENCE = "The lattice kept ninety percent of its heat for a full week in the tests reported here."
LIMITS_SECTION = "Limitations\nOnly one sample was tested, so other samples may behave differently."


def claims_answer(case: str) -> dict:
    """The claims check's answer by the paper's case (its text says "Case <name>.")."""
    gap = {"note": 2, "unverified": 2, "drop": 3}.get(case, 0)
    note = {"note": "It was tested on one lattice for one week only.",
            "unverified": "The lattice overreaches every storage method ever built."}.get(case, "")
    lims = [{"sentence": "Only one sample was tested.",
             "quotes": ["Only one sample was tested, so other samples may behave differently."],
             "on_card": False}] if case == "pass" else []
    return {"claims": [{"claim": "new heat storage", "claim_quote": CLAIM, "status": "scored", "gap": gap,
                        "missing_evidence": "more samples", "evidence_quotes": [EVIDENCE], "note": note}],
            "limitations": lims}


class FakeBatches:
    """client.messages.batches. Triage/judge answered like test_real_night; cards by Model.
    `hold` > 0: a cards batch reports in_progress for that many retrieves first."""

    def __init__(self, model: Model):
        self.model, self.created, self.hold, self.polls = model, {}, 0, Counter()
        self.cancelled, self.errored_ids = [], set()
        self.cancel_ends = True          # False: a cancelled batch stays in progress (still cancelling)
        self.created_at, self.on_create, self.listed = {}, None, True

    def create(self, requests):
        if self.on_create:
            self.on_create(requests)
        bid = f"msgbatch_{len(self.created) + 1}"
        self.created[bid] = copy.deepcopy(requests)
        self.created_at[bid] = datetime.now(timezone.utc)
        return NS(id=bid)

    def retrieve(self, bid):
        self.polls[bid] += 1
        cards = self.created[bid][0]["custom_id"].startswith("k")
        done = not cards or self.polls[bid] > self.hold or (bid in self.cancelled and self.cancel_ends)
        n = len(self.created[bid])
        return NS(id=bid, processing_status="ended" if done else "in_progress",
                  request_counts=NS(processing=0 if done else n, succeeded=n if done else 0, errored=0,
                                    canceled=0, expired=0))

    def cancel(self, bid):
        self.cancelled.append(bid)

    def list(self, limit=20):
        """Newest first, as the API lists them (night.find_batch adopts from this)."""
        return NS(data=[NS(id=b, created_at=self.created_at[b], request_counts=NS(
            processing=len(self.created[b]), succeeded=0, errored=0, canceled=0, expired=0))
            for b in reversed(list(self.created))] if self.listed else [])

    def results(self, bid):
        for r in self.created[bid]:
            cid = r["custom_id"]
            if cid.startswith("c"):
                msg = {"content": [{"type": "text", "text": json.dumps(KEEP)}], "usage": {"input_tokens": 1600, "output_tokens": 40},
                       "stop_reason": "end_turn"}
            elif cid in self.errored_ids or (bid in self.cancelled and self.hold):
                yield NS(custom_id=cid, result=NS(type="errored" if cid in self.errored_ids else "canceled"))
                continue
            else:
                msg = self.model.answer(r["params"])
            yield NS(custom_id=cid, result=NS(type="succeeded", message=_SDKMsg(msg)))

    def card_requests(self) -> int:
        return sum(isinstance(r["params"]["messages"][0]["content"], list)
                   for reqs in self.created.values() for r in reqs)


class _SDKMsg:
    """Stands in for the SDK's Message (model_dump) and its attributes (triage reads them)."""

    def __init__(self, d):
        self.d = d
        self.content = [NS(type=b["type"], text=b["text"]) for b in d["content"]]
        self.usage = NS(**d["usage"])
        self.stop_reason = d["stop_reason"]

    def model_dump(self):
        return copy.deepcopy(self.d)


class NoCreate:
    """The SDK's messages: Message Batches, plus a regular create that must never be reached."""

    def __init__(self, batches):
        self.batches = batches

    def create(self, **kw):
        raise AssertionError("regular Messages API called from the night")


def papers(n=3, expert=True):
    return [Candidate(f"Marmalade Lattice {i}", "arxiv", arxiv_id=f"2612.0000{i}", categories=["cs.LG"],
                      abstract="A long enough abstract about the zephyrine lattice and its results.",
                      published=date(2026, 12, 7), in_firehose=True,
                      signals=[Signal(1, f"outlet{i}", f"https://example.org/nv{i}")] if expert else [])
            for i in range(1, n + 1)]


def text_for(meta):
    return fulltext.Text(PAPER_TEXT, "html", "intro, results", "")


@pytest.fixture
def world(monkeypatch):
    s, model, opened, clock = MemoryStorage(), Model(), [], {"now": T0, "mono": 0.0}
    batches = FakeBatches(model)
    cfg = copy.deepcopy(config.load())
    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: clock["now"])
    monkeypatch.setattr(alerts, "in_actions", lambda: False)
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append(t) or t)
    monkeypatch.setattr(alerts, "close_issues", lambda prefix, comment: 0)
    ingest = {"papers": papers()}
    monkeypatch.setattr(night, "ingest", lambda cfg, nd, http=None, oa=None, arxiv_source=None:
                        (copy.deepcopy(ingest["papers"]), Counter(arxiv_new=len(ingest["papers"]))))
    monkeypatch.setattr(night, "anthropic_client", lambda: night.BatchOnlyClient(NS(messages=NoCreate(batches))))
    from test_real_night import FakeRefresher
    monkeypatch.setattr(watchlist, "default_refresher", FakeRefresher)
    fetch = {"fn": lambda http, meta, stats, give_up_at=None, limits=None, clock=None: text_for(meta)}
    monkeypatch.setattr(fulltext, "fetch", lambda *a, **k: fetch["fn"](*a, **k))
    monkeypatch.setattr(stage, "_details", lambda http, meta: {"authors": ["A. Author", "B. Author"], "abstract": "",
                                                                "title": "", "journal": "", "pmcid": None,
                                                                "oa_pdf_url": None, "openalex_id": "W1"})
    monkeypatch.setattr(context, "wiki_lead", lambda title, cache_dir: dict(WIKI))
    # the run's clock: each sleep moves it on, so in-run polling ends inside the time budget
    monkeypatch.setattr(stage, "MONO", lambda: clock["mono"])
    monkeypatch.setattr(stage, "SLEEP", lambda sec: clock.__setitem__("mono", clock["mono"] + sec))
    monkeypatch.delenv("FF_SCHEDULE", raising=False)
    monkeypatch.delenv("FF_RUN_STARTED", raising=False)
    runlog.reset()
    return NS(s=s, batches=batches, model=model, opened=opened, clock=clock, cfg=cfg, ingest=ingest, fetch=fetch)


def run(world, kind, hours):
    world.clock["now"] = T0 + timedelta(hours=hours)
    world.clock["mono"] += 10_000                      # a new run: a fresh time budget
    return job.main([kind] if kind != "submit" else ["submit"])


def night_file(world, n=NIGHT):
    return world.s.get_json("job", f"nights/{n}.json")[0]


def cards_stage(world, n=NIGHT):
    return next(st for st in night_file(world, n)["stages"] if st["name"] == "cards")


def review_bundle(world, n=NIGHT):
    return world.s.get_json("cards", f"review/bundles/{n}.json")[0]


# ---- end to end ----------------------------------------------------------------------------
def test_a_real_night_publishes_valid_cards_end_to_end(world, capsys):
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    n = night_file(world)
    assert n["closed"] and n["close_reason"] == "complete"
    b = review_bundle(world)
    assert len(b["cards"]) == 3
    # the contract test: the schema plus check_bundle's own checks (caps, spans, ids)
    assert bundle.check_bundle(b, world.cfg["cards"]["word_caps"], world.cfg["cards"]["cap_tolerance"]) == []
    c = b["cards"][0]
    assert c["lane"] == "fresh" and c["why_picked"]["kind"] == "expert"
    assert c["paper"]["authors"] == ["A. Author", "B. Author"] and c["evidence"]["level"] == "preprint"
    assert c["concepts"] == [{"id": "wikipedia:Heat_storage", "name": "Heat storage", "slide": "idea",
                              "status_used": "full"}]
    assert c["slides"][4]["source"]["expert_coverage"][0]["url"].startswith("https://example.org/nv")
    # the phone's folder is untouched until #38 ships
    assert world.s.get_json("cards", f"bundles/{NIGHT}.json")[0] is None
    assert world.s.get_json("cards", "review/index.json")[0]["bundles"][0]["cards"] == 3
    # spend is in the ledger, per round, as card spend; kept cards recorded for the running cost
    led = world.s.get_json("job", "ledger/2026-12.json")[0]
    card_items = [v for k, v in led["spend_items"].items() if v["kind"] == "cards"]
    assert card_items and all(k.startswith(f"{NIGHT}:cards:msgbatch_") for k, v in led["spend_items"].items()
                              if v["kind"] == "cards")
    assert led["cards_kept"] == {NIGHT: 3}
    cs = cards_stage(world)["counts"]
    assert cs["papers:passed"] == 3 and cs["usd"] > 0 and cs["pacer"]["cards"] >= 3
    # rounds: concepts, background, card, checks, gate, claims (no trim, no rewrite, nothing added)
    assert cs["rounds"] == 6
    assert cs["claims:keep"] == 3 and all(c["claims"]["verdict"] == "supported" for c in b["cards"])
    assert world.opened == []
    # no paper is carded twice: the next night's picks skip it
    assert set(world.s.get_json("job", "cards/carded.json")[0]) == {f"arxiv:2612.0000{i}" for i in (1, 2, 3)}


def test_nothing_but_counts_reaches_the_log(world, capsys):
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    out = capsys.readouterr()
    log = world.s.get_json("job", "runlog/2026-12.json")[0]
    status = world.s.get_json("cards", "status.json")[0]
    everything = out.out + out.err + json.dumps(log) + json.dumps(status) + json.dumps(night_file(world))
    for w in SECRET_WORDS:
        assert w.lower() not in everything.lower(), w
    cs = cards_stage(world)["counts"]
    assert runlog.safe(cs) == cs                     # numbers and identifiers only: nothing to redact
    # the cards themselves were registered with the output guard
    assert runlog.scrub("debug: A zephyrine crystal that keeps heat") == runlog.REDACTED


def test_pacer_limits_papers_and_the_rest_wait_for_the_next_night(world):
    world.cfg["budget"]["cost_per_kept_card_usd"] = 0.5       # cold start: the pacer affords 1 card
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    cs = cards_stage(world)["counts"]
    assert cs["pacer"]["cards"] == 1 and cs["papers"] == 1 and cs["picks_waiting"] == 2
    assert len(review_bundle(world)["cards"]) == 1
    carry = world.s.get_json("job", "cards/carry.json")[0]
    assert len(carry["waiting"]) == 2
    # the next night takes a waiting pick first (no new papers that night)
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    assert len(review_bundle(world, "2026-12-09")["cards"]) == 1
    assert len(world.s.get_json("job", "cards/carry.json")[0]["waiting"]) == 1


def test_batches_resume_across_runs(world):
    world.batches.hold = 10**6                                # nothing ends inside a run
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0                      # triage collected; cards round 1 sent
    assert cards_stage(world)["status"] == "submitted"
    sent = len(world.batches.created)
    assert run(world, "collect", 2) == 0                      # still running: nothing new sent
    assert len(world.batches.created) == sent and cards_stage(world)["status"] == "submitted"
    world.batches.hold = 0                                    # from now on batches end at once
    assert run(world, "collect", 3) == 0                      # a fresh process reads the state back
    assert night_file(world)["closed"] and len(review_bundle(world)["cards"]) == 3
    # every request was sent once: answers came from the cache, never re-asked
    cids = [r["custom_id"] for reqs in list(world.batches.created.values())[1:] for r in reqs]
    assert len(cids) == len(set(cids))


def test_a_failed_extraction_is_skipped_not_fatal(world):
    def fetch(http, meta, stats, give_up_at=None, limits=None, clock=None):
        if meta["arxiv_id"].endswith("2"):
            stats["extract_error:html:HttpError:404@arxiv.org"] += 1
            return None
        return text_for(meta)
    world.fetch["fn"] = fetch
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    n = night_file(world)
    assert n["close_reason"] == "complete"
    cs = cards_stage(world)["counts"]
    assert cs["papers:skipped"] == 1 and cs["skipped:extract_failed"] == 1 and cs["papers:passed"] == 2
    assert len(review_bundle(world)["cards"]) == 2


def test_a_failing_card_is_rewritten_once_then_kept(world):
    world.model.hook_fail_first = True
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    b = review_bundle(world)
    assert len(b["cards"]) == 3 and all(c["checks"]["rewritten"] for c in b["cards"])
    assert world.batches.card_requests() == 6                 # one card + one rewrite per paper


def test_the_deadline_publishes_whats_done_and_carries_the_rest(world):
    assert run(world, "submit", 0) == 0
    world.batches.hold = 10**6
    assert run(world, "collect", 1) == 0                      # cards round 1 running
    bid = cards_stage(world)["batch"]
    assert run(world, "collect", 11) == 0                     # past the 10 h deadline
    n = night_file(world)
    assert n["closed"] and n["close_reason"] == "deadline" and cards_stage(world)["status"] == "skipped"
    assert review_bundle(world)["cards"] == []
    carry = world.s.get_json("job", "cards/carry.json")[0]
    assert len(carry["papers"]) == 3 and all(c["reason"] == "deadline" for c in carry["papers"].values())
    assert carry["orphans"][0]["batch"] == bid and world.batches.cancelled == [bid]
    # next night: the cancelled batch has ended; its spend is booked under its own night, and the
    # carried papers finish (the night has no new picks)
    world.batches.hold = 0
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    led = world.s.get_json("job", "ledger/2026-12.json")[0]
    assert f"{NIGHT}:cards:{bid}" in led["spend_items"]
    assert len(review_bundle(world, "2026-12-09")["cards"]) == 3
    assert world.s.get_json("job", "cards/carry.json")[0]["papers"] == {}


def test_budget_spent_stops_new_cards_and_carries_them(world):
    # the two context rounds (9 Haiku calls, ~$0.92) go over tonight's card budget (8 cards x
    # $0.071 = $0.57) but stay under the pacer's allowance (~$1.82, the ceiling): the check must
    # use the card budget
    world.cfg["prices"]["claude-haiku-5-5"] = {"input": 60.0, "output": 60.0}
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    cs = cards_stage(world)["counts"]
    assert cs["pacer"]["cards"] * cs["pacer"]["cost_per_card_usd"] < cs["usd"] < cs["pacer"]["allowance_usd"]
    assert cs["papers:budget_stop"] == 3 and world.batches.card_requests() == 0
    carry = world.s.get_json("job", "cards/carry.json")[0]
    assert {c["reason"] for c in carry["papers"].values()} == {"budget_stop"}


# ---- the #38 hook --------------------------------------------------------------------------
class FlakyClaims:
    """A claims check whose request fails tonight (retry, then held at publish) and works the next
    night: the shape #70's check has."""
    name = "fake"

    def __init__(self):
        self.calls = 0

    def check(self, requests, *, parsed, kinds, doc_urls, paper, key_text, stats, at_publish, limits_text=""):
        params = {"model": "claude-sonnet-5-5", "max_tokens": 100, "system": "claims check",
                  "messages": [{"role": "user", "content": "check " + paper["title"]}]}
        msg = requests.call(params)
        if msg is None:
            return None
        if "error" in msg:
            if at_publish:
                return {"action": "held"}
            requests.forget(params)
            return {"action": "retry"}
        return {"action": "downgrade", "claims_note": None, "prior_penalty": 1.0,
                "card_fields": {}}


def test_claims_retry_then_held_then_published_next_night(world, monkeypatch):
    claims = FlakyClaims()
    real_init = stage.Cards.__init__
    monkeypatch.setattr(stage.Cards, "__init__", lambda self, s, cfg, **kw: real_init(self, s, cfg, claims=claims, **kw))
    world.cfg["cards"]["night"]["request_retries"] = 0
    world.batches.errored_ids = {"__all_claims__"}

    orig = world.batches.results

    def results(bid):
        for r in orig(bid):
            req = next(x for x in world.batches.created[bid] if x["custom_id"] == r.custom_id)
            if req["params"].get("system") == "claims check" and world.clock["now"] < T0 + timedelta(hours=20):
                yield NS(custom_id=r.custom_id, result=NS(type="errored"))
            else:
                yield r
    world.batches.results = results
    assert run(world, "submit", 0) == 0
    # the check fails every round and is retried each round, up to cards.night.max_rounds; then the
    # night publishes and the cards are held, never shipped unchecked
    assert run(world, "collect", 1) == 0
    assert cards_stage(world)["counts"]["max_rounds_reached"] == 1 and cards_stage(world)["counts"]["rounds"] == 16
    assert night_file(world)["closed"] and review_bundle(world)["cards"] == []
    carry = world.s.get_json("job", "cards/carry.json")[0]
    assert {c["reason"] for c in carry["papers"].values()} == {"held"}
    cards_written = world.batches.card_requests()
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    b = review_bundle(world, "2026-12-09")
    assert len(b["cards"]) == 3 and all(c["prior_score"] == -1.0 for c in b["cards"])
    assert world.batches.card_requests() == cards_written      # the paid cards were never re-written


CASES = {"2612.00001": "pass", "2612.00002": "note", "2612.00003": "unverified", "2612.00004": "drop",
         "2612.00005": "fail"}


def test_a_full_night_through_the_real_claims_check(world):
    """#38 in the night's rounds, with fake batch results: the real claims.Check (the stage's
    default) on five papers. Pass (a stated limitation added, cited into the limitations section),
    overstated with a checked note (downgrade), overstated whose note fails its span check
    (downgrade, unverified claim), clearly overstated (dropped), and a check that keeps failing
    (retried once, then held, then checked and published the next night without a new card)."""
    world.ingest["papers"] = papers(5)
    world.model.claims_fail = True

    def fetch(http, meta, stats, give_up_at=None, limits=None, clock=None):
        case = CASES[meta["arxiv_id"]]
        return fulltext.Text(PAPER_TEXT + f" Case {case}.", "html", "intro, results", "",
                             LIMITS_SECTION if case == "pass" else "")
    world.fetch["fn"] = fetch
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    n = night_file(world)
    assert n["closed"] and n["close_reason"] == "complete"
    b = review_bundle(world)
    # the contract test: schema + check_bundle (the limits block against its own cap)
    assert bundle.check_bundle(b, world.cfg["cards"]["word_caps"], world.cfg["cards"]["cap_tolerance"]) == []
    by = {CASES[c["paper"]["arxiv_id"]]: c for c in b["cards"]}
    assert set(by) == {"pass", "note", "unverified"}
    # pass: kept at its score, the paper's stated limitation added in the limits block, cited
    ok = by["pass"]
    assert ok["claims"] == {"verdict": "supported", "downgrade": False, "limitations_stated": 1,
                            "limitations_shown": 1}
    assert ok["claims_note"] is None and ok["prior_score"] == 0.0
    (lim,) = ok["slides"][3]["limits"]
    assert lim["role"] == "limitation" and lim["text"] == "Only one sample was tested."
    (cite,) = lim["citations"]                                  # into the limitations-section document
    assert cite["doc_kind"] == "paper" and cite["doc_title"].endswith("(limitations section)")
    assert cite["doc_url"] == ok["paper"]["url"] and LIMITS_SECTION[cite["start"]:cite["end"]] == cite["cited_text"]
    assert ok["slides"][3]["sentences"] and "limits" not in ok["slides"][1] and "limits" not in ok["slides"][2]
    # overstated, note checked: downgraded, the note shipped in the limits block and as claims_note
    note = by["note"]
    assert note["claims"]["verdict"] == "overstated" and note["claims"]["downgrade"]
    assert "unverified_claim" not in note["claims"]
    assert note["claims_note"] == "It was tested on one lattice for one week only."
    assert note["prior_score"] == -world.cfg["claims"]["downgrade_penalty"]
    assert [x["role"] for x in note["slides"][3]["limits"]] == ["claims_note"]
    # overstated, note failed its span check: kept, ranked lower, flagged, no note anywhere
    unv = by["unverified"]
    assert unv["claims"]["unverified_claim"] is True and unv["claims"]["downgrade"]
    assert unv["claims_note"] is None and "limits" not in unv["slides"][3]
    assert unv["prior_score"] == -world.cfg["claims"]["downgrade_penalty"]
    # ranked lower: the phone orders a group's cards by bundle order first, so downgraded cards go last
    assert [CASES[c["paper"]["arxiv_id"]] for c in b["cards"]][0] == "pass"
    assert [c["prior_score"] for c in b["cards"]] == sorted((c["prior_score"] for c in b["cards"]), reverse=True)
    # the stage's counts: one of each, the failing check retried once (max_retries 1), then held
    cs = cards_stage(world)["counts"]
    assert cs["claims:keep"] == 1 and cs["claims:downgrade"] == 2 and cs["claims:drop"] == 1
    assert cs["claims:held"] == 1 and cs["papers:dropped"] == 1
    assert world.model.seen["claims"] == 5 + 1                # 5 first asks, the failing one retried once
    carry = world.s.get_json("job", "cards/carry.json")[0]
    assert [(CASES[c["paper"]["meta"]["arxiv_id"]], c["reason"]) for c in carry["papers"].values()] == [("fail", "held")]
    # every claims request went out as a Message Batch, and its spend is booked as card spend
    claims_reqs = [r for reqs in world.batches.created.values() for r in reqs
                   if r["params"].get("system", "").startswith("You check one research paper")]
    assert len(claims_reqs) == 6 and all(r["params"]["model"] == world.cfg["claims"]["model"] for r in claims_reqs)
    led = world.s.get_json("job", "ledger/2026-12.json")[0]
    assert sum(v["usd"] for v in led["spend_items"].values() if v["kind"] == "cards") == pytest.approx(cs["usd"], abs=1e-4)
    # the next night: the check works; the held card ships without being written again
    world.model.claims_fail = False
    cards_written = world.batches.card_requests()
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    b2 = review_bundle(world, "2026-12-09")
    assert [CASES[c["paper"]["arxiv_id"]] for c in b2["cards"]] == ["fail"]
    assert b2["cards"][0]["claims"]["verdict"] == "supported"
    assert world.batches.card_requests() == cards_written
    assert world.s.get_json("job", "cards/carry.json")[0]["papers"] == {}


def test_a_claims_check_still_unanswered_at_the_deadline_is_held(world):
    """The claims round is cut by the morning deadline: the card is held for the next night, never
    shipped unchecked, and its claims batch is collected then."""
    def on_create(reqs):                                        # the claims round never ends tonight
        if any(r["params"].get("system", "").startswith("You check one research paper") for r in reqs):
            world.batches.hold = 10**6
    world.batches.on_create = on_create
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0                        # rounds 1-5 end in-run; claims round sent
    assert cards_stage(world)["status"] == "submitted" and cards_stage(world)["counts"]["rounds"] == 6
    assert run(world, "collect", 11) == 0                       # past the deadline: publish
    assert review_bundle(world)["cards"] == []
    carry = world.s.get_json("job", "cards/carry.json")[0]
    assert len(carry["papers"]) == 3 and {c["reason"] for c in carry["papers"].values()} == {"held"}
    assert len(carry["orphans"]) == 1                           # the claims batch, collected next night
    # next night: the cancelled claims batch has ended; its answers are used, nothing is re-written
    world.batches.on_create, world.batches.hold = None, 0
    cards_written = world.batches.card_requests()
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    assert len(review_bundle(world, "2026-12-09")["cards"]) == 3
    assert world.batches.card_requests() == cards_written


# ---- V7 equivalence ------------------------------------------------------------------------
def test_the_night_writes_the_same_card_as_v7s_synchronous_order(world, tmp_path):
    """The replay over batches must give exactly what V7's synchronous calls give, trim included."""
    world.model.long_idea = True
    cfg = world.cfg
    cc = cfg["cards"]
    meta = {"title": "Marmalade Lattice 1", "abstract": "An abstract.", "authors": ["A. Author"], "published": "2026-12-07",
            "journal_ref": "", "arxiv_id": "2612.00001", "url": "https://arxiv.org/abs/2612.00001", "signals": []}
    profile = "Strong in: maths."
    state = {"concepts": {}, "field_summary": {}}

    # V7, synchronously (eval/v7_eval.py prepare + check_attempt + run_gates). Every request is
    # recorded with the full parameters V7's make_ask sends (its output_config went as extra_body,
    # the same request body): model, max_tokens (V7: 8000 for Haiku, else 16000), system, the user
    # body, effort and the schema.
    v7_requests = []

    def sync_ask(model, effort):
        def ask(system, body, schema):
            params = {"model": model, "max_tokens": 8000 if model == "claude-haiku-5-5" else 16000,
                      "system": system, "messages": [{"role": "user", "content": body}],
                      "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}}}
            v7_requests.append(params)
            msg = world.model.answer(params)
            return json.loads(msg["content"][0]["text"])
        return ask
    ask = sync_ask(cc["checker_model"], "medium")
    concepts = context.pick_concepts(ask, profile, meta["title"], meta["abstract"], PAPER_TEXT.split("\n\n[", 1)[0],
                                     cc["max_concepts"])
    bg = context.background_for(ask, meta["title"], concepts, tmp_path)
    dm = pipeline._doc_meta(meta)
    docs, kinds = documents.build(dm, PAPER_TEXT, None, bg)
    names = [b["concept"] for b in bg]
    system = documents.system_prompt((config.PROMPTS / cc["prompt"]).read_text(encoding="utf-8"), profile,
                                     concept_state.field_summary("AI and ML", state),
                                     concept_state.status_block(names, state))
    card_req = documents.card_params(cc["model"], cc["max_tokens"], cc["effort"], system, docs)
    v7_requests.append(card_req)
    msg = world.model.answer(card_req)
    parsed = parse.parse(msg["content"])
    st = Counter()
    checks.span_check(ask, parsed, kinds, st)
    checks.uncited_rule(ask, parsed, kinds, st)
    over = checks.trim_slides(ask, parsed, cc["word_caps"], cc["cap_tolerance"], kinds, st)
    tags = {"field": "AI and ML", "year": "2026", "evidence": "preprint"}
    card = parse.as_card(parsed, tags)
    g = checks.gate(sync_ask(cc["gate_model"], "medium"), sync_ask(cc["hook_model"], cc["hook_effort"]), card,
                    parse.shown(card), profile, "- Heat storage: full", st, paper=documents.paper_context(dm))
    v7 = checks.outcome(parsed, g, over)
    assert st["trim_slides"] == 1 and v7["passed"]

    # the night: the same functions by replay, answered one round at a time
    ctx = pipeline.Ctx(cfg, profile, state, pipeline.NoClaims(), tmp_path, date(2026, 12, 8))
    paper = pipeline.new_paper("p1", {"key": "arxiv:2612.00001", "group": "ai_ml", "lane": "fresh",
                                      "why_picked": {"kind": "expert", "reason": "x"}}, meta)
    paper.update(status=pipeline.WORKING, text={"key_text": PAPER_TEXT, "path": "html", "how": ""})
    rounds, night_requests = 0, []
    while True:
        calls = pipeline.advance(paper, ctx)
        if paper["status"] != pipeline.WORKING:
            break
        assert calls.new, "a working paper must have calls to send"
        rounds += 1
        for k, params in calls.new.items():
            night_requests.append(params)
            paper["calls"]["results"][k] = world.model.answer(params)
    assert paper["status"] == pipeline.PASSED
    night_card = paper["card"]
    want = parse.as_card(parsed, tags)
    shown = lambda sl: " ".join(x["text"] for x in sl)          # noqa: E731
    hook = night_card["slides"][0]
    assert (shown(hook["headline"]), shown(hook["line"])) == (want["hook"]["headline"], want["hook"]["line"])
    assert [shown(night_card["slides"][i]["sentences"]) for i in (1, 2, 3)] == [want["idea"], want["how"], want["result"]]
    assert night_card["slides"][4]["connects"] == want["doors"]["connects_to"]
    assert night_card["checks"]["trimmed_slides"] == 1
    # the very same requests, parameter for parameter, plus one documented speculation: the parent
    # article's match, asked in the same round as the concept's own (rounds.py)
    canon = lambda ps: {json.dumps(x, sort_keys=True, ensure_ascii=False) for x in ps}   # noqa: E731
    extra = canon(night_requests) - canon(v7_requests)
    assert canon(v7_requests) <= canon(night_requests)
    assert len(extra) == 1 and json.loads(next(iter(extra)))["messages"][0]["content"].startswith("Concept: Energy")
    assert rounds == 7      # concepts, background, card, checks, trim, re-check of the trimmed sentence, gate


# ---- pieces --------------------------------------------------------------------------------
def test_stub_has_the_schemas_shape():
    assert stub(checks.GATE_SCHEMA) == {"understood": {"reason": "", "verdict": "yes"}, "undefined_terms": []}
    assert stub(checks.HOOK_SCHEMA)["hook_readable"]["verdict"] == "yes"
    assert stub(context.MATCH_SCHEMA) == {"reason": "", "match": False}


def test_calls_record_once_and_replay_from_the_cache():
    state = {}
    calls = Calls(state, {"default": 16000, "claude-haiku-5-5": 8000})
    ask = calls.ask("claude-haiku-5-5", "medium")
    assert ask("s", "b", context.MATCH_SCHEMA) == {"reason": "", "match": False}
    ask("s", "b", context.MATCH_SCHEMA)
    assert len(calls.new) == 1
    (k, params), = calls.new.items()
    assert params["max_tokens"] == 8000 and params["output_config"]["effort"] == "medium"
    state["results"][k] = {"content": [{"type": "text", "text": '{"reason": "r", "match": true}'}],
                           "stop_reason": "end_turn", "usage": {}}
    calls2 = Calls(state, {"default": 16000, "claude-haiku-5-5": 8000})
    assert calls2.ask("claude-haiku-5-5", "medium")("s", "b", context.MATCH_SCHEMA) == {"reason": "r", "match": True}
    assert not calls2.pending and request_key(params) == k


def test_rotate_follows_the_shares():
    picks = [{"key": f"a{i}", "group": "ai_ml"} for i in range(5)] + [{"key": f"q{i}", "group": "quantum"} for i in range(5)]
    chosen, rest = stage.rotate(picks, {"ai_ml": 0.283, "quantum": 0.075}, 5)
    assert [p["group"] for p in chosen].count("quantum") == 1 and len(rest) == 5


def test_papers_for_and_running_cost():
    assert stage.papers_for(8, 0.8) == 10 and stage.papers_for(0, 0.8) == 0 and stage.papers_for(1, 0.8) == 1
    cfg = config.load()
    led = {"cards_kept": {"2026-12-01": 10}, "spend_items": {"x": {"usd": 1.0, "kind": "cards"}}}
    assert stage.running_cost(led, cfg) is None                 # too few kept cards yet
    led["cards_kept"]["2026-12-02"] = 10
    assert stage.running_cost(led, cfg) == pytest.approx(0.05)


# ---- full text ----------------------------------------------------------------------------
class FakeHttp:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, expect_bytes=False, give_up_at=None, **kw):
        self.asked.append(url)
        v = self.pages.get(url)
        if isinstance(v, Exception) or v is None:
            from frontier_feed.http import HttpError
            raise v if isinstance(v, Exception) else HttpError("404", status=404, host="x")
        return v


JATS = b"""<article><front><article-meta><abstract><p>We show a thing.</p></abstract></article-meta></front>
<body><sec><title>Introduction</title><p>Intro <inline-formula><tex-math>x^2</tex-math></inline-formula>.</p></sec>
<sec><title>Results</title><p>It worked.</p><fig><caption><p>Figure one.</p></caption></fig></sec>
<sec><title>Methods</title><p>Hidden.</p></sec></body><back><ref-list><ref>R</ref></ref-list></back></article>"""


def test_journal_paper_text_comes_from_jats():
    http = FakeHttp({f"{fulltext.EUROPE_PMC}/PMC123/fullTextXML": JATS})
    st = Counter()
    t = REAL_FETCH(http, {"doi": "10.1/x", "pmcid": "PMC123", "abstract": "abs"}, st)
    assert t.path == "jats" and "$x^2$" in t.key_text and "Hidden" not in t.key_text and t.abstract == "We show a thing."
    assert st == Counter({"extracted:jats": 1})


def test_full_text_carries_the_limitations_section_for_the_claims_check(monkeypatch):
    """#38: the paper's limitations section, when key_sections doesn't pick it, is kept next to the
    key text (sections paths via extract.limitations_text, pypdf via limitations_from_text)."""
    body = "Only one sample was tested in one laboratory, so other samples may behave differently. " * 3
    secs = [("Abstract", "We show a thing."), ("Introduction", "Intro text. " * 20),
            ("Results", "We measured a thing carefully. " * 20), ("Limitations", body)]
    t = fulltext._from_sections(secs, "html")
    assert t.limits_text.startswith("Limitations\nOnly one sample") and "Only one sample" not in t.key_text
    raw = "1 Introduction\n" + "Intro. " * 50 + "\n2 Results\n" + "We measured it. " * 50 + \
          "\n5 Limitations\n" + body + "\nReferences\n[1] x"
    monkeypatch.setattr(fulltext.pdf, "pdf_bytes_text", lambda *a, **k: raw)
    monkeypatch.setattr(fulltext.pdf, "key_sections", lambda text: ("[RESULTS]\nWe measured it.", "results"))
    http = FakeHttp({"https://journal.example/p.pdf": b"%PDF-1.7 fake"})
    t = REAL_FETCH(http, {"doi": "10.1/x", "oa_pdf_url": "https://journal.example/p.pdf", "abstract": "abs"}, Counter())
    assert t.path == "pypdf" and t.limits_text.startswith("5 Limitations\nOnly one sample")


def test_arxiv_falls_back_in_order_and_ends_with_the_abstract():
    http = FakeHttp({})
    st = Counter()
    t = REAL_FETCH(http, {"arxiv_id": "2612.00001", "abstract": "An abstract."}, st)
    assert t.abstract_only and [u.rsplit("/", 2)[-2] for u in http.asked] == ["html", "e-print", "pdf"]
    assert st["extracted:abstract"] == 1 and st["extract_error:html:HttpError:404@x"] == 1
    assert REAL_FETCH(FakeHttp({}), {"doi": "10.1/x"}, st) is None and st["extract_failed"] == 1


def test_an_invalid_card_is_dropped_and_the_rest_publish(world, monkeypatch):
    real = pipeline._build

    def build(paper, *a, **k):
        card = real(paper, *a, **k)
        if paper["meta"]["arxiv_id"].endswith("2"):
            card["slides"][1]["sentences"][0]["text"] = " ".join(["word"] * 200)   # far over the idea cap
        return card
    monkeypatch.setattr(pipeline, "_build", build)
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    n = night_file(world)
    assert n["close_reason"] == "complete"
    pub = next(st for st in n["stages"] if st["name"] == "publish")["counts"]
    assert pub["invalid_card"] == 1 and pub["cards"] == 2 and len(review_bundle(world)["cards"]) == 2


def test_picks_wait_when_the_cards_stage_never_started(world):
    world.batches.hold = 0
    assert run(world, "submit", 0) == 0
    # the night runs into its deadline before the judge's turn: triage done, the rest skipped
    world.s.put_json("job", f"nights/{NIGHT}/picks.json", {"arxiv:2612.00001": {
        "key": "arxiv:2612.00001", "group": "ai_ml", "lane": "fresh",
        "why_picked": {"kind": "expert", "reason": "x"}, "criticism": None}})
    assert run(world, "collect", 11) == 0
    assert night_file(world)["close_reason"] == "deadline"
    assert list(world.s.get_json("job", "cards/carry.json")[0]["waiting"]) == ["arxiv:2612.00001"]


def test_a_paper_that_breaks_the_card_code_fails_alone(world, monkeypatch):
    real = pipeline.check_attempt

    def boom(calls, msg, inp, ctx):
        if "Lattice 3" in inp["paper_ctx"]:
            raise KeyError("unexpected shape")
        return real(calls, msg, inp, ctx)
    monkeypatch.setattr(pipeline, "check_attempt", boom)
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    cs = cards_stage(world)["counts"]
    assert cs["papers:failed"] == 1 and cs["failed:error_KeyError"] == 1 and cs["papers:passed"] == 2
    assert night_file(world)["close_reason"] == "complete"


# ---- review follow-ups (#81) ---------------------------------------------------------------
def state(world, n=NIGHT):
    return world.s.get_json("job", f"nights/{n}/cards.json")[0]


def test_the_profile_source_is_counted_and_the_example_profile_alerts(world):
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    assert cards_stage(world)["counts"]["profile:local"] == 1 and world.opened == []


def test_a_night_without_the_local_profile_alerts_once_and_still_publishes(world):
    (stage.ROOT / "config" / "reader_profile.local.yaml").unlink()
    world.batches.hold = 10**6
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    world.batches.hold = 0
    assert run(world, "collect", 2) == 0
    assert world.opened == [f"{stage.EXAMPLE_PROFILE_ALERT} ({NIGHT})"]        # once, not every run
    assert cards_stage(world)["counts"]["profile:example"] == 1 and len(review_bundle(world)["cards"]) == 3


def test_the_example_profile_alert_can_be_turned_off(world):
    (stage.ROOT / "config" / "reader_profile.local.yaml").unlink()
    world.cfg["cards"]["night"]["alert_on_example_profile"] = False
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    assert world.opened == [] and cards_stage(world)["counts"]["profile:example"] == 1


def _to_deadline(world):
    """Night 1 runs into its deadline with a cards round running: 3 papers carried."""
    assert run(world, "submit", 0) == 0
    world.batches.hold = 10**6
    assert run(world, "collect", 1) == 0
    bid = cards_stage(world)["batch"]
    assert run(world, "collect", 11) == 0
    return bid


def test_carried_papers_wait_while_their_cancelled_batch_is_still_running(world):
    world.batches.cancel_ends = False
    bid = _to_deadline(world)
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    cs = cards_stage(world, "2026-12-09")["counts"]
    assert cs["carried_waiting_on_batch"] == 3 and cs["papers"] == 0
    assert review_bundle(world, "2026-12-09")["cards"] == []
    world.batches.cancel_ends, world.batches.hold = True, 0     # now it has ended
    assert run(world, "submit", 48) == 0
    assert run(world, "collect", 49) == 0
    led = world.s.get_json("job", "ledger/2026-12.json")[0]
    assert f"{NIGHT}:cards:{bid}" in led["spend_items"] and len(review_bundle(world, "2026-12-10")["cards"]) == 3


def test_spend_is_booked_for_answers_whose_paper_is_gone(world):
    cards = stage.Cards(world.s, world.cfg)
    bid = world.batches.create([{"custom_id": "kgone", "params": {"model": "claude-haiku-5-5", "system": "Decide whether an encyclopedia",
                                                               "messages": [{"role": "user", "content": "x"}]}}])
    st = {"spend_usd": 0.0, "tokens": {"input": 0, "output": 0}}
    cards._ingest(NIGHT, bid.id, {"kgone": ["pidgone", "key", "claude-haiku-5-5"]}, {}, st)
    led = world.s.get_json("job", "ledger/2026-12.json")[0]
    assert st["spend_usd"] > 0 and led["spend_items"][f"{NIGHT}:cards:{bid.id}"]["usd"] > 0


def test_the_round_is_claimed_before_it_is_sent(world):
    seen = []

    def on_create(requests):
        if requests[0]["custom_id"].startswith("k"):
            r = state(world)["round"]
            seen.append((r["batch"], r["size"] == len(requests)))
    world.batches.on_create = on_create
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    assert seen and all(x == (None, True) for x in seen)


def _lose_the_batch_id(world):
    """A run sent the round and died before saving its id."""
    st = state(world)
    bid = st["round"]["batch"]
    st["round"]["batch"] = None
    world.s.put_json("job", f"nights/{NIGHT}/cards.json", st)
    return bid


def test_a_sent_round_whose_id_was_lost_is_adopted_not_sent_again(world):
    assert run(world, "submit", 0) == 0
    world.batches.hold = 10**6
    assert run(world, "collect", 1) == 0
    _lose_the_batch_id(world)
    sent = len(world.batches.created)
    world.batches.hold = 0
    assert run(world, "collect", 2) == 0
    assert night_file(world)["closed"] and len(review_bundle(world)["cards"]) == 3
    # the lost round was adopted: its requests were never sent a second time
    cids = [r["custom_id"] for reqs in list(world.batches.created.values())[1:] for r in reqs]
    assert len(cids) == len(set(cids)) and len(world.batches.created) > sent


def test_publish_adopts_and_cancels_a_claimed_round_whose_id_was_lost(world):
    assert run(world, "submit", 0) == 0
    world.batches.hold = 10**6
    assert run(world, "collect", 1) == 0
    bid = _lose_the_batch_id(world)
    assert run(world, "collect", 11) == 0                      # deadline
    assert world.batches.cancelled == [bid]
    assert world.s.get_json("job", "cards/carry.json")[0]["orphans"][0]["batch"] == bid


def test_carried_papers_and_waiting_picks_expire(world):
    _to_deadline(world)
    world.batches.hold = 0
    carry = world.s.get_json("job", "cards/carry.json")[0]
    for c in carry["papers"].values():
        c["since"] = "2026-12-05"                              # 4 nights before 9 Dec: past carry_max_nights (3)
    carry["orphans"] = []
    carry["waiting"] = {"arxiv:9999.00001": {"pick": {"key": "arxiv:9999.00001", "group": "ai_ml", "lane": "fresh"},
                                             "since": "2026-12-01"}}    # 8 nights: past pick_wait_nights (7)
    world.s.put_json("job", "cards/carry.json", carry)
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    cs = cards_stage(world, "2026-12-09")["counts"]
    assert cs["carried_expired"] == 3 and cs["waiting_expired"] == 1 and cs["papers"] == 0
    after = world.s.get_json("job", "cards/carry.json")[0]
    assert after["papers"] == {} and after["waiting"] == {}


def test_a_paper_carried_twice_keeps_its_first_carry_date(world):
    _to_deadline(world)
    world.ingest["papers"] = []
    world.batches.cancel_ends, world.batches.hold = True, 10**6
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0                      # resumed, still running
    assert run(world, "collect", 35) == 0                      # deadline again
    carry = world.s.get_json("job", "cards/carry.json")[0]
    assert len(carry["papers"]) == 3 and {c["since"] for c in carry["papers"].values()} == {NIGHT}


def test_a_carried_paper_already_carded_is_never_carded_again(world):
    _to_deadline(world)
    carry = world.s.get_json("job", "cards/carry.json")[0]
    one = next(iter(carry["papers"].values()))["paper"]["key"]
    world.s.put_json("job", "cards/carded.json", {one: NIGHT})    # published before a crash
    world.batches.hold = 0
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    cs = cards_stage(world, "2026-12-09")["counts"]
    assert cs["carried_already_carded"] == 1 and len(review_bundle(world, "2026-12-09")["cards"]) == 2


def test_papers_are_marked_carded_only_after_the_bundle_is_written(world, monkeypatch):
    real_put = world.s.put_json
    fail = {"on": True}

    def put(role, key, obj, **kw):
        if fail["on"] and role == "cards" and key.startswith("review/bundles/"):
            raise RuntimeError("storage down")
        return real_put(role, key, obj, **kw)
    monkeypatch.setattr(world.s, "put_json", put)
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 1                       # publish failed this run
    assert world.s.get_json("job", "cards/carded.json")[0] is None
    fail["on"] = False
    assert run(world, "collect", 2) == 0
    assert len(world.s.get_json("job", "cards/carded.json")[0]) == 3 and len(review_bundle(world)["cards"]) == 3


def test_a_run_does_not_poll_a_batch_it_cannot_expect_to_end(world):
    world.cfg["cards"]["night"]["round_minutes_estimate"] = 600     # rounds take hours: don't wait
    assert run(world, "submit", 0) == 0
    world.batches.hold = 10**6
    assert run(world, "collect", 1) == 0
    bid = cards_stage(world)["batch"]
    assert world.batches.polls[bid] == 1                            # looked once, didn't sit and poll
    world.cfg["cards"]["night"]["round_minutes_estimate"] = 1
    assert run(world, "collect", 2) == 0
    assert world.batches.polls[bid] > 3                             # worth waiting: polled in-run


def test_orphans_whose_status_cant_be_read_are_dropped_after_their_limit(world):
    cards = stage.Cards(world.s, world.cfg, client_factory=lambda: NS(messages=NS(batches=NS(
        retrieve=lambda bid: (_ for _ in ()).throw(RuntimeError("gone"))))))
    carry = {"papers": {}, "waiting": {}, "orphans": [{"night": NIGHT, "batch": "b1", "requests": {}}]}
    c = Counter()
    for _ in range(int(world.cfg["cards"]["night"]["orphan_max_failures"]) - 1):
        cards._orphans(carry, c)
        assert carry["orphans"]
    cards._orphans(carry, c)
    assert carry["orphans"] == [] and c["orphan_dropped"] == 1


# ---- PDF safety --------------------------------------------------------------------------
def test_byte_downloads_stop_past_their_cap():
    import httpx
    from frontier_feed.http import Http, HttpError
    big = httpx.MockTransport(lambda req: httpx.Response(200, content=b"%PDF" + b"0" * 5_000_000))
    with pytest.raises(HttpError) as e:
        Http(transport=big).get("https://example.org/p.pdf", expect_bytes=True, max_bytes=1_000_000)
    assert e.value.kind == "too_large"
    declared = httpx.MockTransport(lambda req: httpx.Response(200, headers={"content-length": "999999999"},
                                                              content=b"%PDF"))
    with pytest.raises(HttpError) as e:
        Http(transport=declared).get("https://example.org/p.pdf", expect_bytes=True, max_bytes=1_000_000)
    assert e.value.kind == "too_large"
    ok = httpx.MockTransport(lambda req: httpx.Response(200, content=b"%PDF small"))
    assert Http(transport=ok).get("https://example.org/p.pdf", expect_bytes=True, max_bytes=1_000_000) == b"%PDF small"


def test_pypdf_work_is_bounded_by_pages_and_time(monkeypatch):
    import io as _io
    import pypdf
    from frontier_feed.cards import pdf
    w = pypdf.PdfWriter()
    for _ in range(500):                                       # a long PDF
        w.add_blank_page(width=72, height=72)
    buf = _io.BytesIO()
    w.write(buf)
    calls = Counter()
    monkeypatch.setattr(pypdf.PageObject, "extract_text", lambda self, *a, **k: calls.update(["p"]) or "page text")
    pdf.pdf_bytes_text(buf.getvalue(), max_pages=80)
    assert calls["p"] == 80
    t = {"now": 0.0}

    def clock():                                               # every page "takes" 1 s
        t["now"] += 1.0
        return t["now"]
    calls.clear()
    pdf.pdf_bytes_text(buf.getvalue(), give_up_at=10.0, clock=clock)
    assert calls["p"] < 15


# ---- re-review follow-ups (#81) ------------------------------------------------------------
def test_a_streamed_body_without_a_length_stops_at_the_cap_and_at_give_up_at():
    import httpx
    from frontier_feed.http import Http, HttpError
    sent = Counter()

    def chunks():
        for _ in range(1000):                                  # ~1 GB if nobody stops it
            sent["chunks"] += 1
            yield b"0" * 1_000_000
    t = httpx.MockTransport(lambda req: httpx.Response(200, content=chunks()))
    with pytest.raises(HttpError) as e:
        Http(transport=t).get("https://example.org/p.pdf", expect_bytes=True, max_bytes=3_000_000)
    assert e.value.kind == "too_large" and sent["chunks"] <= 4
    clock = {"t": 0.0}

    def tick():
        clock["t"] += 1.0                                      # each check "takes" a second
        return clock["t"]
    sent.clear()
    t2 = httpx.MockTransport(lambda req: httpx.Response(200, content=chunks()))
    with pytest.raises(HttpError) as e:
        Http(transport=t2, clock=tick).get("https://example.org/p.pdf", expect_bytes=True, give_up_at=5.0)
    assert e.value.kind == "timeout" and sent["chunks"] < 10


def test_fetch_passes_the_download_limits_through():
    seen = {}

    class Rec(FakeHttp):
        def get(self, url, expect_bytes=False, give_up_at=None, max_bytes=None, **kw):
            seen[url.rsplit("/", 2)[-2]] = max_bytes
            return super().get(url, expect_bytes=expect_bytes, give_up_at=give_up_at)
    lim = {"pdf_max_bytes": 111, "source_max_bytes": 222, "xml_max_bytes": 333, "pdf_max_pages": 5}
    REAL_FETCH(Rec({}), {"arxiv_id": "2612.00001", "pmcid": "PMC1", "abstract": "a"}, Counter(), limits=lim)
    assert seen["e-print"] == 222 and seen["pdf"] == 111 and seen["PMC1"] == 333


def test_picks_the_pacer_did_not_start_still_alert(world):
    world.cfg["budget"]["cost_per_kept_card_usd"] = 100.0     # the pacer affords 0 cards
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    cs = cards_stage(world)["counts"]
    assert cs["pacer"]["cards"] == 0 and cs["papers"] == 0 and cs["picks_tonight"] == 3
    assert world.opened == [f"Night published no cards ({NIGHT})"]
    st = world.s.get_json("cards", "status.json")[0]
    assert not st["last_night"]["no_picks"]


def test_publish_keeps_a_young_claim_whose_batch_isnt_found_yet(world):
    assert run(world, "submit", 0) == 0
    world.batches.hold = 10**6
    assert run(world, "collect", 1) == 0
    bid = _lose_the_batch_id(world)
    world.batches.listed = False                               # the API doesn't list it (yet)
    assert run(world, "collect", 11) == 0                      # deadline, claim only seconds old
    pub = next(st for st in night_file(world)["stages"] if st["name"] == "publish")["counts"]
    assert pub["round_claim_pending"] == 1 and "round_never_sent" not in pub
    orphan = world.s.get_json("job", "cards/carry.json")[0]["orphans"][0]
    assert orphan["batch"] is None
    # next night it is listed: adopted, cancelled, its spend booked; the papers then resume
    world.batches.listed, world.batches.hold = True, 0
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    assert bid in world.batches.cancelled
    led = world.s.get_json("job", "ledger/2026-12.json")[0]
    assert f"{NIGHT}:cards:{bid}" in led["spend_items"] and len(review_bundle(world, "2026-12-09")["cards"]) == 3


def test_an_old_claim_with_no_batch_is_never_sent(world):
    assert run(world, "submit", 0) == 0
    world.batches.hold = 10**6
    assert run(world, "collect", 1) == 0
    _lose_the_batch_id(world)
    st = state(world)
    st["round"]["claimed_at"] = "2026-12-08T03:00:00+00:00"   # long ago
    world.s.put_json("job", f"nights/{NIGHT}/cards.json", st)
    world.batches.listed = False
    assert run(world, "collect", 11) == 0
    pub = next(x for x in night_file(world)["stages"] if x["name"] == "publish")["counts"]
    assert pub["round_never_sent"] == 1 and world.s.get_json("job", "cards/carry.json")[0]["orphans"] == []


@pytest.mark.parametrize("age,resumed", [(2, True), (3, False)])
def test_carry_expiry_boundary(world, age, resumed):
    _to_deadline(world)
    world.batches.hold = 0
    carry = world.s.get_json("job", "cards/carry.json")[0]
    since = (date(2026, 12, 9) - timedelta(days=age)).isoformat()
    for c in carry["papers"].values():
        c["since"] = since
    carry["orphans"] = []
    world.s.put_json("job", "cards/carry.json", carry)
    world.ingest["papers"] = []
    assert run(world, "submit", 24) == 0
    assert run(world, "collect", 25) == 0
    cs = cards_stage(world, "2026-12-09")["counts"]
    assert (cs.get("carried_resumed", 0) == 3) is resumed and (cs.get("carried_expired", 0) == 3) is not resumed


@pytest.mark.parametrize("age,taken", [(6, True), (7, False)])
def test_waiting_pick_expiry_boundary(world, age, taken):
    world.ingest["papers"] = []
    since = (date(2026, 12, 8) - timedelta(days=age)).isoformat()
    world.s.put_json("job", "cards/carry.json", {"papers": {}, "orphans": [], "waiting": {
        "arxiv:2612.00009": {"pick": {"key": "arxiv:2612.00009", "group": "ai_ml", "lane": "fresh"}, "since": since}}})
    assert run(world, "submit", 0) == 0
    assert run(world, "collect", 1) == 0
    cs = cards_stage(world)["counts"]
    assert (cs["picks_started"] == 1) is taken and (cs.get("waiting_expired", 0) == 1) is not taken


def test_an_orphan_claim_is_kept_while_young_and_dropped_once_old(world):
    world.batches.listed = False
    cards = stage.Cards(world.s, world.cfg, client_factory=lambda: NS(messages=NS(batches=world.batches)))
    young = datetime.now(timezone.utc).isoformat(timespec="seconds")
    carry = {"papers": {}, "waiting": {}, "orphans": [
        {"night": NIGHT, "batch": None, "requests": {}, "claimed_at": young, "size": 3},
        {"night": NIGHT, "batch": None, "requests": {}, "claimed_at": "2026-12-08T03:00:00+00:00", "size": 3}]}
    c = Counter()
    cards._orphans(carry, c)
    assert [o["claimed_at"] for o in carry["orphans"]] == [young] and c["round_never_sent"] == 1


def test_bundle_order_puts_downgraded_cards_after_the_rest():
    cards = [{"id": "a", "prior_score": 2.0}, {"id": "b", "prior_score": 3.5}, {"id": "c", "prior_score": 2.0},
             {"id": "d", "prior_score": 2.5}]
    assert [c["id"] for c in stage.bundle_order(cards)] == ["b", "d", "a", "c"]     # stable among equals
