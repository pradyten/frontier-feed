"""Gesture segments (#59): the schema contract with the phone, and idempotent ingestion."""

import json
import uuid
from datetime import datetime, timezone

import pytest
from jsonschema import Draft202012Validator

from frontier_feed import gestures
from frontier_feed.config import ROOT
from frontier_feed.storage import MemoryStorage

EXAMPLE = ROOT / "schemas" / "examples" / "gestures.example.jsonl"
DEVICE = "8d0b6f3e-2a4c-4e1b-9f7a-0c5d3e2b1a90"
NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


def lines(text: str) -> list[dict]:
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def gesture(n: int, **kw) -> dict:
    g = {"type": "gesture", "id": f"00000000-0000-4000-8000-{n:012x}", "card_id": "c1-c57226d1c69854ac",
         "kind": "save", "slide": 1, "at": 1797505200000 + n, "tz_offset_min": 0}
    g.update(kw)
    return g


def segment(gs: list[dict], seg_id: str | None = None, device: str = DEVICE, extra: list[str] = ()) -> tuple[str, bytes]:
    seg_id = seg_id or str(uuid.uuid4())
    header = {"type": "segment", "format": 1, "segment_id": seg_id, "device": device,
              "created_at": 1797508800000, "events": len(gs)}
    body = "\n".join([json.dumps(header)] + [json.dumps(g) for g in gs] + list(extra)) + "\n"
    return f"gestures/{device}/2026-12-17-{seg_id}.jsonl", body.encode()


def put(storage, key_data):
    storage.put("sync", key_data[0], key_data[1], content_type="application/x-ndjson")


# --- the contract -------------------------------------------------------------------------------

def test_schema_is_valid_and_the_example_passes():
    schema = json.loads(gestures.SCHEMA_FILE.read_text())
    Draft202012Validator.check_schema(schema)
    v = Draft202012Validator(schema)
    recs = lines(EXAMPLE.read_text())
    for rec in recs:
        assert not list(v.iter_errors(rec))
    assert recs[0]["type"] == "segment"
    assert recs[0]["events"] == sum(r["type"] == "gesture" for r in recs)


@pytest.mark.parametrize("bad", [
    {"note": "free text"},                                  # no extra fields, so no text
    {"detail": "a sentence the reader wrote"},              # detail is an enum
    {"card_id": "Some paper title"},
    {"prompt_version": "card v7 with spaces"},
    {"slide": 6},
    {"kind": "fascinating"},                                # double-tap was dropped
    {"kind": "long_press"},                                 # needs its choice
    {"kind": "long_press", "detail": "end"},                # a left detail on a long press
    {"kind": "left"},                                       # needs duration_ms
    {"kind": "save", "duration_ms": 5},                     # duration only on left
    {"kind": "save", "sentence": 1},                        # sentence only on source_opened
    {"kind": "save", "detail": "paper"},
])
def test_schema_rejects(bad):
    assert not gestures._validator().is_valid(gesture(1, **bad))


@pytest.mark.parametrize("ok", [
    {"kind": "left", "duration_ms": 1200, "quick": True},
    {"kind": "left", "duration_ms": 1200, "detail": "background"},
    {"kind": "source_opened", "sentence": 0, "detail": "background"},
    {"kind": "source_opened", "sentence": 3},
    {"kind": "long_press", "detail": "explain_again"},
])
def test_schema_accepts(ok):
    assert gestures._validator().is_valid(gesture(1, **ok))


# --- parsing ------------------------------------------------------------------------------------

def test_parse_counts_bad_lines_and_keeps_good_ones():
    key, data = segment([gesture(1), gesture(2)], extra=["not json", json.dumps(gesture(3, slide=9))])
    seg = gestures.parse_segment(key, data)
    assert seg.problem is None
    assert [g["id"][-1] for g in seg.gestures] == ["1", "2"]
    assert seg.bad_lines == 2


