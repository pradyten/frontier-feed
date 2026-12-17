"""Job state across runs: the per-night stage machine and the monthly ledger (plan sections 1, 2).

A night is one JSON file, `job/nights/YYYY-MM-DD.json`, in the `job` bucket. Its stages run in
order; each is pending → submitted (a batch is running) → done, or failed. A run loads the night,
advances what it can and saves it with a conditional put, so two runs never overwrite each other
and a crashed run is simply picked up by the next one. At the night's deadline, whatever is done is
published and the night closes; an old night still open never blocks a new one.

The ledger, `job/ledger/YYYY-MM.json`, adds up a month: R2 operations and stored bytes, Actions
minutes per run, and (from M1a-5) API spend. Everything here is counts and times, never content.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Protocol

from .storage import FREE_TIER, PreconditionFailed, Storage


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)


class Stage(Protocol):
    """One step of the night. `final` stages also run at the deadline, after unfinished ones."""
    name: str
    final: bool

    def start(self, night: dict, stage: dict, now: datetime) -> str | None:
        """Start the step. Return a batch id to wait for, or None when it finished in this run
        (put its counts in stage["counts"])."""

    def check(self, night: dict, stage: dict, now: datetime) -> bool:
        """True when the submitted batch has ended and its results are processed (counts set)."""

    # Optional: skip(night, stage, now) is called when the deadline skips a non-final stage, so it
    # can record what was lost (Triage: an arXiv harvest still open becomes "Source failed").


# A stage's start() may return WAIT: it can't start yet (e.g. another run is mid-submission), so the
# stage stays pending and the night waits for the next run.
NIGHT_KEY_RE = re.compile(r"^nights/(\d{4}-\d{2}-\d{2})\.json$")
WAIT = "__wait__"


def night_key(night: str) -> str:
    return f"nights/{night}.json"


def new_night(night: str, stages: list[Stage], now: datetime, deadline_hours: float, dry_run: bool) -> dict:
    return {"night": night, "created": iso(now), "deadline": iso(now + timedelta(hours=deadline_hours)),
            "dry_run": dry_run, "closed": False, "closed_at": None, "close_reason": None,
            "stages": [{"name": s.name, "status": "pending", "batch": None, "submitted_at": None,
                        "done_at": None, "counts": {}} for s in stages]}


def advance(night: dict, stages: list[Stage], now: datetime) -> list[str]:
    """Move the night on as far as it goes in this run. Returns what happened (for the run log)."""
    if night["closed"]:
        return []
    by_name = {s.name: s for s in stages}
    events = []
    past_deadline = now >= parse_iso(night["deadline"])
    for st in night["stages"]:
        try:
            if not _step(st, by_name[st["name"]], night, now, past_deadline, events):
                break
        except Exception as e:
            e.stage = st["name"]                # record_failure charges the stage that raised
            raise
    _close_if_finished(night, now, past_deadline, events)
    return events


def _step(st: dict, handler: Stage, night: dict, now: datetime, past_deadline: bool, events: list[str]) -> bool:
    """One stage's turn. False when the night has to wait (a batch is running)."""
    if st["status"] in ("done", "failed", "skipped"):
        return True
    if past_deadline and not handler.final:
        on_skip = getattr(handler, "skip", None)    # optional: record what the skip cost (e.g. a source)
        if on_skip:
            on_skip(night, st, now)
        st["status"] = "skipped"
        events.append(f"{st['name']}: skipped at the deadline" + (f" ({st['note']})" if st.get("note") else ""))
        return True
    if st["status"] == "pending":
        batch = handler.start(night, st, now)
        if batch == WAIT:
            events.append(f"{st['name']}: waiting" + (f" ({st['note']})" if st.get("note") else ""))
            return False
        if batch is None:
            st.update(status="done", done_at=iso(now))
            events.append(f"{st['name']}: done" + (f" ({st['note']})" if st.get("note") else ""))
            return True
        st.update(status="submitted", batch=batch, submitted_at=iso(now))
        events.append(f"{st['name']}: submitted" + (f" ({st['note']})" if st.get("note") else ""))
        return False                               # the next stage needs this one's results
    if st["status"] == "submitted":
        if handler.check(night, st, now):
            st.update(status="done", done_at=iso(now))
            events.append(f"{st['name']}: done")
            return True
        events.append(f"{st['name']}: still running")
        return False
    return True


