"""The real night stages (M1a). #54 builds ingestion and the junk filter (the `triage` stage).

triage, on submit:
  ingest (arXiv yesterday + OpenAlex group lanes and preprints) -> merge -> free filters ->
  groups from metadata (paused fields dropped) -> abstract-less dropped -> already-seen dropped ->
  candidates written to the job bucket -> one Message Batch (junk filter) submitted.
triage, on collect:
  when the batch has ended, its verdicts are read and the survivors written to the job bucket.

Everything written goes to the private job bucket; logs and the night file hold counts only.

The arXiv harvest is resumable (#78): progress per (set, datestamp day) lives under
`nights/<night>/arxiv/`, so a later collect run continues where a failing or slow run stopped. While
units are left and the night isn't near its deadline, the stage WAITs instead of failing. A unit
that keeps failing (or is still open near the deadline) is given up: the night goes on with the
other sets and sources, logs `source arxiv:<set> failed (<status@host>)` and opens an alert.
If the deadline passes while units are still open (the stage is skipped there), the open units are
given up the same way, so the night records and alerts `Source failed: arXiv`, not only "no cards".

Only one run harvests a night at a time. Submit and collect are separate workflows with separate
concurrency groups, so they can overlap; the harvest takes a lease, `nights/<night>/arxiv/lease.json`
(owner run id + expiry), with a conditional put. A run that finds another run's live lease WAITs.

Submission is idempotent: before sending, the run claims `nights/<night>/triage-claim.json` with
a create-only put. A run that finds the claim adopts the batch recorded there; if the id was never
recorded (the run died just after sending), it looks for a batch of the same size created after the
claim, so a lost save can't pay for the night twice.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import time
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from . import alerts, curated, filters, groups, junk, merge, triage
from .jobstate import WAIT, JobState, add_spend, iso, parse_iso
from .models import Candidate
from .storage import PreconditionFailed, Storage
from .store import candidate_from_dict
from .ingest import arxiv as arxiv_mod

SEEN_KEY = "seen.json"
CLAIM_GRACE = timedelta(minutes=20)     # a claim this young may still be sending its batch


def _prefix(night: dict) -> str:
    return f"nights/{night['night']}/"


def cid_for(c: Candidate) -> str:
    """Deterministic custom_id (batch results are keyed by it, never by position)."""
    return "c" + hashlib.sha1(c.key.encode()).hexdigest()[:32]


# ---- ingestion ------------------------------------------------------------------------------
def arxiv_window(cfg: dict, night: date) -> tuple[list[date], date, date]:
    """The datestamp days harvested (a few, so a missed night doesn't lose arXiv papers; the seen
    list drops repeats) and the v1-date window kept."""
    y = night - timedelta(days=1)
    stamps = cfg["junk_filter"]["arxiv_stamp_days"]
    days = [y - timedelta(days=i) for i in range(stamps - 1, -1, -1)]
    return days, y - timedelta(days=7 + stamps), y


def make_http(cfg: dict):
    from .http import Http, RetryPolicy
    ao = cfg.get("arxiv_oai") or {}
    host = arxiv_mod.OAI_HOST
    return Http(min_interval={host: float(ao.get("min_interval_s", arxiv_mod.MIN_INTERVAL)), "api.openalex.org": 0.2},
                policies={host: RetryPolicy.from_cfg(ao.get("retry"))})


class HarvestPending(Exception):
    """The resumable arXiv harvest has units left and may still finish on a later run."""

    def __init__(self, left: int, total: int, busy: bool = False):
        super().__init__(f"{left} of {total} arxiv units left")
        self.left, self.total, self.busy = left, total, busy

    def note(self) -> str:
        if self.busy:
            return "arxiv harvest: another run is harvesting this night"
        return f"arxiv harvest: {self.left} of {self.total} units left"


def run_owner() -> str:
    """This run's id for the harvest lease: the Actions run id and attempt, else a random id."""
    rid = os.environ.get("GITHUB_RUN_ID")
    return f"gh-{rid}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}" if rid else f"local-{uuid.uuid4().hex[:12]}"