@pytest.mark.parametrize("change,problem", [
    (lambda k, d: ("gestures/x/y.jsonl", d), "bad-key"),
    (lambda k, d: (k, d.split(b"\n", 1)[1]), "no-header"),
    (lambda k, d: (k, d.replace(b'"format": 1', b'"format": 2')), "unknown-format"),
    (lambda k, d: (k.replace(DEVICE, "11111111-2222-4333-8444-555555555555"), d), "key-mismatch"),
    (lambda k, d: (k, b"\xff\xfe"), "not-utf8"),
])
def test_unusable_segments(change, problem):
    key, data = change(*segment([gesture(1)]))
    assert gestures.parse_segment(key, data).problem == problem


# --- ingestion ----------------------------------------------------------------------------------

def test_ingest_is_idempotent_and_dedupes_by_id():
    s = MemoryStorage()
    put(s, segment([gesture(1), gesture(2)]))
    put(s, segment([gesture(2), gesture(3)]))           # a retried upload repeats gesture 2
    first = gestures.ingest(s, NOW)
    assert first == {"segments": 2, "bad_segments": 0, "unknown_format": 0, "bad_lines": 0, "gestures": 3, "duplicates": 1}

    again = gestures.ingest(s, NOW)
    assert again == {"segments": 0, "bad_segments": 0, "unknown_format": 0, "bad_lines": 0, "gestures": 0, "duplicates": 0}
    events = gestures.load_events(s, "2026-12")
    assert [e["id"][-1] for e in events] == ["1", "2", "3"]
    assert all(e["device"] == DEVICE and "type" not in e for e in events)


def test_later_segments_add_to_the_shard():
    s = MemoryStorage()
    put(s, segment([gesture(1)]))
    gestures.ingest(s, NOW)
    put(s, segment([gesture(1), gesture(4)]))
    assert gestures.ingest(s, NOW)["gestures"] == 1
    assert len(gestures.load_events(s, "2026-12")) == 2


def test_a_crash_before_the_index_adds_nothing_twice():
    s = MemoryStorage()
    put(s, segment([gesture(1), gesture(2)]))
    gestures.ingest(s, NOW)
    s.delete("job", gestures.INDEX_KEY)                  # as if the run died after the shards
    counts = gestures.ingest(s, NOW)
    assert counts["segments"] == 1 and counts["gestures"] == 0 and counts["duplicates"] == 2
    assert len(gestures.load_events(s, "2026-12")) == 2


def test_gestures_go_to_their_utc_month():
    s = MemoryStorage()
    jan = int(datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc).timestamp() * 1000)
    put(s, segment([gesture(1), gesture(2, at=jan)]))
    gestures.ingest(s, NOW)
    assert len(gestures.load_events(s, "2026-12")) == 1
    assert len(gestures.load_events(s, "2027-01")) == 1


def test_a_broken_segment_is_recorded_once():
    s = MemoryStorage()
    key, _ = segment([gesture(1)])
    s.put("sync", key, b"garbage")
    assert gestures.ingest(s, NOW)["bad_segments"] == 1
    assert gestures.ingest(s, NOW)["bad_segments"] == 0
    index, _ = s.get_json("job", gestures.INDEX_KEY)
    assert index["segments"][key]["problem"] == "no-header"


def test_other_objects_in_the_sync_bucket_are_left_alone():
    s = MemoryStorage()
    s.put("sync", f"state/{DEVICE}/latest.json", b"{}")
    assert gestures.ingest(s, NOW)["segments"] == 0


def test_a_newer_format_is_left_for_a_newer_job():
    s = MemoryStorage()
    key, data = segment([gesture(1)])
    s.put("sync", key, data.replace(b'"format": 1', b'"format": 2'))
    assert gestures.ingest(s, NOW)["unknown_format"] == 1
    assert gestures.ingest(s, NOW)["unknown_format"] == 1     # not marked read
    assert s.get_json("job", gestures.INDEX_KEY) == (None, None)