def _close_if_finished(night: dict, now: datetime, past_deadline: bool, events: list[str]) -> None:
    if all(st["status"] in ("done", "failed", "skipped") for st in night["stages"]):
        failed = any(st["status"] == "failed" for st in night["stages"])
        night.update(closed=True, closed_at=iso(now),
                     close_reason="failed" if failed else "deadline" if past_deadline else "complete")
        events.append(f"night closed ({night['close_reason']})")


def max_failures_for(cfg_job: dict, stage: str) -> int:
    """config job.stage_max_failures[stage], else job.max_stage_failures."""
    return int((cfg_job.get("stage_max_failures") or {}).get(stage, cfg_job["max_stage_failures"]))


def record_failure(night: dict, now: datetime, stage: str, error: str, max_failures: int) -> list[str]:
    """A stage raised. Count it on that stage; after max_failures it is marked failed, so a stage
    that always raises can't keep its night open for ever."""
    for st in night["stages"]:
        if st["name"] == stage and st["status"] in ("pending", "submitted"):
            st["failures"] = st.get("failures", 0) + 1
            st["last_error"] = error            # http.describe(): class name (+ status@host), never a message
            events = [f"{st['name']}: failed ({error}), attempt {st['failures']}"]
            if st["failures"] >= max_failures:
                st["status"] = "failed"
                events.append(f"{st['name']}: given up after {max_failures} attempts")
                _close_if_finished(night, now, now >= parse_iso(night["deadline"]), events)
            return events
    return []


class JobState:
    """Reads and writes nights and the ledger in the `job` bucket, always conditionally."""

    def __init__(self, storage: Storage):
        self.s = storage

    def create_night(self, night: dict) -> str | None:
        """Write a new night; None if it already exists (a second submit run that day)."""
        try:
            return self.s.put_json("job", night_key(night["night"]), night, if_none_match=True)
        except PreconditionFailed:
            return None

    def load_night(self, night: str) -> tuple[dict | None, str | None]:
        return self.s.get_json("job", night_key(night))

    def save_night(self, night: dict, etag: str) -> str:
        """Raises PreconditionFailed if another run saved it since this one loaded it."""
        return self.s.put_json("job", night_key(night["night"]), night, if_match=etag)

    def night_names(self) -> list[str]:
        """Dates of the night records `nights/YYYY-MM-DD.json`, oldest first. A night's working
        files live under `nights/<date>/` (#54, #55) and are not night records: reading them as
        nights broke every run from the first real night (#55)."""
        return sorted(m.group(1) for k, _ in self.s.list("job", "nights/") if (m := NIGHT_KEY_RE.match(k)))

    def open_nights(self) -> list[str]:
        """Open nights among the last week's. A record that can't be read is skipped and named in
        `self.unreadable`, so one broken night never stops the others."""
        out, self.unreadable = [], []
        for n in self.night_names()[-7:]:       # only the last week can still be open
            try:
                night, _ = self.load_night(n)
                is_open = bool(night) and not night["closed"]
            except Exception:                   # noqa: BLE001 - a bad record must not block the rest
                self.unreadable.append(n)
                continue
            if is_open:
                out.append(n)
        return out

    def update_json(self, key: str, fn, default) -> dict:
        """Read-modify-write a JSON object in the job bucket with a conditional put; retried on a race."""
        for _ in range(5):
            obj, etag = self.s.get_json("job", key)
            obj = obj if obj is not None else default()
            fn(obj)
            try:
                if etag:
                    self.s.put_json("job", key, obj, if_match=etag)
                else:
                    self.s.put_json("job", key, obj, if_none_match=True)
                return obj
            except PreconditionFailed:
                continue
        raise PreconditionFailed(key)

    def update_ledger(self, today: date, fn) -> dict:
        return self.update_json(f"ledger/{today:%Y-%m}.json", fn, lambda: empty_ledger(today))