class HarvestStore:
    """arxiv.UnitStore in the job bucket, under the night's prefix. Paper metadata only."""

    def __init__(self, storage: Storage, night: dict):
        self.s, self.base = storage, _prefix(night) + "arxiv/"
        self._lease_etag: str | None = None

    # The lease: one harvesting run per night. Created with If-None-Match, taken over (expired, or
    # already ours) and released with If-Match on the etag read, so two runs can't both hold it.
    def acquire(self, owner: str, now: datetime, ttl: timedelta) -> bool:
        key = self.base + "lease.json"
        cur, etag = self.s.get_json("job", key)
        if cur and cur.get("owner") not in (None, owner) and parse_iso(cur["expires"]) > now:
            return False                         # another run's live lease
        body = {"owner": owner, "acquired": iso(now), "expires": iso(now + ttl)}
        try:
            self._lease_etag = self.s.put_json("job", key, body,
                                               **({"if_match": etag} if cur else {"if_none_match": True}))
        except PreconditionFailed:
            return False                         # another run took it between our read and put
        return True

    def release(self, now: datetime) -> None:
        if not self._lease_etag:
            return
        try:
            self.s.put_json("job", self.base + "lease.json", {"owner": None, "released": iso(now),
                                                              "expires": iso(now)}, if_match=self._lease_etag)
        except PreconditionFailed:
            pass                                 # it expired and another run took it: theirs now
        self._lease_etag = None

    def load(self) -> dict:
        return self.s.get_json("job", self.base + "progress.json")[0] or {}

    def save(self, progress: dict) -> None:
        self.s.put_json("job", self.base + "progress.json", progress)

    def load_records(self, unit: str) -> list[Candidate]:
        return [candidate_from_dict(d) for d in self.s.get_json("job", self.base + unit + ".json")[0] or []]

    def save_records(self, unit: str, records: list[Candidate]) -> None:
        self.s.put_json("job", self.base + unit + ".json", [_cand_dict(c) for c in records])


class ResumableArxiv:
    """The night's arXiv source: runs `arxiv.harvest_units` within this run's time budget, gives up
    units per config `arxiv_oai`, and returns the harvested candidates. Raises HarvestPending while
    units are left that a later run may still finish. `failed` maps a given-up set to its last error."""

    def __init__(self, store, cfg: dict, night: dict, now: datetime, clock=time.monotonic,
                 wall=None, owner: str | None = None):
        self.store, self.cfg, self.night, self.now, self.clock = store, cfg, night, now, clock
        self.wall = wall or (lambda: datetime.now(timezone.utc))   # real time, for the lease
        self.owner = owner or run_owner()
        self.failed: dict[str, str] = {}
        self.units = 0

    def _ao(self) -> dict:
        return self.cfg.get("arxiv_oai") or {}

    def expected_units(self) -> list[str]:
        days, _, _ = arxiv_window(self.cfg, date.fromisoformat(self.night["night"]))
        return [f"{s}/{d.isoformat()}" for s in self.cfg["scope"]["arxiv_sets"] for d in days]

    def __call__(self, http) -> list[Candidate]:
        ao = self._ao()
        ttl = timedelta(minutes=float(ao["lease_minutes"]))
        if not self.store.acquire(self.owner, self.wall(), ttl):
            raise HarvestPending(0, 0, busy=True)
        try:
            return self._harvest(http, ao)
        finally:
            self.store.release(self.wall())

    def _harvest(self, http, ao: dict) -> list[Candidate]:
        nd = date.fromisoformat(self.night["night"])
        days, d0, d1 = arxiv_window(self.cfg, nd)
        stop_at = self.clock() + 60 * float(ao.get("run_budget_minutes", 10))
        progress = arxiv_mod.harvest_units(
            http, self.cfg["scope"]["arxiv_sets"], days, d0, d1, self.store, today=self.now.date(),
            stop_at=stop_at, clock=self.clock,
            token_max_failed_runs=int(ao.get("token_max_failed_runs", arxiv_mod.TOKEN_MAX_FAILED_RUNS)))
        give_up_all = self.now >= parse_iso(self.night["deadline"]) - timedelta(
            hours=float(ao.get("give_up_hours_before_deadline", 3)))
        units = self._give_up(progress, give_up_all, int(ao.get("max_unit_failed_runs", 4)))
        self.units = len(units)
        left = sum(1 for u in units.values() if u["status"] == "pending")
        if left:
            raise HarvestPending(left, len(units))
        return self._collect(units)

    def _give_up(self, progress: dict, give_up_all: bool, max_failed_runs: int) -> dict:
        """Mark units given up (saved if any changed). Units the harvest never reached (its time
        budget ran out first) are counted too, so a late give-up can't skip them silently."""
        units = progress.setdefault("units", {})
        changed = False
        for uid in self.expected_units():
            if uid not in units:
                units[uid], changed = arxiv_mod.new_unit(), True
        for u in units.values():
            if u["status"] == "pending" and (give_up_all or u["failed_runs"] >= max_failed_runs):
                u["status"], changed = "failed", True
        if changed:
            self.store.save(progress)
        return units

    def _collect(self, units: dict) -> list[Candidate]:
        out = []
        for uid, u in units.items():
            if u["status"] == "failed":
                self.failed.setdefault(uid.split("/", 1)[0], u.get("last_error") or "not_reached")
            out.extend(self.store.load_records(uid))     # a failed unit keeps the pages it got
        return out

    def give_up_at_deadline(self) -> dict[str, str]:
        """The night's deadline passed with the harvest unfinished: every open unit is given up
        (no network). Returns the failed sets, as `failed`."""
        self._collect(self._give_up(self.store.load() or {}, True, 0))
        return self.failed


