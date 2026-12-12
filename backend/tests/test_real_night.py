"""A real (non-dry) night end to end through job.main, the entry point the workflows call (#55).

The first real nights failed on every run (KeyError in open_nights): the stage tests used the
night's working files, the run-level tests used dry nights, and the two never met. Here only the
network edges are fakes (ingestion, the Anthropic batch client, the watch-list refresher); the
stage machine, storage layout, status, run log and ledger are the real ones.
"""

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from frontier_feed import alerts, job, night, watchlist
from frontier_feed.models import Candidate
from frontier_feed.storage import MemoryStorage

T0 = datetime(2026, 12, 8, 2, 50, tzinfo=timezone.utc)      # synthetic times throughout
NIGHT = "2026-12-08"
KEEP = {"item_type": "frontier", "in_scope": True, "junk_reason": "none", "hype": False}
DROP = {"item_type": "other", "in_scope": True, "junk_reason": "not_research", "hype": False}


def papers(n=3):
    return [Candidate(f"Paper {i}", "arxiv", arxiv_id=f"2612.0000{i}", categories=["cs.LG"],
                      abstract="A long enough abstract about a new learning method and its results.",
                      published=date(2026, 12, 7), in_firehose=True) for i in range(1, n + 1)]


class FakeBatches:
    """Stands in for client.messages.batches: verdicts by title, every batch ends at once."""

    def __init__(self):
        self.created: dict[str, list] = {}

    def create(self, requests):
        bid = f"msgbatch_{len(self.created) + 1}"
        self.created[bid] = requests
        return NS(id=bid)

    def retrieve(self, bid):
        return NS(id=bid, processing_status="ended", request_counts=NS(processing=0, succeeded=len(self.created[bid]),
                                                                          errored=0, canceled=0, expired=0))

    def list(self, limit=20):
        return NS(data=[])

    def results(self, bid):
        for r in self.created[bid]:
            body = DROP if "Paper 3" in r["params"]["messages"][0]["content"] else KEEP
            yield NS(custom_id=r["custom_id"], result=NS(type="succeeded", message=NS(
                content=[NS(type="text", text=json.dumps(body))], usage=NS(input_tokens=1600, output_tokens=40),
                stop_reason="end_turn")))


class FakeRefresher:
    failed = Counter()

    def openalex(self, rows):
        return {r["key"]: {"openalex": "W1", "cited_by": 0, "retracted": False, "accepted": None} for r in rows}

    def s2_counts(self, rows):
        return {r["key"]: {"influential": 0} for r in rows}

    def crossref(self, rows):
        return {}

    def hf(self, rows):
        return {r["key"]: {"models": 0, "datasets": 0, "spaces": 0} for r in rows}


@pytest.fixture
def world(monkeypatch):
    s, batches, opened, clock = MemoryStorage(), FakeBatches(), [], {"now": T0}
    monkeypatch.setattr(job, "from_env", lambda: s)
    monkeypatch.setattr(job, "utcnow", lambda: clock["now"])
    monkeypatch.setattr(alerts, "in_actions", lambda: False)
    monkeypatch.setattr(alerts, "open_issue", lambda t, b, labels=(): opened.append(t) or t)
    monkeypatch.setattr(alerts, "close_issues", lambda prefix, comment: 0)
    monkeypatch.setattr(night, "ingest", lambda cfg, nd, http=None, oa=None: (papers(), Counter(arxiv_new=3)))
    monkeypatch.setattr(night, "anthropic_client", lambda: NS(messages=NS(batches=batches)))
    monkeypatch.setattr(watchlist, "default_refresher", FakeRefresher)
    monkeypatch.delenv("FF_SCHEDULE", raising=False)
    monkeypatch.delenv("FF_RUN_STARTED", raising=False)
    return NS(s=s, batches=batches, opened=opened, clock=clock)


def status(s):
    return s.get_json("cards", "status.json")[0]


