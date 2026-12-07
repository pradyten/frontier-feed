"""The nightly job's entry point: python -m frontier_feed.job submit | collect | watchdog [--dry-run]

- submit   (evening): creates tonight's night file and starts its first stage.
- collect  (hourly):  advances every open night; publishes and closes at the deadline.
- watchdog (morning): alerts if no run has updated cards/status.json recently.

Every run records its Actions minutes and R2 operations in the month's ledger, writes
cards/status.json, and raises alerts (plan section 9). Output is counts, stage names and error
classes only: never card text, gestures or the reader profile (CLAUDE.md).

Real nights run ingestion and the junk filter (`triage`, #54, night.py); the cards stage comes in
#57, so until then a real night publishes an empty bundle. --dry-run nights use fake batches that
end after a set time and make no network or LLM calls (#53).
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone

from . import alerts, bundle, config
from .jobstate import (JobState, add_run, advance, iso, meters, new_night, parse_iso, record_failure,
                       utcnow)
from .storage import PreconditionFailed, Storage, from_env

STATUS_KEY = "status.json"
INDEX_KEY = "index.json"


# ---- stages ---------------------------------------------------------------------------------
class DryBatch:
    """Stands in for a Message Batch: 'ends' a set number of minutes after it starts."""
    final = False

    def __init__(self, name: str, minutes: float):
        self.name, self.minutes = name, minutes

    def start(self, night, stage, now):
        stage["ready_at"] = iso(now + timedelta(minutes=self.minutes))
        return f"dry-{self.name}-{night['night']}"

    def check(self, night, stage, now):
        if now < parse_iso(stage["ready_at"]):
            return False
        stage["counts"] = {"items": 0}
        return True


class Publish:
    """Writes the night's bundle (validated by check_bundle) and adds it to cards/index.json."""
    name, final = "publish", True

    def __init__(self, storage: Storage, cfg: dict):
        self.s, self.cfg = storage, cfg

    def start(self, night, stage, now):
        cards: list[dict] = []                  # dry run: no cards; M1a-6 fills this
        b = bundle.make_bundle(cards, datetime.fromisoformat(night["night"]).date())
        problems = bundle.check_bundle(b, self.cfg["cards"]["word_caps"], self.cfg["cards"]["cap_tolerance"])
        if problems:
            raise RuntimeError(f"bundle failed check_bundle: {len(problems)} problems")
        key = f"bundles/{night['night']}.json"
        self.s.put_json("cards", key, b)
        index, etag = self.s.get_json("cards", INDEX_KEY)
        index = index or {"bundles": []}
        index["bundles"] = [x for x in index["bundles"] if x["date"] != night["night"]]
        index["bundles"].append({"date": night["night"], "key": key, "cards": len(cards)})
        index["bundles"].sort(key=lambda x: x["date"])
        self.s.put_json("cards", INDEX_KEY, index)
        night["published"] = {"at": iso(now), "cards": len(cards), "key": key}
        stage["counts"] = {"cards": len(cards)}
        return None


def stages(storage: Storage, cfg: dict, dry_run: bool) -> list:
    if not dry_run:
        from . import night
        from .judge_day0 import Judge
        from .watchlist import Watchlist
        return [night.Triage(storage, cfg), Judge(storage, cfg), Watchlist(storage, cfg),
                night.NotBuilt("cards"), Publish(storage, cfg)]
    m = cfg["job"]["dry_run_batch_minutes"]
    return [DryBatch("triage", m["triage"]), DryBatch("cards", m["cards"]), Publish(storage, cfg)]


# ---- runs -----------------------------------------------------------------------------------
def run_started() -> datetime:
    """When the Actions job began: FF_RUN_STARTED (epoch seconds, set by the workflow's first step),
    so checkout and install count too; else this process's start."""
    t = os.environ.get("FF_RUN_STARTED")
    return datetime.fromtimestamp(int(t), timezone.utc) if t and t.isdigit() else _PROCESS_START


_PROCESS_START = utcnow()


def submit(js: JobState, cfg: dict, now: datetime, night: str, dry_run: bool) -> tuple[str, list[str]]:
    st = stages(js.s, cfg, dry_run)
    if js.create_night(new_night(night, st, now, cfg["job"]["deadline_hours"], dry_run)) is None:
        return night, [f"night {night} already exists"]
    return night, [f"night {night} created"] + _advance_one(js, cfg, night, now)


