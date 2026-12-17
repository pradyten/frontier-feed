"""The real night stages (M1a). #54 builds ingestion and the junk filter (the `triage` stage).

triage, on submit:
  ingest (arXiv yesterday + OpenAlex group lanes and preprints) -> merge -> free filters ->
  groups from metadata (paused fields dropped) -> abstract-less dropped -> already-seen dropped ->
  candidates written to the job bucket -> one Message Batch (junk filter) submitted.
triage, on collect:
  when the batch has ended, its verdicts are read and the survivors written to the job bucket.

Everything written goes to the private job bucket; logs and the night file hold counts only.

Submission is idempotent: before sending, the run claims `nights/<night>/triage-claim.json` with
a create-only put. A run that finds the claim adopts the batch recorded there; if the id was never
recorded (the run died just after sending), it looks for a batch of the same size created after the
claim, so a lost save can't pay for the night twice.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from . import curated, filters, groups, junk, merge, triage
from .jobstate import WAIT, JobState, add_spend, iso, parse_iso
from .models import Candidate
from .storage import PreconditionFailed, Storage
from .store import candidate_from_dict

SEEN_KEY = "seen.json"
CLAIM_GRACE = timedelta(minutes=20)     # a claim this young may still be sending its batch


def _prefix(night: dict) -> str:
    return f"nights/{night['night']}/"


def cid_for(c: Candidate) -> str:
    """Deterministic custom_id (batch results are keyed by it, never by position)."""
    return "c" + hashlib.sha1(c.key.encode()).hexdigest()[:32]


# ---- ingestion ------------------------------------------------------------------------------
def ingest(cfg: dict, night: date, http=None, oa=None) -> tuple[list[Candidate], Counter]:
    """Yesterday's new arXiv papers in the harvested sets, and the group lanes' journal articles
    and preprints published in the look-back window, merged. Network calls only."""
    from .http import Http
    from .ingest import arxiv
    from .ingest.openalex import OpenAlex
    http = http or Http(min_interval={"oaipmh.arxiv.org": arxiv.MIN_INTERVAL, "api.openalex.org": 0.2})
    oa = oa or OpenAlex(http)
    stats: Counter = Counter()
    y = night - timedelta(days=1)
    seen_ax: dict[str, Candidate] = {}
    # a few datestamp days, so a missed night doesn't lose arXiv papers; the seen list drops repeats
    stamps = cfg["junk_filter"]["arxiv_stamp_days"]
    for c in arxiv.harvest(http, cfg["scope"]["arxiv_sets"], y - timedelta(days=7 + stamps), y, until=y,
                           stamp_from=y - timedelta(days=stamps - 1)):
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
        refs, st = curated.signals(http, cfg, y - timedelta(days=cfg["curated"]["window_days"] - 1), y)
        stats.update(st)
        merged, st = curated.attach(merged, refs, cfg, http, oa)
        stats.update({f"curated:{k}": v for k, v in st.items()})
        merged = merge.merge(merged)
    except Exception as e:                                  # noqa: BLE001 - the firehose still runs
        stats[f"curated_failed:{type(e).__name__}"] += 1
    stats["openalex_usd_x1e4"] = round(oa.cost_usd * 1e4)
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

    def __init__(self, storage: Storage, cfg: dict, client_factory=None, ingest_fn=None, clock=None):
        self.s, self.cfg = storage, cfg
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
        cands, stats = self.ingest_fn(self.cfg, nd)
        seen, _ = self.s.get_json("job", SEEN_KEY)
        keep, st2, updates = screen(cands, self.cfg, seen or {})
        stats.update(st2)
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

    def _adopt(self, claim: dict, claim_key: str, now: datetime) -> str | None:  # noqa: ARG002
        """The claimed batch's id; WAIT while a young claim may still be sending; None when the
        claim is old and no batch of its size was created after it (safe to send again)."""
        if claim.get("batch"):
            return claim["batch"]
        since = parse_iso(claim["claimed_at"])
        page = self.client_factory().messages.batches.list(limit=20)     # newest first, one page
        for b in page.data:
            created = b.created_at if isinstance(b.created_at, datetime) else parse_iso(str(b.created_at))
            # sent within a minute or two of the claim, with the claim's size (another batch of
            # the same size in that window is the residual risk; noted on #54)
            if since - timedelta(minutes=1) <= created <= since + CLAIM_GRACE and _total(b) == claim["n"]:
                self.s.put_json("job", claim_key, {**claim, "batch": b.id, "adopted": True})
                return b.id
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