def test_real_night_submit_collect_watchlist_publish(world):
    s = world.s
    # submit: ingestion, the junk-filter batch, the night's working files; status written
    assert job.main(["submit"]) == 0
    assert list(world.batches.created) == ["msgbatch_1"] and len(world.batches.created["msgbatch_1"]) == 3
    keys = {k for k, _ in s.list("job", f"nights/{NIGHT}/")}
    assert {f"nights/{NIGHT}/triage-claim.json", f"nights/{NIGHT}/candidates.json"} <= keys
    assert status(s)["open_nights"] == [NIGHT] and status(s)["alerts"] == []
    # collect an hour later: verdicts read, survivors on the watch list, judge off, bundle published
    world.clock["now"] = T0 + timedelta(hours=1)
    assert job.main(["collect"]) == 0
    n, _ = s.get_json("job", f"nights/{NIGHT}.json")
    assert n["closed"] and n["close_reason"] == "complete"
    assert {st["name"]: st["status"] for st in n["stages"]} == {
        "triage": "done", "judge": "done", "watchlist": "done", "cards": "done", "publish": "done"}
    assert n["stages"][1]["counts"] == {"off": 1}
    rows = s.get_json("job", f"watchlist/{NIGHT}.json")[0]
    assert sorted(rows) == ["arxiv:2612.00001", "arxiv:2612.00002"]              # paper 3 dropped
    seen = s.get_json("job", "seen.json")[0]
    assert set(seen) == {"arxiv:2612.00001", "arxiv:2612.00002", "arxiv:2612.00003"}
    st = status(s)
    assert st["open_nights"] == [] and st["last_publish"]["night"] == NIGHT and st["alerts"] == []
    assert s.get_json("cards", f"bundles/{NIGHT}.json")[0] is not None
    # the next night doesn't re-send papers that have a verdict
    world.clock["now"] = T0 + timedelta(days=1)
    assert job.main(["submit"]) == 0
    assert len(world.batches.created) == 1                    # nothing new: no second batch
    assert world.opened == []
    log = s.get_json("job", "runlog/2026-12.json")[0]
    assert [r["kind"] for r in log["runs"]] == ["submit", "collect", "submit"]


def test_stuck_nights_close_at_the_deadline_and_a_bad_record_blocks_nothing(world):
    """The four nights stuck by the bug: triage submitted, never collected. After the fix the
    first collect past their deadline skips the rest, publishes empty and closes each."""
    s = world.s
    for i, d in enumerate(["2026-12-08", "2026-12-09"]):
        world.clock["now"] = T0 + timedelta(days=i)
        assert job.main(["submit"]) == 0
    s.put_json("job", "nights/2026-12-07.json", {"night": "2026-12-07"})       # a broken record
    world.clock["now"] = T0 + timedelta(days=3)
    assert job.main(["collect"]) == 0
    for d in ["2026-12-08", "2026-12-09"]:
        n, _ = s.get_json("job", f"nights/{d}.json")
        assert n["closed"] and n["close_reason"] == "deadline"
        assert [x["status"] for x in n["stages"]] == ["skipped", "skipped", "skipped", "skipped", "done"]
    assert status(s)["open_nights"] == []
    log = s.get_json("job", "runlog/2026-12.json")[0]
    assert "night 2026-12-07: record unreadable, skipped" in log["runs"][-1]["events"]


def test_one_failing_night_does_not_stop_the_others(world, monkeypatch):
    s = world.s
    for d in ["2026-12-08", "2026-12-09"]:                     # two nights open at once
        assert job.main(["submit", "--night", d]) == 0
    real_check = night.Triage.check

    def check(self, n, stage, now):
        if n["night"] == "2026-12-08":
            raise ValueError("boom")
        return real_check(self, n, stage, now)
    monkeypatch.setattr(night.Triage, "check", check)
    world.clock["now"] = T0 + timedelta(hours=1)
    assert job.main(["collect"]) == 1                          # still alerts
    assert world.opened == ["Nightly collect run failed (2026-12-08)"]
    later, _ = s.get_json("job", "nights/2026-12-09.json")
    assert later["closed"] and later["close_reason"] == "complete"     # advanced despite the other
    stuck, _ = s.get_json("job", "nights/2026-12-08.json")
    assert stuck["stages"][0]["failures"] == 1