def _advance_one(js: JobState, cfg: dict, name: str, now: datetime) -> list[str]:
    """Advance one night and save it conditionally.

    Design note for the real stages (M1a-3..6): a stage's start() has side effects (it submits a
    batch) before the conditional save. Overlapping runs are prevented by the workflows'
    concurrency groups; real stages must also make submission idempotent (deterministic batch
    custom_ids, and checking for an existing batch before submitting) so a run that loses the save
    can't double-spend."""
    n, etag = js.load_night(name)
    if not n or n["closed"]:
        return []
    try:
        events = advance(n, stages(js.s, cfg, n["dry_run"]), now)
    except Exception as e:
        # keep this run's progress before the raise (stages done or skipped); the raising stage's
        # own entry is unchanged, because the exception came before its update
        events = record_failure(n, now, getattr(e, "stage", ""), type(e).__name__,
                                cfg["job"]["max_stage_failures"])
        try:
            js.save_night(n, etag)
        except PreconditionFailed:
            pass
        raise StageFailed([f"night {name}: {x}" for x in events]) from e
    try:
        js.save_night(n, etag)
    except PreconditionFailed:
        return [f"night {name}: another run saved it first; left to that run"]
    return [f"night {name}: {e}" for e in events]


class StageFailed(Exception):
    """A stage raised; its failure is recorded on the night. Carries the run-log events."""

    def __init__(self, events: list[str]):
        super().__init__("stage failed")
        self.events = events


def collect(js: JobState, cfg: dict, now: datetime) -> list[str]:
    events = []
    for name in js.open_nights():
        events += _advance_one(js, cfg, name, now)
    return events or ["no open nights"]


def write_status(s: Storage, js: JobState, now: datetime, kind: str, ledger: dict, active: list[str]) -> None:
    """cards/status.json for the phone's status screen (plan section 9)."""
    status, _ = s.get_json("cards", STATUS_KEY)
    status = status or {}
    last = None
    for name in sorted(k.removeprefix("nights/").removesuffix(".json") for k, _ in s.list("job", "nights/"))[-3:]:
        n, _ = js.load_night(name)
        if n and n.get("published"):
            last = {"night": name, **n["published"]}
    m = meters(ledger, now.date())
    status.update({
        "updated": iso(now), "last_run": kind, "last_publish": last or status.get("last_publish"),
        "open_nights": js.open_nights(), "alerts": active,
        "meters": {"r2_share_of_free_tier": {k: round(v, 4) for k, v in m.r2_share.items()},
                   "actions_minutes": m.minutes, "actions_minutes_projected": m.minutes_projected},
    })
    s.put_json("cards", STATUS_KEY, status)


def check_meters(cfg: dict, ledger: dict, now: datetime) -> list[str]:
    """Alerts for R2 use and Actions minutes (DECISIONS #48). Returns the active alert titles."""
    j, m = cfg["job"], meters(ledger, now.date())
    # Titles are fixed per month (numbers go in the body), so the alert is deduplicated by title.
    titles = []
    worst = max(m.r2_share, key=m.r2_share.get)
    if m.r2_share[worst] >= j["r2_alert_share"]:
        titles.append(f"R2 use above {j['r2_alert_share']:.0%} of the free tier ({ledger['month']})")
    if m.minutes > j["minutes_alert"] or (now.day >= j["min_days_for_projection"]
                                          and m.minutes_projected > j["minutes_alert"]):
        titles.append(f"Actions minutes over the monthly alert line ({ledger['month']})")
    for t in titles:
        alerts.open_issue(t, f"Ledger {ledger['month']}: {m.minutes} Actions minutes so far, projected "
                             f"{m.minutes_projected} (alert line {j['minutes_alert']}, target "
                             f"{j['minutes_target']}). R2 shares of the free tier: "
                             + ", ".join(f"{k} {v:.1%}" for k, v in m.r2_share.items())
                             + ".\n\nPlan section 2 (minutes) and 4 (R2) say what to cut first.")
    return titles


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m frontier_feed.job")
    ap.add_argument("kind", choices=["submit", "collect", "watchdog"])
    ap.add_argument("--dry-run", action="store_true", help="fake batches, no LLM calls (#53)")
    ap.add_argument("--night", help="night date YYYY-MM-DD (default: today, UTC)")
    a = ap.parse_args(argv)
    now = utcnow()
    try:
        return _run(a, now)
    except Exception as e:                      # noqa: BLE001 - storage or config failed: still alert
        _report_failure(a.kind, now, e, where="storage or set-up")
        return 1


