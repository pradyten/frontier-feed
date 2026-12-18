"""Storage, job state and the nightly job runs (#53). No network: MemoryStorage and a fake clock."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from frontier_feed import alerts, config, job, jobstate, storage
from frontier_feed.storage import LocalStorage, MemoryStorage, PreconditionFailed

CFG = config.load()
T0 = datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc)


# ---- storage --------------------------------------------------------------------------------
@pytest.fixture(params=["memory", "local"])
def st(request, tmp_path):
    return MemoryStorage() if request.param == "memory" else LocalStorage(tmp_path)


def test_put_get_list_delete_and_meter(st):
    etag = st.put("job", "a/b.json", b"{}")
    assert st.get("job", "a/b.json").etag == etag
    assert st.get("job", "missing") is None
    assert st.list("job", "a/") == [("a/b.json", 2)]
    st.delete("job", "a/b.json")
    assert st.get("job", "a/b.json") is None
    # R2 classes: put and list are Class A, get is Class B, delete is free
    assert st.meter.as_dict() == {"class_a": 2, "class_b": 3, "bytes_written": 2}


def test_conditional_puts(st):
    e1 = st.put("job", "k", b"1", if_none_match=True)
    with pytest.raises(PreconditionFailed):
        st.put("job", "k", b"2", if_none_match=True)        # already exists
    e2 = st.put("job", "k", b"2", if_match=e1)
    with pytest.raises(PreconditionFailed):
        st.put("job", "k", b"3", if_match=e1)               # stale etag: someone wrote since
    assert st.get("job", "k").etag == e2


def test_unknown_role_and_escaping_keys(tmp_path):
    with pytest.raises(ValueError):
        MemoryStorage().get("other", "k")
    for key in ("../cards/x", "../jobx/a"):            # "jobx" shares the prefix "job"
        with pytest.raises(ValueError):
            LocalStorage(tmp_path).put("job", key, b"1")


def test_r2_from_env_needs_all_secrets(monkeypatch):
    for k in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("R2_ENDPOINT", "https://example.invalid")
    with pytest.raises(RuntimeError, match="R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY"):
        storage.from_env()


def test_r2_client_maps_conditional_errors(monkeypatch):
    """R2Storage passes IfMatch / IfNoneMatch and turns 412 into PreconditionFailed (stubbed client)."""
    from botocore.exceptions import ClientError
    r2 = storage.R2Storage("https://example.invalid", "id", "secret")
    calls = []

    class S3:
        def put_object(self, **kw):
            calls.append(kw)
            if kw.get("IfNoneMatch"):
                raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
            return {"ETag": '"abc"'}

        def get_object(self, **kw):
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
    r2.s3 = S3()
    assert r2.put("job", "k", b"1", if_match="xyz") == "abc"
    assert calls[0]["IfMatch"] == '"xyz"' and calls[0]["Bucket"] == "ff-job"
    with pytest.raises(PreconditionFailed):
        r2.put("job", "k", b"1", if_none_match=True)
    assert r2.get("cards", "nothing") is None


# ---- the night's stage machine --------------------------------------------------------------
def run(js, kind, now, night="2026-12-07"):
    if kind == "submit":
        return job.submit(js, CFG, now, night, dry_run=True)[1]
    return job.collect(js, CFG, now)


def test_dry_night_end_to_end():
    s = MemoryStorage()
    js = jobstate.JobState(s)
    assert "night 2026-12-07: triage: submitted" in run(js, "submit", T0)
    assert run(js, "collect", T0 + timedelta(minutes=10)) == ["night 2026-12-07: triage: still running"]
    ev = run(js, "collect", T0 + timedelta(minutes=21))
    assert ev == ["night 2026-12-07: triage: done", "night 2026-12-07: cards: submitted"]
    ev = run(js, "collect", T0 + timedelta(minutes=45))
    assert ev == ["night 2026-12-07: cards: done", "night 2026-12-07: publish: done",
                  "night 2026-12-07: night closed (complete)"]
    n, _ = js.load_night("2026-12-07")
    assert n["closed"] and n["close_reason"] == "complete" and n["published"]["cards"] == 0
    b, _ = s.get_json("cards", "bundles/2026-12-07.json")
    assert b == {"schema_version": "1", "run_date": "2026-12-07", "cards": []}
    index, _ = s.get_json("cards", "index.json")
    assert index["bundles"] == [{"date": "2026-12-07", "key": "bundles/2026-12-07.json", "cards": 0}]
    assert run(js, "collect", T0 + timedelta(hours=2)) == ["no open nights"]


def test_second_submit_the_same_night_does_nothing():
    js = jobstate.JobState(MemoryStorage())
    run(js, "submit", T0)
    assert run(js, "submit", T0 + timedelta(minutes=5)) == ["night 2026-12-07 already exists"]


def test_deadline_publishes_what_is_done_and_closes():
    js = jobstate.JobState(MemoryStorage())
    run(js, "submit", T0)
    deadline = T0 + timedelta(hours=CFG["job"]["deadline_hours"])
    ev = run(js, "collect", deadline + timedelta(minutes=1))
    assert "night 2026-12-07: triage: skipped at the deadline" in ev
    assert "night 2026-12-07: publish: done" in ev
    n, _ = js.load_night("2026-12-07")
    assert n["close_reason"] == "deadline" and n["published"]


def test_old_open_night_does_not_block_a_new_one():
    js = jobstate.JobState(MemoryStorage())
    run(js, "submit", T0)                                   # never collected
    t1 = T0 + timedelta(days=1)
    run(js, "submit", t1, night="2026-12-08")
    ev = run(js, "collect", t1 + timedelta(minutes=1))
    assert any("2026-12-07: night closed (deadline)" in e for e in ev)
    assert any("2026-12-08: triage: still running" in e for e in ev)


def test_two_runs_on_one_night_cannot_both_save():
    s = MemoryStorage()
    js = jobstate.JobState(s)
    run(js, "submit", T0)
    stale, etag = js.load_night("2026-12-07")
    run(js, "collect", T0 + timedelta(minutes=21))          # another run moves the night on
    with pytest.raises(PreconditionFailed):
        js.save_night(stale, etag)


def _break_publish(monkeypatch, times):
    calls = {"n": 0}
    real = job.Publish.start

    def start(self, night, stage, now):
        calls["n"] += 1
        if calls["n"] <= times:
            raise OSError("disk")
        return real(self, night, stage, now)
    monkeypatch.setattr(job.Publish, "start", start)


def test_crashed_stage_is_retried_by_the_next_run(monkeypatch):
    js = jobstate.JobState(MemoryStorage())
    run(js, "submit", T0)
    run(js, "collect", T0 + timedelta(minutes=21))         # triage done, cards submitted
    _break_publish(monkeypatch, times=1)
    with pytest.raises(job.StageFailed) as e:
        run(js, "collect", T0 + timedelta(minutes=45))     # cards done, then publish raises
    assert "night 2026-12-07: publish: failed (OSError), attempt 1" in e.value.events
    run(js, "collect", T0 + timedelta(hours=1))
    n, _ = js.load_night("2026-12-07")
    assert n["closed"] and n["published"]


def test_stage_that_always_raises_is_given_up(monkeypatch):
    js = jobstate.JobState(MemoryStorage())
    run(js, "submit", T0)
    run(js, "collect", T0 + timedelta(minutes=21))
    run(js, "collect", T0 + timedelta(minutes=30))         # cards still running
    _break_publish(monkeypatch, times=99)
    deadline = T0 + timedelta(hours=CFG["job"]["deadline_hours"], minutes=1)
    for i in range(CFG["job"]["max_stage_failures"]):
        with pytest.raises(job.StageFailed):
            run(js, "collect", deadline + timedelta(hours=i))
    n, _ = js.load_night("2026-12-07")
    assert n["closed"] and n["close_reason"] == "failed"
    assert [st["status"] for st in n["stages"]] == ["done", "skipped", "failed"]
    assert run(js, "collect", deadline + timedelta(hours=5)) == ["no open nights"]


# ---- ledger, meters, alerts -----------------------------------------------------------------
def test_ledger_adds_runs_and_projects_minutes():
    js = jobstate.JobState(MemoryStorage())
    for _ in range(3):
        js.update_ledger(date(2026, 12, 10), lambda led: jobstate.add_run(led, 5, {"class_a": 10, "class_b": 4}, 1000))
    led, _ = js.s.get_json("job", "ledger/2026-12.json")
    assert led["runs"] == 3 and led["actions_minutes"] == 15 and led["r2"]["class_a"] == 30
    m = jobstate.meters(led, date(2026, 12, 10))
    assert m.minutes_projected == round(15 / 10 * 31)


def _ledger(minutes=0, class_a=0, stored=0):
    led = jobstate.empty_ledger(date(2026, 12, 1))
    led["actions_minutes"], led["r2"]["class_a"], led["r2"]["max_stored_bytes"] = minutes, class_a, stored
    return led


def test_meter_alerts(monkeypatch):
    opened = []
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append((t, b)))
    day10 = datetime(2026, 12, 10, tzinfo=timezone.utc)
    assert job.check_meters(CFG, _ledger(minutes=300, class_a=1000), day10) == []
    t = job.check_meters(CFG, _ledger(minutes=500), day10)
    assert t == ["Actions minutes over the monthly alert line (2026-12)"]
    assert job.check_meters(CFG, _ledger(minutes=520), day10) == t          # same title as numbers move
    assert job.check_meters(CFG, _ledger(class_a=600_000), day10) == ["R2 use above 50% of the free tier (2026-12)"]
    assert job.check_meters(CFG, _ledger(stored=6 * 10**9), day10) == ["R2 use above 50% of the free tier (2026-12)"]
    # day 1: one evening's minutes don't project a month yet
    assert job.check_meters(CFG, _ledger(minutes=60), datetime(2026, 12, 1, tzinfo=timezone.utc)) == []
    assert len(opened) == 4 and "projected 1550" in opened[0][1]


def test_main_dry_night_writes_status_ledger_and_runlog(monkeypatch, capsys):
    s = MemoryStorage()
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: T0)
    monkeypatch.setattr(alerts, "in_actions", lambda: False)
    assert job.main(["submit", "--dry-run", "--night", "2026-12-07"]) == 0
    status, _ = s.get_json("cards", "status.json")
    assert status["open_nights"] == ["2026-12-07"] and status["alerts"] == []
    led, _ = s.get_json("job", "ledger/2026-12.json")
    assert led["runs"] == 1 and led["actions_minutes"] >= 1 and led["r2"]["class_a"] > 0
    log, _ = s.get_json("job", "runlog/2026-12.json")
    assert log["runs"][0]["kind"] == "submit"
    assert "submit: night 2026-12-07 created" in capsys.readouterr().out


def test_main_failure_alerts_and_exits_1(monkeypatch, capsys):
    s = MemoryStorage()
    monkeypatch.setattr(job, "from_env", lambda: s)
    opened = []
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append(t))
    monkeypatch.setattr(job, "collect", lambda *a: (_ for _ in ()).throw(KeyError("secret card text")))
    assert job.main(["collect"]) == 1
    out = capsys.readouterr()
    assert opened and opened[0].startswith("Nightly collect run failed (")
    assert "secret card text" not in out.out + out.err      # the message never reaches the log
    status, _ = s.get_json("cards", "status.json")
    assert status["alerts"] == ["collect run failed: KeyError"]


def test_storage_failure_still_alerts(monkeypatch):
    def broken():
        raise RuntimeError("missing environment variables")
    monkeypatch.setattr(job, "from_env", broken)
    opened = []
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append((t, b)))
    assert job.main(["submit", "--dry-run"]) == 1
    assert opened[0][0].startswith("Nightly submit run failed (") and "storage or set-up" in opened[0][1]


def test_watchdog_alerts_when_nothing_was_published(monkeypatch):
    """Collect runs keep status.json fresh even when submit never ran: the watchdog looks at the
    last publish instead."""
    s = MemoryStorage()
    s.put_json("cards", "status.json", {"updated": jobstate.iso(T0),
                                        "last_publish": {"at": jobstate.iso(T0 - timedelta(hours=40))}})
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: T0)
    opened = []
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append(t))
    assert job.main(["watchdog"]) == 0
    assert opened and opened[0].startswith("No night published in the last 30 hours")


def test_alerts_print_outside_actions(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert alerts.open_issue("t", "b") == "printed"
    assert "[alert] t" in capsys.readouterr().out


def test_alerts_dedupe_by_title(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GH_TOKEN", "x")
    calls = []

    class R:
        def __init__(self, out="", code=0):
            self.stdout, self.returncode = out, code

    def gh(*args):
        calls.append(args)
        return R(json.dumps([{"title": "Same title"}])) if args[1] == "list" else R()
    monkeypatch.setattr(alerts, "_gh", gh)
    assert alerts.open_issue("Same title", "b") == "exists"
    assert alerts.open_issue("New title", "b") == "opened"
    assert sum(a[1] == "create" for a in calls) == 1


# ---- gesture ingest in the submit run (#59) -----------------------------------------------------
def _gesture_segment(s):
    import uuid
    dev, seg = "8d0b6f3e-2a4c-4e1b-9f7a-0c5d3e2b1a90", str(uuid.uuid4())
    header = {"type": "segment", "format": 1, "segment_id": seg, "device": dev, "created_at": 1797508800000, "events": 1}
    g = {"type": "gesture", "id": "00000000-0000-4000-8000-000000000001", "card_id": "c1-c57226d1c69854ac",
         "kind": "save", "slide": 1, "at": 1797505200000, "tz_offset_min": 0}
    s.put("sync", f"gestures/{dev}/2026-12-17-{seg}.jsonl", (json.dumps(header) + "\n" + json.dumps(g) + "\n").encode())


def test_gesture_ingest_is_off_by_default():
    assert CFG["job"]["ingest_gestures"] is False
    s = MemoryStorage()
    _gesture_segment(s)
    assert job.ingest_gestures(s, CFG, T0) == ([], [])
    assert s.get_json("job", "gestures/ingested.json") == (None, None)


def test_gesture_ingest_when_on_logs_counts_only(monkeypatch):
    closed = []
    monkeypatch.setattr(alerts, "close_issues", lambda p, c: closed.append(p) or 0)
    s = MemoryStorage()
    _gesture_segment(s)
    cfg = {**CFG, "job": {**CFG["job"], "ingest_gestures": True}}
    events, active = job.ingest_gestures(s, cfg, T0)
    assert active == [] and events[0].startswith("gestures: 1 segments, 1 new, 0 repeats")
    assert "c1-" not in events[0] and "save" not in events[0]
    assert closed == [job.GESTURE_ALERT]


def test_a_gesture_ingest_failure_alerts_but_never_fails_the_run(monkeypatch):
    opened = []
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append((t, b)))
    monkeypatch.setattr(job.gestures, "ingest", lambda s, now: (_ for _ in ()).throw(PermissionError("AccessDenied ff-sync")))
    cfg = {**CFG, "job": {**CFG["job"], "ingest_gestures": True}}
    events, active = job.ingest_gestures(MemoryStorage(), cfg, T0)
    assert events == ["gesture ingest failed: PermissionError"] and active == [job.GESTURE_ALERT]
    assert opened[0][0] == job.GESTURE_ALERT and "ff-sync" not in opened[0][1]


def test_main_submit_runs_gesture_ingest_when_on(monkeypatch, capsys):
    s = MemoryStorage()
    _gesture_segment(s)
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: T0)
    monkeypatch.setattr(alerts, "in_actions", lambda: False)
    monkeypatch.setattr(job.config, "load", lambda: {**CFG, "job": {**CFG["job"], "ingest_gestures": True}})
    assert job.main(["submit", "--dry-run", "--night", "2026-12-07"]) == 0
    assert "gestures: 1 segments, 1 new" in capsys.readouterr().out
    assert len(job.gestures.load_events(s, "2026-12")) == 1
