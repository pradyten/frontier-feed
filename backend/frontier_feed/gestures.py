"""Reading gestures from the phone (#59): read the segments in the sync bucket, keep each gesture once.

The phone uploads JSONL segments to the `sync` bucket at `gestures/<device>/YYYY-MM-DD-<uuid>.jsonl`
(`schemas/gesture.schema.json`). A segment can repeat gestures from an earlier one (the phone
uploaded, then failed to mark them sent), so gestures are deduplicated by their `id`.

`ingest` is idempotent:
- `job/gestures/ingested.json` lists the segment keys already read, so each is fetched once;
- gestures are stored in monthly shards, `job/gestures/events/YYYY-MM.json` (by the gesture's UTC
  time), as {id: gesture}. A gesture always falls in the same shard, so a repeat is found there.
  Shards are written before the index, so a run that dies in between re-reads a few segments and
  adds nothing twice.

Everything is written with conditional puts, so two runs can't overwrite each other: the loser
raises `PreconditionFailed` before the index is written, so the next run reads its segments again.

The nightly job runs `ingest` in its submit run when `job.ingest_gestures` is true in
config/pipeline.yaml (off by default until it's confirmed that the job's storage token can read the
`sync` bucket).

Minimal on purpose: the ranker that reads these comes in M3. This module never logs or prints a
gesture, only counts (CLAUDE.md: never print gestures, even in the private job's logs).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache

from jsonschema import Draft202012Validator

from .config import ROOT
from .storage import Storage

SCHEMA_FILE = ROOT / "schemas" / "gesture.schema.json"
FORMAT = 1
PREFIX = "gestures/"
INDEX_KEY = "gestures/ingested.json"
SEGMENT_KEY_RE = re.compile(
    r"^gestures/(?P<device>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/"
    r"(?P<date>\d{4}-\d{2}-\d{2})-(?P<segment>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")
MAX_SEGMENT_BYTES = 4 * 1024 * 1024   # a real segment is a few KB (estimated); refuse anything far bigger
MAX_AT_MS = 4_102_444_800_000         # 2100-01-01 UTC, the schema's maximum for `at` and `created_at`


def shard_key(month: str) -> str:
    return f"gestures/events/{month}.json"


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@dataclass
class Segment:
    """One parsed segment. `problem` is set when the whole segment is unusable."""
    key: str
    device: str | None = None
    gestures: list[dict] = field(default_factory=list)
    bad_lines: int = 0
    problem: str | None = None


def parse_segment(key: str, data: bytes) -> Segment:
    """Checks a segment against the schema line by line. Bad lines are counted and skipped; a bad
    key, header or format makes the whole segment unusable. Never puts content in `problem`."""
    seg = Segment(key)
    m = SEGMENT_KEY_RE.match(key)
    if not m:
        seg.problem = "bad-key"
        return seg
    if len(data) > MAX_SEGMENT_BYTES:
        seg.problem = "too-large"
        return seg
    try:
        lines = [ln for ln in data.decode("utf-8").splitlines() if ln.strip()]
    except UnicodeDecodeError:
        seg.problem = "not-utf8"
        return seg
    try:
        first = json.loads(lines[0]) if lines else None
    except json.JSONDecodeError:
        first = None
    if isinstance(first, dict) and first.get("type") == "segment" and first.get("format") != FORMAT:
        seg.problem = "unknown-format"   # a newer phone: left for a newer job, never marked read
        return seg
    records = []
    for ln in lines:
        try:
            rec = json.loads(ln)
        except json.JSONDecodeError:
            rec = None
        if rec is None or not _validator().is_valid(rec):
            records.append(None)
        elif rec.get("type") == "gesture" and _month(rec["at"]) is None:
            records.append(None)      # a time the job can't place in a month (the schema should stop it)
        else:
            records.append(rec)
    header = records[0] if records else None
    if header is None or header.get("type") != "segment":
        seg.problem = "no-header"
        return seg
    if header["device"] != m["device"] or header["segment_id"] != m["segment"]:
        seg.problem = "key-mismatch"
        return seg
    seg.device = header["device"]
    for rec in records[1:]:
        if rec is None or rec.get("type") == "segment":
            seg.bad_lines += 1
        elif rec["type"] == "gesture":
            seg.gestures.append({k: v for k, v in rec.items() if k != "type"})
    return seg


def _month(at_ms: int) -> str | None:
    """The gesture's UTC month, or None for a time outside 1970..2100 (never raises: one bad
    gesture must not crash every night's ingest)."""
    if not isinstance(at_ms, int) or isinstance(at_ms, bool) or not 0 <= at_ms <= MAX_AT_MS:
        return None
    try:
        return datetime.fromtimestamp(at_ms / 1000, tz=timezone.utc).strftime("%Y-%m")
    except (OverflowError, OSError, ValueError):
        return None