def test_late_submit_alerts_and_every_run_logs_its_delay(world, monkeypatch):
    monkeypatch.setenv("FF_SCHEDULE", "41 2 * * *")
    monkeypatch.setenv("FF_RUN_STARTED", str(int((T0.replace(hour=4, minute=54)).timestamp())))
    world.clock["now"] = T0.replace(hour=4, minute=55)
    assert job.main(["submit"]) == 0
    assert world.opened == [f"Nightly submit started late ({NIGHT})"]
    assert "Nightly submit started late (2026-12-08)" in status(world.s)["alerts"]
    monkeypatch.setenv("FF_SCHEDULE", "41 3-9 * * *")
    monkeypatch.setenv("FF_RUN_STARTED", str(int((T0.replace(hour=5, minute=44)).timestamp())))
    world.clock["now"] = T0.replace(hour=5, minute=45)
    assert job.main(["collect"]) == 0
    log = world.s.get_json("job", "runlog/2026-12.json")[0]
    assert "started at least 133 min after its schedule" in log["runs"][0]["events"]
    assert "started at least 3 min after its schedule" in log["runs"][1]["events"]
    assert len(world.opened) == 1                              # collect delays are logged, not alerted
    # an on-time submit the next day closes the late alert
    closed = []
    monkeypatch.setattr(alerts, "close_issues", lambda prefix, comment: closed.append(prefix) or 1)
    monkeypatch.setenv("FF_SCHEDULE", "41 2 * * *")
    nxt = T0 + timedelta(days=1)
    monkeypatch.setenv("FF_RUN_STARTED", str(int(nxt.replace(hour=2, minute=45).timestamp())))
    world.clock["now"] = nxt.replace(hour=2, minute=46)
    assert job.main(["submit"]) == 0
    assert "Nightly submit started late" in closed


def test_scheduled_at():
    t = datetime(2026, 12, 8, 0, 30, tzinfo=timezone.utc)
    assert job.scheduled_at("41 2 * * *", t) == datetime(2026, 12, 7, 2, 41, tzinfo=timezone.utc)
    assert job.scheduled_at("41 3-9 * * *", t) == datetime(2026, 12, 7, 9, 41, tzinfo=timezone.utc)
    assert job.scheduled_at("11 0,7 * * *", t) == datetime(2026, 12, 8, 0, 11, tzinfo=timezone.utc)
    assert job.scheduled_at("41 2 * * 1-5", t) is None and job.scheduled_at("", t) is None
    assert job.scheduled_at("41 25 * * *", t) is None and job.scheduled_at("61 2 * * *", t) is None


def test_batch_spend_goes_to_the_ledger_once(world, monkeypatch):
    s = world.s
    assert job.main(["submit"]) == 0
    world.clock["now"] = T0 + timedelta(hours=1)
    assert job.main(["collect"]) == 0
    led, _ = s.get_json("job", "ledger/2026-12.json")
    # 3 requests x (1600 in x $0.05 + 40 out x $0.25) / 1e6
    assert led["spend_usd"] == 0.0003 and list(led["spend_items"]) == [f"{NIGHT}:triage:msgbatch_1"]
    from frontier_feed.jobstate import JobState, add_spend
    JobState(s).update_ledger(date(2026, 12, 8), lambda x: add_spend(x, f"{NIGHT}:triage:msgbatch_1", 0.0003, "triage"))
    assert s.get_json("job", "ledger/2026-12.json")[0]["spend_usd"] == 0.0003       # a re-run doesn't double it


def test_record_spend_is_idempotent(world, capsys):
    s = world.s
    args = ["record-spend", "--usd", "3.82", "--id", "console:2026-12-08..12", "--month", "2026-12",
            "--note", "Console figure; batches never collected (#55)"]
    assert job.main(args) == 0 and job.main(args) == 0
    assert job.main(["record-spend", "--usd", "nan", "--id", "x"]) == 2
    assert job.main(["record-spend", "--usd", "inf", "--id", "x"]) == 2
    led, _ = s.get_json("job", "ledger/2026-12.json")
    assert led["spend_usd"] == 3.82 and led["spend_items"]["console:2026-12-08..12"]["kind"] == "manual"
    assert "spend_usd 3.82" in capsys.readouterr().out
    assert job.main(["record-spend", "--usd", "1"]) == 2                    # an id is required


def test_unreadable_night_record_alerts(world):
    world.s.put_json("job", "nights/2026-12-07.json", {"night": "2026-12-07"})
    assert job.main(["collect"]) == 0
    assert world.opened == ["Night record unreadable (2026-12-07)"]
