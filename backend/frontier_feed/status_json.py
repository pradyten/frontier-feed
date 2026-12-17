"""The parts of cards/status.json the phone's status screen needs beyond the night outcome (#60).

- `sources_failed(night)`: each source given up for the night, by name and a reason category from
  a fixed list (`REASONS`), never the error text: an error string can carry a host, and a raw
  message could carry a URL with a key in it.
- `open_alerts(previous, journal, now)`: the alerts still open, kept across runs. Each run applies
  its alert journal (alerts.py: every `open_issue` and `close_issues` call, in order) to the list
  the last run wrote: an open adds the title (keeping its first `opened` time), a close drops every
  title that starts with the prefix, the same rule `close_issues` closes the issues by.
- `budget(ledger, cfg)`: the month's model spend, the monthly cap from config (`budget.
  monthly_cap_usd`, the number the pacer spends against) and whether the cap is reached. Nothing
  else from the ledger or config: no workspace id, key or schedule.

All of it is counts, names from config or code, and fixed wording: no card text, no personal data.
"""

from __future__ import annotations

import re
from datetime import datetime

from .jobstate import iso

# The reason categories the phone can show (schemas/status.schema.json lists the same).
REASONS = ("not_reached", "timeout", "rate_limited", "server_error", "refused", "client_error", "too_large",
           "network", "source_error", "parse_error", "error", "unknown")
MAX_OPEN_ALERTS = 50                            # newest kept; a backstop, the job clears by prefix
_NAME = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")


def reason(err: str | None) -> str:
    """A category for an error as the job records it (`http.describe()` / `arxiv.error_name()`:
    `HttpError:503@host`, `HttpError:ReadTimeout@host`, `OaiError:badResumptionToken`, a class
    name, or `not_reached`). Only the category leaves this function."""
    if not err:
        return "unknown"
    if err == "not_reached":
        return "not_reached"
    name, _, rest = err.partition(":")
    what = rest.split("@", 1)[0]
    if name == "HttpError":
        if what.isdigit():
            code = int(what)
            if code == 429:
                return "rate_limited"
            if code >= 500:
                return "server_error"
            if code in (401, 403):
                return "refused"
            return "client_error"
        low = what.lower()
        if "timeout" in low:
            return "timeout"
        if low == "too_large":
            return "too_large"
        return "network"
    if name == "OaiError":
        return "source_error"
    low = name.lower()
    if "timeout" in low:
        return "timeout"
    if "parse" in low or "decode" in low or "xml" in low:
        return "parse_error"
    return "error"


def sources_failed(night: dict) -> list[dict]:
    """[{name, reason}] for the sources the night gave up on, sorted by name.

    Read from each stage's `sources_failed` ({source: error}, night.Triage) and, for nights
    recorded before it or sources that only count, the `source_failed:<source>` and
    `curated_failed:<ErrorClass>` counts."""
    out: dict[str, str] = {}
    for st in night.get("stages", []):
        for name, err in (st.get("sources_failed") or {}).items():
            out[name] = reason(err)
        for k, v in (st.get("counts") or {}).items():
            if not v or not isinstance(k, str):
                continue
            if k.startswith("source_failed:"):
                out.setdefault(k.split(":", 1)[1], "unknown")
            elif k.startswith("curated_failed:"):
                out.setdefault("curated", reason(k.split(":", 1)[1]))
    return [{"name": n if _NAME.match(n) else "source", "reason": r} for n, r in sorted(out.items())]


def open_alerts(previous: list | None, journal: list[tuple[str, str]], now: datetime) -> list[dict]:
    """The open alerts after this run: `previous` (status.json's list) with the journal applied in
    order. Oldest first; at most MAX_OPEN_ALERTS (the newest)."""
    alerts: dict[str, str] = {}
    for a in previous or []:
        if isinstance(a, dict) and isinstance(a.get("title"), str):
            alerts.setdefault(a["title"], a.get("opened") or iso(now))
    for op, text in journal:
        if op == "open":
            alerts.setdefault(text, iso(now))
        elif op == "close":
            alerts = {t: at for t, at in alerts.items() if not t.startswith(text)}
    items = sorted(alerts.items(), key=lambda x: x[1])[-MAX_OPEN_ALERTS:]
    return [{"title": t, "opened": at} for t, at in items]


def budget(ledger: dict, cfg: dict) -> dict:
    """The month's spend against the monthly cap. The cap is config, never a number in code."""
    cap = float(cfg["budget"]["monthly_cap_usd"])
    spent = round(float(ledger.get("spend_usd") or 0.0), 4)
    return {"month": ledger.get("month"), "spent_usd": spent, "cap_usd": cap, "cap_hit": spent >= cap}