def ingest(storage: Storage, now: datetime | None = None) -> dict:
    """Reads every new segment into the monthly shards. Returns counts only."""
    now = now or datetime.now(timezone.utc)
    index, index_etag = storage.get_json("job", INDEX_KEY)
    index = index or {"segments": {}}
    seen = index["segments"]

    new = {k: size for k, size in storage.list("sync", PREFIX) if k not in seen}
    counts = {"segments": 0, "bad_segments": 0, "unknown_format": 0, "bad_lines": 0, "gestures": 0, "duplicates": 0}
    by_month: dict[str, dict[str, dict]] = {}
    read: dict[str, dict] = {}
    for key in sorted(new):
        if new[key] > MAX_SEGMENT_BYTES:      # from the listing: never download it
            counts["segments"] += 1
            counts["bad_segments"] += 1
            read[key] = {"problem": "too-large"}
            continue
        obj = storage.get("sync", key)
        if obj is None:   # deleted since the list
            continue
        seg = parse_segment(key, obj.data)
        counts["segments"] += 1
        counts["bad_lines"] += seg.bad_lines
        if seg.problem == "unknown-format":
            counts["unknown_format"] += 1
            continue
        if seg.problem:
            counts["bad_segments"] += 1
            # Recorded, so a broken segment is reported once and never re-read in a loop.
            read[key] = {"problem": seg.problem}
            continue
        for g in seg.gestures:
            g["device"] = seg.device
            by_month.setdefault(_month(g["at"]), {}).setdefault(g["id"], g)
        read[key] = {"gestures": len(seg.gestures), "bad_lines": seg.bad_lines}

    for month, gestures in sorted(by_month.items()):
        shard, etag = storage.get_json("job", shard_key(month))
        shard = shard or {"events": {}}
        before = len(shard["events"])
        for gid, g in gestures.items():
            shard["events"].setdefault(gid, g)
        added = len(shard["events"]) - before
        counts["gestures"] += added
        if added:
            storage.put_json("job", shard_key(month), shard, **_cond(etag))
    # Everything read that wasn't new: repeats within this run and gestures stored by an earlier one.
    counts["duplicates"] = sum(r.get("gestures", 0) for r in read.values()) - counts["gestures"]

    if read:
        stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
        for key, info in read.items():
            seen[key] = {**info, "read_at": stamp}
        storage.put_json("job", INDEX_KEY, index, **_cond(index_etag))
    return counts


def _cond(etag: str | None) -> dict:
    return {"if_match": etag} if etag else {"if_none_match": True}


def load_events(storage: Storage, month: str) -> list[dict]:
    """One month's gestures, oldest first (for the ranker, M3)."""
    shard, _ = storage.get_json("job", shard_key(month))
    events = list((shard or {"events": {}})["events"].values())
    return sorted(events, key=lambda g: (g["at"], g["id"]))


def main() -> None:
    """`python -m frontier_feed.gestures`: ingest new segments and print counts (never gestures)."""
    from .storage import from_env
    print(json.dumps(ingest(from_env()), sort_keys=True))


if __name__ == "__main__":
    main()
