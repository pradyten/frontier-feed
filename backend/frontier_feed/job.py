"""The nightly job's entry point: python -m frontier_feed.job submit | collect | watchdog [--dry-run]

- submit   (evening): creates tonight's night file and starts its first stage.
- collect  (hourly):  advances every open night; publishes and closes at the deadline.
- watchdog (morning): alerts if no run has updated cards/status.json recently.

Every run records its Actions minutes and R2 operations in the month's ledger, writes
cards/status.json, and raises alerts (plan section 9). Output is counts, stage names and error
classes only: never card text, gestures or the reader profile (CLAUDE.md).

Real nights run ingestion and the junk filter (`triage`, #54, night.py), the day-0 judge, the watch
list and the cards stage (#57, cards/stage.py); their bundles go to `review/` in the cards bucket
until #38 ships (config `cards.night.publish_prefix`). --dry-run nights use fake batches that
end after a set time and make no network or LLM calls (#53).
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone

from . import alerts, app_config, bundle, config, gestures, runlog
from .http import describe
from .jobstate import (JobState, add_run, advance, apply_adjustments, console_check, iso, max_failures_for,
                       meters, new_night, parse_iso, record_failure, utcnow)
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
    """Writes the night's bundle (validated by check_bundle), adds it to cards/index.json and writes
    the phone's settings next to them (app-config.json, #59)."""
    name, final = "publish", True

    def __init__(self, storage: Storage, cfg: dict, cards_stage=None):
        self.s, self.cfg = storage, cfg
        self.cards_stage = cards_stage          # the night's Cards stage (shares its client and clock)

    def start(self, night, stage, now):
        app = app_config.checked(self.cfg)      # an invalid app config fails before anything is written
        counts: dict = {}
        prefix = app_config.prefix(self.cfg, night)
        if night.get("dry_run"):
            cards: list[dict] = []              # dry run: no cards
        else:
            # the cards stage's passed cards; unfinished ones are carried to the next night (#57)
            from .cards.stage import Cards, finalize
            cards_stage = self.cards_stage or Cards(self.s, self.cfg)
            cards, counts = finalize(cards_stage, night, now)
            # real cards go to the review folder (app_config.prefix) until #38 ships (M1c)
        b = bundle.make_bundle(cards, datetime.fromisoformat(night["night"]).date())
        problems = bundle.check_bundle(b, self.cfg["cards"]["word_caps"], self.cfg["cards"]["cap_tolerance"])
        if problems:
            raise RuntimeError(f"bundle failed check_bundle: {len(problems)} problems")
        key = f"{prefix}bundles/{night['night']}.json"
        self.s.put_json("cards", key, b)
        index_key = f"{prefix}{INDEX_KEY}"
        index, etag = self.s.get_json("cards", index_key)
        index = index or {"bundles": []}
        index["bundles"] = [x for x in index["bundles"] if x["date"] != night["night"]]
        index["bundles"].append({"date": night["night"], "key": key, "cards": len(cards)})
        index["bundles"].sort(key=lambda x: x["date"])
        self.s.put_json("cards", index_key, index)
        app_config.publish(self.s, app, prefix)          # next to the bundle, same prefix
        if not night.get("dry_run"):
            from .cards.stage import mark_published
            mark_published(cards_stage, night, cards)    # only once the bundle is written
        night["published"] = {"at": iso(now), "cards": len(cards), "key": key}
        stage["counts"] = {**counts, "cards": len(cards)}
        return None