def empty_ledger(today: date) -> dict:
    return {"month": f"{today:%Y-%m}", "runs": 0, "actions_minutes": 0,
            "r2": {"class_a": 0, "class_b": 0, "bytes_written": 0, "max_stored_bytes": 0},
            "spend_usd": 0.0, "alerts": []}


def add_spend(ledger: dict, spend_id: str, usd: float, kind: str, day: str, note: str = "") -> None:
    """Record model spend in the ledger of the night's month (so a re-run across a month boundary
    can't book it twice), keyed so a re-run never counts it twice: `<night>:<stage>:<batch>` for a
    batch, the config id for an adjustment (`ledger.adjustments`). `day` (YYYY-MM-DD) dates the
    spend for the Console comparison. `spend_usd` is always the sum of the entries."""
    items = ledger.setdefault("spend_items", {})
    items[spend_id] = {"usd": round(usd, 4), "kind": kind, "day": day, **({"note": note} if note else {})}
    ledger["spend_usd"] = round(sum(x["usd"] for x in items.values()), 4)


def apply_adjustments(ledger: dict, cfg: dict) -> None:
    """Spend the stages couldn't measure (config `ledger.adjustments`), each applied once by id."""
    for adj in (cfg.get("ledger") or {}).get("adjustments") or []:
        if adj["month"] == ledger["month"]:
            add_spend(ledger, adj["id"], float(adj["usd"]), "adjustment", adj["day"], adj.get("note", ""))


def console_check(ledger: dict, cfg: dict) -> dict | None:
    """Compare the ledger with the Console's figure for this month (config `ledger.console`,
    read by the owner): the ledger's entries dated up to `through` against the Console's usd."""
    lc = cfg.get("ledger") or {}
    rows = [c for c in lc.get("console") or [] if c["through"][:7] == ledger["month"]]
    if not rows:
        return None
    c = max(rows, key=lambda r: r["through"])
    ours = round(sum(x["usd"] for x in (ledger.get("spend_items") or {}).values() if x.get("day", "") <= c["through"]), 4)
    gap = round(ours - float(c["usd"]), 4)
    tol = lc.get("tolerance") or {"usd": 0.25, "share": 0.10}
    ok = abs(gap) <= max(tol["usd"], tol["share"] * float(c["usd"]))
    return {"through": c["through"], "console_usd": float(c["usd"]), "ledger_usd": ours, "gap_usd": gap, "ok": ok}


def add_run(ledger: dict, minutes: int, meter: dict, stored_bytes: int | None) -> None:
    ledger["runs"] += 1
    ledger["actions_minutes"] += minutes
    for k in ("class_a", "class_b", "bytes_written"):
        ledger["r2"][k] += meter.get(k, 0)
    if stored_bytes is not None:
        ledger["r2"]["max_stored_bytes"] = max(ledger["r2"]["max_stored_bytes"], stored_bytes)


@dataclass
class Meters:
    """The month's use against its limits, as shares (0.42 = 42%) and a minutes projection."""
    r2_share: dict
    minutes: int
    minutes_projected: int


def meters(ledger: dict, today: date) -> Meters:
    days = calendar.monthrange(today.year, today.month)[1]
    elapsed = max(today.day, 1)
    # Storage is billed per GB-month; counting the month's peak as if held all month overstates it.
    gb_month = ledger["r2"]["max_stored_bytes"] / 1e9
    share = {"class_a": ledger["r2"]["class_a"] / FREE_TIER["class_a"],
             "class_b": ledger["r2"]["class_b"] / FREE_TIER["class_b"],
             "storage": gb_month / FREE_TIER["storage_gb_month"]}
    projected = round(ledger["actions_minutes"] / elapsed * days)
    return Meters(share, ledger["actions_minutes"], projected)