def one_shot_arxiv(cfg: dict, night: date):
    """The plain harvest (scripts and tests): all sets in one go, raising on a failure."""
    from .ingest import arxiv
    days, d0, d1 = arxiv_window(cfg, night)

    def run(http):
        return arxiv.harvest(http, cfg["scope"]["arxiv_sets"], d0, d1, until=days[-1], stamp_from=days[0])
    return run


def ingest(cfg: dict, night: date, http=None, oa=None, arxiv_source=None) -> tuple[list[Candidate], Counter]:
    """Yesterday's new arXiv papers in the harvested sets, and the group lanes' journal articles
    and preprints published in the look-back window, merged. Network calls only.
    `arxiv_source(http)` gives the arXiv candidates (default: the one-shot harvest); the night
    passes a ResumableArxiv, which may raise HarvestPending before any other source is called."""
    from .ingest.openalex import OpenAlex
    http = http or make_http(cfg)
    oa = oa or OpenAlex(http)
    stats: Counter = Counter()
    y = night - timedelta(days=1)
    seen_ax: dict[str, Candidate] = {}
    for c in (arxiv_source or one_shot_arxiv(cfg, night))(http):
        stats["arxiv_records"] += 1
        if c.versions > 1:
            stats["arxiv_revisions_skipped"] += 1
            continue
        seen_ax.setdefault(c.arxiv_id, c)
    ax = list(seen_ax.values())
    topics = oa.topics_for_arxiv([c.arxiv_id for c in ax])
    for c in ax:
        t = topics.get(c.arxiv_id)
        if t:
            c.topic_ids, c.topic_subfields = list(t[0]), list(t[1])
    stats["arxiv_new"] = len(ax)
    stats["arxiv_with_openalex_topics"] = sum(1 for c in ax if c.topic_ids)
    jr = []
    back = cfg["junk_filter"]["journal_lookback_days"]
    for lane, f in groups.journal_filters(cfg, y - timedelta(days=back - 1), y).items():
        n0 = len(jr)
        jr.extend(oa.works(f))
        stats[f"openalex:{lane}"] = len(jr) - n0
    merged = merge.merge(ax + jr)
    # the curated lane: commentary, editor picks, blogs, community, linked to papers (#55)
    try:
        refs, st = curated.signals(http, cfg, y - timedelta(days=cfg["curated"]["window_days"] - 1), y, oa)
        stats.update(st)
        merged, st = curated.attach(merged, refs, cfg, http, oa)
        stats.update({f"curated:{k}": v for k, v in st.items()})
        merged = merge.merge(merged)
    except Exception as e:                                  # noqa: BLE001 - the firehose still runs
        stats[f"curated_failed:{type(e).__name__}"] += 1
    from .ingest.openalex import usage_counts
    stats.update(usage_counts(oa, http))         # calls, list calls, cost, daily budget headers
    return merged, stats