def stages(storage: Storage, cfg: dict, dry_run: bool) -> list:
    if not dry_run:
        from . import night
        from .judge_day0 import Judge
        from .watchlist import Watchlist
        from .cards.stage import Cards
        cards = Cards(storage, cfg)
        return [night.Triage(storage, cfg), Judge(storage, cfg), Watchlist(storage, cfg),
                cards, Publish(storage, cfg, cards)]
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
    batch) before the conditional save. Runs CAN overlap: submit and collect are separate
    workflows with separate concurrency groups (each group only keeps its own workflow's runs from
    overlapping). So the night file is saved conditionally, submission is idempotent (the triage
    claim; deterministic custom_ids) so a run that loses the save can't double-spend, and the arXiv
    harvest holds a per-night lease (night.HarvestStore) so two runs never harvest at once."""
    n, etag = js.load_night(name)
    if not n or n["closed"]:
        return []
    try:
        events = advance(n, stages(js.s, cfg, n["dry_run"]), now)
    except Exception as e:
        # keep this run's progress before the raise (stages done or skipped); the raising stage's
        # own entry is unchanged, because the exception came before its update
        stage = getattr(e, "stage", "")
        events = record_failure(n, now, stage, describe(e), max_failures_for(cfg["job"], stage))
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
    """Advance every open night. A night that fails doesn't stop the others: they are all
    advanced, then the first failure is raised (so the run still alerts) with every night's events."""
    events, first = [], None
    names = js.open_nights()
    events += [f"night {n}: record unreadable, skipped" for n in js.unreadable]
    for name in names:
        try:
            events += _advance_one(js, cfg, name, now)
        except StageFailed as e:
            events += e.events
            first = first or e
    if first:
        raise StageFailed(events) from first.__cause__
    return events or ["no open nights"]


# ---- late starts ----------------------------------------------------------------------------
def scheduled_at(cron: str, started: datetime) -> datetime | None:
    """The latest time at or before `started` that a daily UTC cron ("M H * * *", H a number,
    a range a-b or a list) names; None for anything else. FF_SCHEDULE carries the cron that
    fired (github.event.schedule); schedules are plain UTC crons (#55 review)."""
    f = cron.split()
    if len(f) != 5 or f[2:] != ["*", "*", "*"] or not f[0].isdigit():
        return None
    hours: set[int] = set()
    for part in f[1].split(","):
        a, _, b = part.partition("-")
        if not a.isdigit() or (b and not b.isdigit()):
            return None
        hours |= set(range(int(a), int(b or a) + 1))
    if not hours or max(hours) > 23 or int(f[0]) > 59:
        return None
    best = None
    for back in range(3):
        d = (started - timedelta(days=back)).date()
        for h in hours:
            t = datetime(d.year, d.month, d.day, h, int(f[0]), tzinfo=timezone.utc)
            if t <= started and (best is None or t > best):
                best = t
    return best


