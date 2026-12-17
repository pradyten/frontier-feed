"""Failure alerts (plan section 9): an issue in the private job repo, deduplicated by title.

Titles and bodies carry counts, stage names and error classes only, never card text, gestures or
the reader profile. In GitHub Actions the issue is opened with the gh CLI and the workflow's own
token (`issues: write`); elsewhere the alert is only printed.

**Delivery (#56).** An issue opened by `github-actions[bot]` notifies only people watching the
repo, and the owner wasn't (#55: 16 alerts went unseen). So every alert issue is **assigned to
the repo owner** and **mentions them** in its body. GitHub's docs: being assigned to an issue or
@mentioned subscribes you to it as a participant, whatever your watch setting; participating
notifications go to the web inbox, email and GitHub Mobile per the owner's notification settings.
The owner's login comes from `GITHUB_REPOSITORY_OWNER` (set by Actions) at run time, never from
code or config. An alert whose open issue already exists is assigned to the owner if it isn't yet.

**Journal (#60).** Every `open_issue` and `close_issues` call is also noted, in order, in a
per-run journal (titles and prefixes only), whether or not the issue call reached GitHub. The run
applies it to `status.json`'s `open_alerts` (status_json.py), so the phone's list follows the same
calls that open and close the issues, across runs.
"""

from __future__ import annotations

import json
import os
import re
import subprocess

_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_journal: list[tuple[str, str]] = []           # ("open", title) | ("close", prefix), in call order


def journal() -> list[tuple[str, str]]:
    """This run's alert calls so far, in order."""
    return list(_journal)


def reset_journal() -> None:
    """Start a new run's journal (job._run; tests)."""
    _journal.clear()


def _gh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)


def in_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true" and bool(os.environ.get("GH_TOKEN"))


def owner() -> str | None:
    """The repo owner's login, from the Actions environment (GITHUB_REPOSITORY_OWNER, else the
    owner part of GH_REPO / GITHUB_REPOSITORY). None if absent or not a valid login."""
    login = os.environ.get("GITHUB_REPOSITORY_OWNER") or ""
    if not login:
        repo = os.environ.get("GH_REPO") or os.environ.get("GITHUB_REPOSITORY") or ""
        login = repo.split("/", 1)[0] if "/" in repo else ""
    return login if _LOGIN.match(login) else None


def _with_mention(body: str, who: str | None) -> str:
    return f"{body}\n\ncc @{who}" if who else body


def open_issue(title: str, body: str, labels: tuple[str, ...] = ()) -> str:
    """Open an issue unless an open one has the same title. Returns what happened:
    printed | exists | opened | failed."""
    _journal.append(("open", title))
    if not in_actions():
        print(f"[alert] {title}")
        return "printed"
    who = owner()
    found = _gh("issue", "list", "--state", "open", "--search", f'"{title}" in:title',
                "--json", "number,title,assignees")
    if found.returncode == 0:
        for i in json.loads(found.stdout or "[]"):
            if i["title"] == title:
                if who and i.get("number") and who not in {a.get("login") for a in i.get("assignees") or []}:
                    _gh("issue", "edit", str(i["number"]), "--add-assignee", who)
                return "exists"
    base = ["issue", "create", "--title", title, "--body", _with_mention(body, who)]
    tries = []                                   # most complete first; each fallback drops one extra
    lab = [x for label in labels for x in ("--label", label)]
    asg = ["--assignee", who] if who else []
    tries.append(base + lab + asg)
    if lab and asg:
        tries.append(base + asg)                 # the label may not exist in the repo yet
        tries.append(base + lab)                 # the assignee may be refused (e.g. an org owner)
    if lab or asg:
        tries.append(base)
    r = None
    for args in tries:
        r = _gh(*args)
        if r.returncode == 0:
            break
    ok = r is not None and r.returncode == 0
    print(f"[alert] {title} ({'issue opened' if ok else 'issue failed'})")
    return "opened" if ok else "failed"


def close_issues(prefix: str, comment: str) -> int:
    """Close open issues whose title starts with prefix (the next good run clears its alerts)."""
    _journal.append(("close", prefix))
    if not in_actions():
        return 0
    found = _gh("issue", "list", "--state", "open", "--search", f'"{prefix}" in:title', "--json", "number,title")
    if found.returncode != 0:
        return 0
    n = 0
    for i in json.loads(found.stdout or "[]"):
        if i["title"].startswith(prefix):
            n += _gh("issue", "close", str(i["number"]), "--comment", comment).returncode == 0
    return n