def screen(cands: list[Candidate], cfg: dict, seen: dict) -> tuple[list[Candidate], Counter, dict]:
    """Free steps before the model: filters, groups (paused fields dropped), no abstract, seen.
    Papers already judged on an earlier night aren't sent again, but their new signals are
    returned ({key: [signal dicts]}) for the watch list."""
    out, stats, updates = [], Counter(), {}
    for c in cands:
        reason = filters.free_filter_reason(c, cfg)
        if not reason:
            c.group = groups.assign(c, cfg) or ""
            reason = None if c.group else "paused_field"
        reason = reason or junk.free_drop_reason(c, cfg)
        if not reason and c.key in seen:
            reason = "seen"
            if c.signals:
                updates[c.key] = [_sig(s) for s in c.signals]
        if reason:
            stats[f"dropped:{reason}"] += 1
            continue
        stats[f"to_junk_filter:{c.group}"] += 1
        out.append(c)
    return out, stats, updates


def _sig(s) -> dict:
    return {"tier": s.tier, "source": s.source, "url": s.url,
            "seen": s.seen.isoformat() if s.seen else None, "weight": s.weight}


# ---- the stage ------------------------------------------------------------------------------
class BatchOnlyClient:
    """The only Anthropic client a night stage gets. It exposes the Message Batches API and nothing
    else, so no night stage can call the regular, full-price Messages API: `client.messages.create`
    raises AttributeError (#55). Night work is never urgent; batches cost half."""

    def __init__(self, client):
        self.messages = _BatchesOnly(client.messages.batches)


class _BatchesOnly:
    __slots__ = ("batches",)

    def __init__(self, batches):
        self.batches = batches


def anthropic_client() -> BatchOnlyClient:
    import anthropic
    return BatchOnlyClient(anthropic.Anthropic())