def _report_failure(kind: str, now: datetime, e: BaseException, where: str = "") -> str:
    """Alert with the error class only, and print where it happened (file:line, no message: an
    exception's message could quote content)."""
    name = type(e).__name__
    for f in traceback.extract_tb(e.__traceback__):
        print(f"  at {f.filename.rsplit('frontier_feed', 1)[-1]}:{f.lineno} in {f.name}", file=sys.stderr)
    alerts.open_issue(f"Nightly {kind} run failed ({now.date()})",
                      f"The {kind} run raised {name}{f' in {where}' if where else ''}. The Actions log for "
                      "this run shows where (file and line only).", labels=("bug",))
    return name


def _run(a, now: datetime) -> int:
    cfg, s = config.load(), from_env()
    js = JobState(s)
    failed, events = None, []
    try:
        if a.kind == "submit":
            _, events = submit(js, cfg, now, a.night or now.date().isoformat(), a.dry_run)
        elif a.kind == "collect":
            events = collect(js, cfg, now)
        else:
            events = watchdog(s, cfg, now)
    except Exception as e:                      # noqa: BLE001 - every failure must alert
        events += getattr(e, "events", [])
        failed = _report_failure(a.kind, now, e.__cause__ or e if isinstance(e, StageFailed) else e)
        events.append(f"run failed: {failed}")
    if not failed:
        alerts.close_issues(f"Nightly {a.kind} run failed", "The next run of this kind succeeded.")
    active = [f"{a.kind} run failed: {failed}"] if failed else []
    # minutes: rounded up, measured from the workflow's first step to here
    minutes = max(1, math.ceil((utcnow() - run_started()).total_seconds() / 60))
    stored = s.stored_bytes() if a.kind == "submit" else None    # 3 list calls a night
    js.update_json(f"runlog/{now:%Y-%m}.json",
                   lambda log: log["runs"].append({"kind": a.kind, "at": iso(now), "minutes": minutes,
                                                   "r2": s.meter.as_dict(), "events": events}),
                   lambda: {"runs": []})
    # The ledger comes last so it counts this run's other writes. Its own get and put, and
    # write_status's after it, are added as an estimate (approximate by a few operations per run).
    meter = s.meter.as_dict()
    meter["class_a"] += 4                       # ledger put; status: night list, open-night list, put
    meter["class_b"] += 8                       # ledger get; status: status get and night reads
    ledger = js.update_ledger(now.date(), lambda led: add_run(led, minutes, meter, stored))
    active = check_meters(cfg, ledger, now) + active
    write_status(s, js, now, a.kind, ledger, active)
    m = meters(ledger, now.date())
    print(f"{a.kind}: {'; '.join(events)}")
    print(f"minutes this run {minutes}; month {m.minutes} (projected {m.minutes_projected}); "
          f"R2 this run A={meter['class_a']} B={meter['class_b']}")
    return 1 if failed else 0


def watchdog(s: Storage, cfg: dict, now: datetime) -> list[str]:
    """Alert when nothing has been published recently: that catches a submit run that never
    started, even while collect runs keep updating status.json."""
    status, _ = s.get_json("cards", STATUS_KEY)
    stale = cfg["job"]["watchdog_stale_hours"]
    last = ((status or {}).get("last_publish") or {}).get("at")
    if last and now - parse_iso(last) <= timedelta(hours=stale):
        alerts.close_issues("No night published in the last", "A night has been published since.")
        return ["last publish is recent"]
    alerts.open_issue(f"No night published in the last {stale} hours ({now.date()})",
                      "No bundle was published recently. Check the submit and collect workflows in the "
                      "Actions tab (a scheduled run may not have started).")
    return ["no recent publish: alert raised"]


if __name__ == "__main__":
    sys.exit(main())