def late_minutes(started: datetime) -> int | None:
    t = scheduled_at(os.environ.get("FF_SCHEDULE", ""), started)
    return None if t is None else int((started - t).total_seconds() // 60)


# ---- night outcomes (#56) --------------------------------------------------------------------
def cards_stage(night: dict) -> dict | None:
    return next((st for st in night.get("stages", []) if st["name"] == "cards"), None)


def cards_ran(night: dict) -> bool:
    """Whether the night had a real cards stage: not a dry run, and not the placeholder before #57
    (a night without one publishes no cards by design, so it doesn't count as a zero-card night)."""
    st = cards_stage(night)
    return bool(st) and not night.get("dry_run") and "not_built" not in (st.get("counts") or {})


def night_outcome(night: dict) -> dict:
    """A closed night's outcome for status.json: counts, failed stages and error classes, cap."""
    pacer = ((cards_stage(night) or {}).get("counts") or {}).get("pacer") or {}
    counts = (cards_stage(night) or {}).get("counts") or {}
    return {"night": night["night"], "close_reason": night.get("close_reason"),
            "cards": (night.get("published") or {}).get("cards", 0), "cards_ran": cards_ran(night),
            # nothing to write: no pick tonight and nothing carried or started (#57). A night with
            # picks the pacer didn't start (0 cards planned) still alerts. Common until S5 turns on
            # the day-0 judge and proven picks; a status note, not an alert.
            "no_picks": cards_ran(night) and "papers" in counts and int(counts["papers"] or 0) == 0
            and int(counts.get("picks_tonight") or 0) == 0 and int(counts.get("picks_waiting") or 0) == 0,
            "failures_by_stage": {st["name"]: st.get("last_error") or st["status"] for st in night["stages"]
                                  if st["status"] == "failed" or st.get("failures")},
            "cap_limited": bool(pacer.get("cap_limited")),
            "pacer": runlog.safe({k: pacer.get(k) for k in ("cards", "affordable", "demand", "limited_by")})
            if pacer else None}


NIGHT_FAILED, NO_CARDS, CAP_LIMITED = "Night ended with a failed stage", "Night published no cards", \
    "Budget cap limited cards"


def night_alerts(closed: list[dict]) -> list[str]:
    """Alerts for the nights that closed in this run (plan section 9). Returns the active titles."""
    titles = []
    outcomes = [(n, night_outcome(n)) for n in closed]
    # Clear first (a night that ended well clears the older alerts), then open this run's alerts,
    # so a clear never closes an alert opened in the same run.
    for n, o in outcomes:
        if o["close_reason"] != "failed":
            alerts.close_issues(NIGHT_FAILED, f"Night {n['night']} ended without a failed stage.")
        if o["cards_ran"] and o["cards"]:
            alerts.close_issues(NO_CARDS, f"Night {n['night']} published cards.")
    for n, o in outcomes:
        if o["close_reason"] == "failed":
            t = f"{NIGHT_FAILED} ({n['night']})"
            stages = ", ".join(f"{k} ({v})" for k, v in o["failures_by_stage"].items())
            alerts.open_issue(t, f"Night {n['night']} closed with a failed stage: {stages}. It published "
                                 f"{o['cards']} cards. The run log in the job bucket has the counts.", labels=("bug",))
            titles.append(t)
        elif o["cards_ran"] and not o["cards"] and not o.get("no_picks"):
            t = f"{NO_CARDS} ({n['night']})"
            alerts.open_issue(t, f"Night {n['night']} closed ({o['close_reason']}) with zero cards published. "
                                 "The run log in the job bucket has the per-stage counts.")
            titles.append(t)
        if o["cap_limited"]:
            p = o["pacer"] or {}
            t = f"{CAP_LIMITED} ({n['night']})"
            alerts.open_issue(t, f"Night {n['night']}: the reader's recent reading asked for {p.get('demand')} cards; "
                                 f"the budget paid for {p.get('affordable')} (limited by: {p.get('limited_by')}). "
                                 "The owner decides whether to raise the monthly cap (requirements section 10).",
                              labels=("needs-decision",))
            titles.append(t)
    return titles


def closed_this_run(js: JobState, now: datetime) -> list[dict]:
    """Nights this run closed (their closed_at is this run's time)."""
    out = []
    for name in js.night_names()[-7:]:
        try:
            n, _ = js.load_night(name)
        except Exception:                       # noqa: BLE001 - unreadable nights alert elsewhere
            continue
        if n and n.get("closed") and n.get("closed_at") == iso(now):
            out.append(n)
    return out


def feed_notices(cfg: dict, now: datetime, last_publish: dict | None, last_night: dict | None,
                 m, kind: str, failed: str | None) -> list[str]:
    """The quiet feed line and status-screen notices (plan section 9). Fixed wording, no content."""
    j, out = cfg["job"], []
    if failed:
        out.append(f"The last {kind} run failed")
    at = (last_publish or {}).get("at")
    if not at or now - parse_iso(at) > timedelta(hours=j["status_stale_hours"]):
        out.append(f"No new cards for over {j['status_stale_hours']} hours")
    if last_night:
        if last_night["close_reason"] == "failed":
            out.append("Last night failed: " + ", ".join(last_night["failures_by_stage"]))
        elif last_night.get("no_picks"):
            out.append("No new picks last night")
        elif last_night["cards_ran"] and not last_night["cards"]:
            out.append("Last night published no cards")
        if last_night["cap_limited"]:
            out.append("The budget cap limited last night's cards")
    if max(m.r2_share.values()) >= j["r2_alert_share"] or m.minutes_projected > j["minutes_alert"]:
        out.append("Storage or Actions minutes near their limit")
    return out


GESTURE_ALERT = "Gesture ingest failed"


def ingest_gestures(s: Storage, cfg: dict, now: datetime) -> tuple[list[str], list[str]]:
    """Reads the phone's new gesture segments (#59) when `job.ingest_gestures` is on. Returns
    (events, active alerts). Never fails the run: nothing reads gestures yet (ranking is M3), so a
    failure is an alert, and the next submit run retries. Counts and the error class only."""
    if not cfg["job"].get("ingest_gestures"):
        return [], []
    try:
        c = gestures.ingest(s, now)
    except Exception as e:                      # noqa: BLE001 - alert, don't fail the night
        alerts.open_issue(GESTURE_ALERT, f"Reading the phone's gesture segments failed ({type(e).__name__}). "
                                         "Nothing was marked read, so the next submit run tries again.")
        return [f"gesture ingest failed: {type(e).__name__}"], [GESTURE_ALERT]
    alerts.close_issues(GESTURE_ALERT, "A later submit run read the gesture segments.")
    return [f"gestures: {c['segments']} segments, {c['gestures']} new, {c['duplicates']} repeats, "
            f"{c['bad_segments']} bad segments, {c['bad_lines']} bad lines, {c['unknown_format']} newer format"], []


def write_status(s: Storage, js: JobState, now: datetime, kind: str, ledger: dict, active: list[str],
                 cfg: dict | None = None, failed: str | None = None) -> None:
    """cards/status.json for the phone's status screen (plan section 9)."""
    cfg = cfg or config.load()
    status, _ = s.get_json("cards", STATUS_KEY)
    status = status or {}
    last, last_night = None, None
    for name in js.night_names()[-3:]:
        try:
            n, _ = js.load_night(name)
        except Exception:                       # noqa: BLE001 - unreadable nights alert elsewhere
            continue
        if n and n.get("published"):
            last = {"night": name, **n["published"]}
        if n and n.get("closed"):
            last_night = night_outcome(n)
    m = meters(ledger, now.date())
    last = last or status.get("last_publish")
    last_night = last_night or status.get("last_night")
    notices = feed_notices(cfg, now, last, last_night, m, kind, failed)
    status.update({
        "updated": iso(now), "last_run": kind, "last_publish": last, "last_night": last_night,
        "open_nights": js.open_nights(), "alerts": active,
        "cap_notice": bool(last_night and last_night["cap_limited"]),
        "notices": notices, "line": notices[0] if notices else None,
        "meters": {"r2_share_of_free_tier": {k: round(v, 4) for k, v in m.r2_share.items()},
                   "actions_minutes": m.minutes, "actions_minutes_projected": m.minutes_projected,
                   "spend_usd": ledger.get("spend_usd", 0.0), "console_check": ledger.get("console_check")},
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
    with runlog.Guard():                        # protected content never reaches the Actions log
        runlog.protect_profile(config.ROOT / "config" / "reader_profile.local.yaml")
        try:
            return _run(a, now)
        except Exception as e:                  # noqa: BLE001 - storage or config failed: still alert
            _report_failure(a.kind, now, e, where="storage or set-up")
            return 1
        except SystemExit:
            raise
        except BaseException as e:              # e.g. KeyboardInterrupt when a run is cancelled
            # print where, inside the guard, and exit without Python's own traceback (its message
            # could quote content and would be printed after the guard is gone)
            _print_where(e)
            print(f"{a.kind} run interrupted: {type(e).__name__}", file=sys.stderr)
            raise SystemExit(130) from None


class InjectedFailure(Exception):
    """Raised on purpose when FF_INJECT_FAILURE=true: tests the whole alert path end to end (#56)."""


def _inject_failure() -> None:
    if os.environ.get("FF_INJECT_FAILURE", "").strip().lower() == "true":
        raise InjectedFailure()


def _print_where(e: BaseException) -> None:
    """file:line of each frame, never the exception's message."""
    for f in traceback.extract_tb(e.__traceback__):
        print(f"  at {f.filename.rsplit('frontier_feed', 1)[-1]}:{f.lineno} in {f.name}", file=sys.stderr)


def _report_failure(kind: str, now: datetime, e: BaseException, where: str = "") -> str:
    """Alert with the error class (plus HTTP status and host for an HttpError, never the URL's
    params) and print where it happened (file:line, no message: it could quote content)."""
    name = describe(e)
    _print_where(e)
    print(f"{kind} run failed: {name}", file=sys.stderr)
    alerts.open_issue(f"Nightly {kind} run failed ({now.date()})",
                      f"The {kind} run raised {name}{f' in {where}' if where else ''}. The Actions log for "
                      "this run shows where (file and line only).", labels=("bug",))
    return name


def _run(a, now: datetime) -> int:
    cfg, s = config.load(), from_env()
    js = JobState(s)
    failed, events = None, []
    try:
        _inject_failure()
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
    if a.kind == "submit":
        g_events, g_active = ingest_gestures(s, cfg, now)
        events += g_events
        active += g_active
    # The cron string doesn't say which hour of a range fired, and a run over a day late wraps, so
    # the delay is a lower bound: "at least N min" (measured against the latest listed time).
    late = late_minutes(run_started())
    if late is not None:
        events.append(f"started at least {late} min after its schedule")
        if a.kind == "submit" and late > cfg["job"]["late_alert_minutes"]:
            title = f"Nightly submit started late ({now.date()})"
            alerts.open_issue(title, f"The submit run started at least {late} minutes after its scheduled time "
                                     f"(alert line {cfg['job']['late_alert_minutes']}). GitHub may delay or drop "
                                     "scheduled runs; see pradyten/frontier-feed#55 for the external-trigger option.")
            active.append(title)
        elif a.kind == "submit":
            alerts.close_issues("Nightly submit started late", "A later submit started on time.")
    for n in getattr(js, "unreadable", []):
        title = f"Night record unreadable ({n})"
        alerts.open_issue(title, "A night record in the job bucket couldn't be read, so collect runs skip it. "
                                 "It needs a look; other nights are unaffected.", labels=("bug",))
        active.append(title)
    events = [runlog.scrub(e) for e in events]
    closed = closed_this_run(js, now)
    active += night_alerts(closed)
    nights_log = [runlog.night_record(n) for n in closed]
    # minutes: rounded up, measured from the workflow's first step to here
    minutes = max(1, math.ceil((utcnow() - run_started()).total_seconds() / 60))
    stored = s.stored_bytes() if a.kind == "submit" else None    # 3 list calls a night
    js.update_json(f"runlog/{now:%Y-%m}.json",
                   lambda log: log["runs"].append({"kind": a.kind, "at": iso(now), "minutes": minutes,
                                                   "r2": s.meter.as_dict(), "events": events,
                                                   "nights": nights_log}),
                   lambda: {"runs": []})
    # The ledger comes last so it counts this run's other writes. Its own get and put, and
    # write_status's after it, are added as an estimate (approximate by a few operations per run).
    meter = s.meter.as_dict()
    meter["class_a"] += 4                       # ledger put; status: night list, open-night list, put
    meter["class_b"] += 8                       # ledger get; status: status get and night reads
    def update(led):
        add_run(led, minutes, meter, stored)
        apply_adjustments(led, cfg)
        led["console_check"] = console_check(led, cfg)
    ledger = js.update_ledger(now.date(), update)
    active = check_meters(cfg, ledger, now) + active
    cc = ledger.get("console_check")
    if cc and not cc["ok"]:
        title = f"Ledger and Console spend disagree ({ledger['month']})"
        alerts.open_issue(title, f"Through {cc['through']}: ledger ${cc['ledger_usd']}, Console ${cc['console_usd']} "
                                 f"(gap ${cc['gap_usd']}). Check for spend the stages didn't record, or a stale "
                                 "Console figure in config `ledger.console`.")
        active.append(title)
    elif cc:
        alerts.close_issues("Ledger and Console spend disagree", "The ledger matches the Console again.")
    write_status(s, js, now, a.kind, ledger, active, cfg, failed)
    m = meters(ledger, now.date())
    print(f"{a.kind}: {'; '.join(events)}")
    for rec in nights_log:
        print(runlog.summary_line(rec))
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