class Triage:
    """Ingestion + the junk filter, on the night's stage machine (jobstate)."""
    name, final = "triage", False

    def __init__(self, storage: Storage, cfg: dict, client_factory=None, ingest_fn=None, clock=None,
                 mono=None):
        self.s, self.cfg = storage, cfg
        self.mono = mono or time.monotonic       # the run's time budget (arXiv harvest)
        # looked up now, not when the class is defined, so a run-level test can swap them in
        self.client_factory = client_factory or anthropic_client
        self.ingest_fn = ingest_fn or ingest
        self.clock = clock or (lambda: datetime.now(timezone.utc))   # the real time, for claims

    # submit side
    def start(self, night, stage, now):
        claim_key = _prefix(night) + "triage-claim.json"
        claim, claim_etag = self.s.get_json("job", claim_key)
        if claim:
            bid = self._adopt(claim, claim_key, now)
            if bid:
                return bid                       # a batch id, or WAIT
            # claimed, but no batch was ever created (the send failed): take the claim over
        nd = date.fromisoformat(night["night"])
        src = ResumableArxiv(HarvestStore(self.s, night), self.cfg, night, now, self.mono, wall=self.clock)
        try:
            cands, stats = self.ingest_fn(self.cfg, nd, arxiv_source=src)
        except HarvestPending as p:
            # a transient arXiv failure, a spent time budget, or another run harvesting: a later
            # collect run resumes
            stage["note"] = p.note()
            return WAIT
        stage.pop("note", None)
        seen, _ = self.s.get_json("job", SEEN_KEY)
        keep, st2, updates = screen(cands, self.cfg, seen or {})
        stats.update(st2)
        self._source_failures(night, stage, stats, src.failed)
        try:                                     # a curated source silent for too many nights alerts
            curated.source_health(self.s, self.cfg, night["night"], stats)
        except Exception as e:                   # noqa: BLE001 - bookkeeping never fails the night
            stats[f"curated_health_failed:{type(e).__name__}"] += 1
        self.s.put_json("job", _prefix(night) + "signals.json", updates)
        items = {cid_for(c): c for c in keep}
        stage["counts"] = {k: v for k, v in sorted(stats.items())}
        if not items:
            return None                                  # nothing new tonight: done, no batch
        cond = {"if_match": claim_etag} if claim else {"if_none_match": True}
        claimed_at = iso(self.clock())          # when the claim is written (ingestion took a while)
        try:
            etag = self.s.put_json("job", claim_key, {"claimed_at": claimed_at, "n": len(items), "batch": None},
                                   **cond)
        except PreconditionFailed:
            return WAIT                          # another run claimed it first
        # written only by the claim's winner, so it always matches the batch's custom_ids
        self.s.put_json("job", _prefix(night) + "candidates.json",
                        {cid: _cand_dict(c) for cid, c in items.items()})
        bid = triage.submit(self.client_factory(), junk.build_requests(items, self.cfg))
        try:
            self.s.put_json("job", claim_key, {"claimed_at": claimed_at, "n": len(items), "batch": bid},
                            if_match=etag)
        except PreconditionFailed:
            pass                                 # someone took the claim over; this batch is still ours
        return bid

    def _source_failures(self, night: dict, stage: dict, stats: Counter, failed: dict[str, str],
                         at_deadline: bool = False) -> None:
        """A source given up for the night: counted, named in the run log (the stage note) and
        alerted; the night still publishes what the other sources gave."""
        if not failed:
            return
        lines = []
        for name, err in sorted(failed.items()):
            stats[f"source_failed:arxiv:{name}"] += 1
            lines.append(f"source arxiv:{name} failed ({err})")
        stage["note"] = "; ".join(lines)
        how = ("The harvest was still open at the night's deadline, so the triage stage was skipped and "
               "nothing from tonight's ingestion reached the junk filter." if at_deadline else
               "The harvest retried it across the night's runs and gave up (config `arxiv_oai`); the night "
               "went on with the other sets and sources.")
        alerts.open_issue(
            f"Source failed: arXiv ({night['night']})",
            f"Night {night['night']}: " + "; ".join(lines) + f". {how} "
            "The run log in the job bucket has the counts.", labels=("bug",))

    def skip(self, night: dict, stage: dict, now: datetime) -> None:
        """Called when the deadline skips this stage. If the arXiv harvest was still open, its
        units are given up, recorded and alerted as `Source failed: arXiv` (#78 review)."""
        if stage["status"] != "pending":
            return
        src = ResumableArxiv(HarvestStore(self.s, night), self.cfg, night, now, self.mono, wall=self.clock)
        stats = Counter(stage.get("counts") or {})
        self._source_failures(night, stage, stats, src.give_up_at_deadline(), at_deadline=True)
        stage["counts"] = dict(sorted(stats.items()))

    def _adopt(self, claim: dict, claim_key: str, now: datetime) -> str | None:  # noqa: ARG002
        """The claimed batch's id; WAIT while a young claim may still be sending; None when the
        claim is old and no batch of its size was created after it (safe to send again)."""
        if claim.get("batch"):
            return claim["batch"]
        since = parse_iso(claim["claimed_at"])
        bid = find_batch(self.client_factory(), since, claim["n"])
        if bid:
            self.s.put_json("job", claim_key, {**claim, "batch": bid, "adopted": True})
            return bid
        return WAIT if self.clock() - since < CLAIM_GRACE else None

    # collect side
    def check(self, night, stage, now):
        client = self.client_factory()
        b = client.messages.batches.retrieve(stage["batch"])
        if b.processing_status != "ended":
            return False
        raw, _ = self.s.get_json("job", _prefix(night) + "candidates.json")
        if not raw:
            raise RuntimeError("triage batch ended but the night has no candidates file")
        cands = {cid: candidate_from_dict(d) for cid, d in raw.items()}
        model = self.cfg["junk_filter"]["model"]
        counts, usd, survivors = Counter(), 0.0, {}
        tokens = Counter()
        errored = set(cands)                     # until a verdict arrives
        for cid, text, usage, err in triage.stream_results(client, stage["batch"]):
            usd += triage.cost(usage, model, self.cfg)
            tokens.update({k: int((usage or {}).get(k) or 0) for k in ("input_tokens", "output_tokens")})
            c = cands.get(cid)
            if c is None:
                counts["unknown_result"] += 1
                continue
            v = None
            if text and not err:
                try:
                    v = junk.Verdict.from_json(text)
                except (ValueError, KeyError, TypeError):
                    err = "unparsable"
            if v is None:
                counts[f"errored:{c.group}"] += 1
                continue
            errored.discard(cid)
            if v.keep:
                counts[f"kept:{c.group}"] += 1
                survivors[cid] = {**_cand_dict(c), "key": c.key, "item_type": v.item_type, "hype": v.hype}
            else:
                counts[f"dropped:{v.drop_reason}"] += 1
        self.s.put_json("job", _prefix(night) + "survivors.json", survivors)
        # Seen = has a verdict. Marked here, not at sending, so an adopted batch's papers count too
        # and errored or expired ones are tried again the next night.
        judged = {cands[cid].key for cid in cands if cid not in errored}
        nd, keep_days = date.fromisoformat(night["night"]), self.cfg["junk_filter"]["seen_keep_days"]

        def mark(seen_now):
            cutoff = (nd - timedelta(days=keep_days)).isoformat()
            for k in [k for k, v in seen_now.items() if v < cutoff]:
                del seen_now[k]
            seen_now.update({k: night["night"] for k in judged})
        JobState(self.s).update_json(SEEN_KEY, mark, dict)
        JobState(self.s).update_ledger(date.fromisoformat(night["night"]), lambda led: add_spend(
            led, f"{night['night']}:triage:{stage['batch']}", usd, "triage", night["night"]))
        stage["counts"] = {**(stage.get("counts") or {}), **dict(sorted(counts.items())),
                           "survivors": len(survivors), "usd": round(usd, 4),
                           "input_tokens": tokens["input_tokens"], "output_tokens": tokens["output_tokens"]}
        return True


def find_batch(client, since: datetime, n: int) -> str | None:
    """A batch of `n` requests created just after a claim made at `since`: the batch a run sent
    and died before recording (#54). Shared by the triage and cards stages."""
    page = client.messages.batches.list(limit=20)     # newest first, one page
    for b in page.data:
        created = b.created_at if isinstance(b.created_at, datetime) else parse_iso(str(b.created_at))
        # sent within a minute or two of the claim, with the claim's size (another batch of
        # the same size in that window is the residual risk; noted on #54)
        if since - timedelta(minutes=1) <= created <= since + CLAIM_GRACE and _total(b) == n:
            return b.id
    return None


def _total(b) -> int:
    rc = b.request_counts
    return sum(getattr(rc, k, 0) or 0 for k in ("processing", "succeeded", "errored", "canceled", "expired"))


def _cand_dict(c: Candidate) -> dict:
    d = dataclasses.asdict(c)
    d["published"] = c.published.isoformat() if c.published else None
    for s in d["signals"]:
        s["seen"] = s["seen"].isoformat() if s.get("seen") else None
    return d


class NotBuilt:
    """A stage whose code lands in a later issue: finishes at once with no output."""
    final = False

    def __init__(self, name: str):
        self.name = name

    def start(self, night, stage, now):
        stage["counts"] = {"not_built": 1}
        return None

    def check(self, night, stage, now):
        return True
